"""CMF Conflict Detection Agent — Adamczyk & Kliks (IEEE Comm. Mag. 2023).

Implementa os componentes de deteccao do CMF (Fig. 2 do artigo) adaptados
ao ciclo de decisao do rApp GreenRAN:

- DCD  (Direct Conflict Detection, pre-action): cada mensagem de controle
  observada e comparada contra as entrada ainda-efeito do ledger; mesmo
  control_target, parametro compartilhado, fonte diferente e valor divergente
  = conflito direct.
- ICD  (Indirect Conflict Detection, pre-action): o parametro da mensagem
  e mapeado para Parameter Groups (PGs); colisao com entrada recente do
  mesmo PG e parametro diferente de fonte diferente = conflito indirect.
- PMon (Performance Monitoring): vigia KPIs reais por servico (PDCP) e
  dispara degradacoes significativas vs janela movel.
- ImCD (Implicit Conflict Detection, post-action/reativo): correlaciona
  degradacoes de KPI com decisoes recentes do ledger, incrementa counters
  por (source, parametro) e reporta o conflito implicit ao CR Agent quando
  o counter cruza o threshold.

O Data Lake do rApp permanece intacto: o CD Agent mantem seu proprio store
SQLite (ledger SDL-like) e exporta as mensagens JSON dos fluxos (equivalente
ao material de exemplo do artigo).
"""

from __future__ import annotations

import json
import os
import sqlite3
import statistics
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional

try:
    from greenran_paths import STATE_DIR
except ImportError:
    STATE_DIR = Path(os.environ.get("GREENRAN_STATE_DIR", "/tmp")).resolve()

_VALID_VERDICTS = {"allowed", "modified", "blocked", "pending"}

DEFAULT_PARAMETER_GROUPS: Dict[str, Iterable[str]] = {
    # Grupo definido no CMF do rApp: parametros que agem sobre a mesma area
    # da operacao RAN (capacidade de radio compartilhada).
    "radio_capacity": (
        "power_percent",
        "total_budget_fraction",
        "usable_budget",
        "r_ran",
        "r_ai",
        "energy_action",
        "shared_radio_capacity",
    ),
    # Parameter Groups no formato do artigo (Fig. 5: "AffectHandover" com
    # ElectricalTilt, TxPower, CIO, TTT, Hysteresis); aqui mapeados para as
    # areas de operacao do cenario GreenRAN.
    "affect_power": (
        "power_percent",
        "energy_action",
        "guard_action",
        "power_percent_by_cell",
    ),
    "affect_admission": (
        "total_budget_fraction",
        "usable_budget",
        "r_ran",
        "r_ai",
        "prb_allocation",
    ),
    # Qualidade de servico por dominio (QoS degraded <-> decisions).
    "service_qos": (
        "latency_us",
        "packet_loss",
        "sla_score",
        "throughput_mbps",
    ),
}

_METRIC_LOWER_IS_BETTER = {
    "sla_score",
    "throughput_mbps",
    "cameras_active",
    "capacity_score",
}


class CMFCDAgent:
    """CD Agent + PMon + ImCD do CMF (host: ciclo do rApp)."""

    def __init__(
        self,
        ledger_db_path: Optional[str] = None,
        export_dir: Optional[str] = None,
        effective_window_s: float = 60.0,
        imcd_threshold: int = 3,
        pmon_degradation_pct: float = 25.0,
        pmon_min_baseline_samples: int = 3,
        parameter_groups: Optional[Dict[str, Iterable[str]]] = None,
        now: Optional[Callable[[], float]] = None,
    ):
        if ledger_db_path is None:
            ledger_db_path = os.environ.get(
                "GREENRAN_CMF_LEDGER_DB",
                str(STATE_DIR / "cmf_control_ledger.db"),
            )
        if export_dir is None:
            export_dir = os.environ.get("GREENRAN_STATE_DIR", str(STATE_DIR))
        self.ledger_db_path = str(ledger_db_path)
        self.export_dir = Path(str(export_dir))
        self.effective_window_s = max(0.0, float(effective_window_s))
        self.imcd_threshold = max(1, int(imcd_threshold))
        self.pmon_degradation_pct = max(0.0, float(pmon_degradation_pct))
        self.pmon_min_baseline_samples = max(2, int(pmon_min_baseline_samples))
        self.parameter_groups: Dict[str, set] = {
            group: {str(item).lower() for item in items}
            for group, items in (parameter_groups or DEFAULT_PARAMETER_GROUPS).items()
        }
        self._now = now or self._default_now
        self._obs_seq = 0

        self._open_ledger()
        self._pmon_history: Dict[str, deque] = {}
        self._implicit_counters: Dict[str, Dict[str, Any]] = {}
        self._pending_implicit: List[Dict[str, Any]] = []

    # ------------------------------------------------------------------
    # infra
    # ------------------------------------------------------------------
    @staticmethod
    def _default_now() -> float:
        return datetime.now(timezone.utc).timestamp()

    def _open_ledger(self) -> None:
        path = Path(self.ledger_db_path)
        parent = path.parent
        if str(parent) and not parent.exists():
            parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS cmf_control_ledger (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                observed_at REAL NOT NULL,
                datetime TEXT NOT NULL,
                cycle INTEGER,
                source TEXT NOT NULL,
                control_target TEXT NOT NULL,
                parameters_json TEXT NOT NULL,
                parameter_groups_json TEXT NOT NULL,
                control_span_s REAL,
                verdict TEXT NOT NULL,
                decision_id INTEGER,
                conflicts_json TEXT
            )
        """)
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS cmf_kpi_degradations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                observed_at REAL NOT NULL,
                datetime TEXT NOT NULL,
                domain TEXT NOT NULL,
                metric TEXT NOT NULL,
                value REAL NOT NULL,
                baseline REAL NOT NULL,
                severity TEXT NOT NULL,
                correlated_sources_json TEXT
            )
        """)
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS cmf_implicit_counters (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                counter_key TEXT NOT NULL,
                source TEXT NOT NULL,
                parameter TEXT NOT NULL,
                domain TEXT NOT NULL,
                count INTEGER NOT NULL,
                threshold INTEGER NOT NULL,
                breached INTEGER DEFAULT 0,
                updated_at REAL NOT NULL
            )
        """)
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS cmf_parameter_groups (
                name TEXT PRIMARY KEY,
                parameters_json TEXT NOT NULL
            )
        """)
        # Loja "Parameter Group definitions" da Fig. 2: os PGs conhecidos
        # pelo CD Agent ficam persistidos no database do RIC.
        for group_name, group_parameters in DEFAULT_PARAMETER_GROUPS.items():
            self.conn.execute(
                "INSERT OR REPLACE INTO cmf_parameter_groups "
                "(name, parameters_json) VALUES (?, ?)",
                (
                    str(group_name),
                    json.dumps(sorted(str(item) for item in group_parameters)),
                ),
            )
        self.conn.commit()

    def close(self) -> None:
        if getattr(self, "conn", None) is not None:
            self.conn.close()
            self.conn = None

    # ------------------------------------------------------------------
    # export de mensagens JSON (material de fluxo, espelho das Figs. 3/4)
    # ------------------------------------------------------------------
    def _export_event(self, flow: str, event: Dict[str, Any]) -> None:
        try:
            self.export_dir.mkdir(parents=True, exist_ok=True)
            path = self.export_dir / f"cmf_{flow}_events.jsonl"
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(event, ensure_ascii=False) + "\n")
        except Exception:
            pass

    def _event_header(self, component: str) -> Dict[str, Any]:
        self._obs_seq += 1
        dt = datetime.fromtimestamp(self._now(), timezone.utc).isoformat()
        return {
            "schema": f"greenran.cmf.{component}.v1",
            "component": component,
            "observed_at": dt,
            "seq": self._obs_seq,
        }

    def _to_float(self, value: Any) -> Optional[float]:
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    # ------------------------------------------------------------------
    # Parameter Groups (ICD)
    # ------------------------------------------------------------------
    def groups_of(self, parameters: Dict[str, Any]) -> set:
        keys = {
            str(key).lower()
            for key in parameters
            if not str(key).startswith("_")
        }
        groups = set()
        for group, members in self.parameter_groups.items():
            if keys & members:
                groups.add(group)
        for key in keys:
            domain = str(key).split(".", 1)[0]
            if domain in self.parameter_groups:
                groups.add(domain)
        return groups

    # ------------------------------------------------------------------
    # DCD / ICD (pre-action)
    # ------------------------------------------------------------------
    def _active_entries(self, now: Optional[float] = None) -> List[Dict[str, Any]]:
        now = now if now is not None else self._now()
        window = self.effective_window_s
        if window <= 0.0:
            return []
        cursor = self.conn.execute(
            "SELECT id, observed_at, source, control_target, parameters_json, "
            "parameter_groups_json, verdict FROM cmf_control_ledger "
            "WHERE observed_at >= ? ORDER BY id DESC",
            (now - window,),
        )
        entries = []
        for row in cursor.fetchall():
            try:
                parameters = json.loads(row[4] or "{}")
                groups = set(json.loads(row[5] or "[]"))
            except Exception:
                parameters, groups = {}, set()
            entries.append({
                "id": row[0],
                "observed_at": row[1],
                "source": row[2],
                "control_target": row[3],
                "parameters": parameters,
                "groups": groups,
                "verdict": row[6],
            })
        return entries

    def detect_direct(self, source: str, control_target: str, parameters: Dict[str, Any]) -> List[Dict[str, Any]]:
        target = str(control_target or "").strip().lower()
        if not target or target == "*":
            return []
        current_parameters = {
            str(key).lower(): value
            for key, value in parameters.items()
            if not str(key).startswith("_")
        }
        param_keys = set(current_parameters)
        conflicts = []
        for entry in self._active_entries():
            if entry["source"] == source:
                continue
            entry_target = str(entry["control_target"] or "").strip().lower()
            if entry_target != target:
                continue
            ledger_parameters = {
                str(key).lower(): value
                for key, value in entry["parameters"].items()
                if not str(key).startswith("_")
            }
            shared = param_keys & set(ledger_parameters)
            if shared:
                conflicts.append({
                    "type": "direct",
                    "parameter": sorted(shared)[0],
                    "parameters": sorted(shared),
                    "control_target": target,
                    "current_source": source,
                    "ledger_source": entry["source"],
                    "ledger_id": entry["id"],
                    "ledger_verdict": entry["verdict"],
                })
        return conflicts

    def detect_indirect(self, source: str, parameters: Dict[str, Any]) -> List[Dict[str, Any]]:
        groups = self.groups_of(parameters)
        if not groups:
            return []
        # Ordem determinística pela declaração dos PGs (radio_capacity primeiro).
        group_order = list(self.parameter_groups)
        conflicts = []
        for entry in self._active_entries():
            if entry["source"] == source:
                continue
            current_keys = {
                str(key).lower()
                for key in parameters
                if not str(key).startswith("_")
            }
            ledger_keys = {
                str(key).lower()
                for key in entry["parameters"]
                if not str(key).startswith("_")
            }
            shared_parameters = current_keys & ledger_keys
            if shared_parameters:
                continue
            shared_groups = groups & (entry["groups"] or set())
            if not shared_groups:
                continue
            # Um conflito por par de decisões (formato do artigo), com
            # todos os Parameter Groups que acoplam as duas mensagens.
            ordered_groups = sorted(
                shared_groups, key=lambda name: group_order.index(name)
            )
            conflicts.append({
                "type": "indirect",
                "parameter_groups": sorted(shared_groups),
                "parameters": sorted(self.parameter_groups[ordered_groups[0]] or []),
                "current_source": source,
                "ledger_source": entry["source"],
                "ledger_id": entry["id"],
                "ledger_verdict": entry["verdict"],
                # Compat: primeiro grupo na ordem de declaração.
                "parameter_group": ordered_groups[0],
            })
        return conflicts

    def observe_control_message(
        self,
        source: str,
        control_target: str,
        parameters: Dict[str, Any],
        verdict: str = "allowed",
        control_span_s: Optional[float] = None,
        cycle: Optional[int] = None,
        decision_id: Optional[int] = None,
        conflicts: Optional[List[Dict[str, Any]]] = None,
    ) -> None:
        """Grava a mensagem de controle avaliada (fold: DCD/ICD entrada).

        Devolve o id da entrada no ledger (``None`` em falha de gravação).
        """
        verdict = str(verdict or "allowed").lower()
        if verdict not in _VALID_VERDICTS:
            verdict = "allowed"
        now = self._now()
        groups = sorted(self.groups_of(parameters))
        row_id: Optional[int] = None
        try:
            self.conn.execute(
                "INSERT INTO cmf_control_ledger (observed_at, datetime, cycle, source, "
                "control_target, parameters_json, parameter_groups_json, control_span_s, "
                "verdict, decision_id, conflicts_json) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    now,
                    datetime.fromtimestamp(now, timezone.utc).isoformat(),
                    int(cycle) if cycle is not None else None,
                    str(source or "unknown"),
                    str(control_target or "*"),
                    json.dumps(parameters or {}, ensure_ascii=False),
                    json.dumps(groups, ensure_ascii=False),
                    self._to_float(control_span_s),
                    verdict,
                    int(decision_id) if decision_id is not None else None,
                    json.dumps(conflicts or [], ensure_ascii=False),
                ),
            )
            self.conn.commit()
            row_id = int(
                self.conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            )
        except Exception:
            return None
        self._export_event(
            "observed",
            {
                **self._event_header("observed_control_message"),
                "source": str(source or "unknown"),
                "control_target": str(control_target or "*"),
                "parameters": dict(parameters or {}),
                "parameter_groups": groups,
                "verdict": verdict,
                "cycle": cycle,
            },
        )
        return row_id

    def record_verdict(self, ledger_id: Optional[int], verdict: str) -> None:
        """Registra o veredito do CR Agent na entrada (DCD5/ICD3 do artigo)."""
        if ledger_id is None:
            return
        verdict = str(verdict or "allowed").lower()
        if verdict not in _VALID_VERDICTS:
            return
        try:
            self.conn.execute(
                "UPDATE cmf_control_ledger SET verdict = ? WHERE id = ?",
                (verdict, int(ledger_id)),
            )
            self.conn.commit()
        except Exception:
            return

    # ------------------------------------------------------------------
    # PMon / ImCD (post-action, reativo)
    # ------------------------------------------------------------------
    def note_network_observation(self, domain: str, metrics: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Alimenta o PMon; retorna degradacoes detectadas neste ciclo."""
        degradations: List[Dict[str, Any]] = []
        domain = str(domain or "unknown").lower()
        now = self._now()
        for metric, raw_value in (metrics or {}).items():
            value = self._to_float(raw_value)
            if value is None:
                continue
            key = f"{domain}.{str(metric).lower()}"
            history = self._pmon_history.setdefault(key, deque(maxlen=max(8, self.pmon_min_baseline_samples + 1)))
            lower_is_better = str(metric).lower() in _METRIC_LOWER_IS_BETTER
            baseline = None
            if len(history) >= self.pmon_min_baseline_samples:
                baseline = float(statistics.median(history))
                margin = baseline * (self.pmon_degradation_pct / 100.0)
                if lower_is_better:
                    degraded = value < baseline - margin
                else:
                    degraded = value > baseline + margin
                if degraded and baseline > 0:
                    severity = "critical" if margin >= max(abs(value - baseline), 1e-9) * 0.8 else "warning"
                    degradations.append({
                        "domain": domain,
                        "metric": str(metric).lower(),
                        "value": value,
                        "baseline": baseline,
                        "severity": severity,
                    })
            history.append(value)
        for degradation in degradations:
            self._note_degradation(degradation, now)
        # Counter ImCD conta ciclos de degradacao correlacionada (como os
        # counters por (source, parameter) do artigo), nao KPIs individuais:
        # varios KPIs degradando no MESMO ciclo contam 1 incremento.
        increment_keys: Dict[tuple, Dict[str, Any]] = {}
        for degradation in degradations:
            for counter in degradation.pop("_touched_counters", []):
                key = (
                    counter["source"],
                    counter["parameter"],
                    counter["domain"],
                )
                increment_keys[key] = counter
        for counter in increment_keys.values():
            self._increment_implicit_counter(counter, now)
        return degradations

    def _note_degradation(self, degradation: Dict[str, Any], now: float) -> None:
        domain = degradation["domain"]
        metric = degradation["metric"]
        correlated, touched = self._correlate_ledger(domain)
        try:
            self.conn.execute(
                "INSERT INTO cmf_kpi_degradations (observed_at, datetime, domain, metric, "
                "value, baseline, severity, correlated_sources_json) VALUES (?,?,?,?,?,?,?,?)",
                (
                    now,
                    datetime.fromtimestamp(now, timezone.utc).isoformat(),
                    domain,
                    metric,
                    float(degradation["value"]),
                    float(degradation["baseline"]),
                    degradation["severity"],
                    json.dumps(correlated, ensure_ascii=False),
                ),
            )
            self.conn.commit()
        except Exception:
            return
        self._export_event(
            "pmon",
            {
                **self._event_header("pmon_degradation"),
                "domain": domain,
                "metric": metric,
                "value": degradation["value"],
                "baseline": degradation["baseline"],
                "severity": degradation["severity"],
                "correlated_control_messages": correlated,
            },
        )
        for source, parameter in touched:
            counter_key = f"{source}|{parameter}|{domain}"
            counter = self._implicit_counters.setdefault(counter_key, {
                "source": source,
                "parameter": parameter,
                "domain": domain,
                "count": 0,
            })
            degradation["_touched_counters"] = \
                degradation.get("_touched_counters", []) + [counter]

    def _increment_implicit_counter(self, counter: Dict[str, Any], now: float) -> None:
        domain = counter["domain"]
        counter["count"] += 1
        self._record_counter(counter, now)
        if counter["count"] >= self.imcd_threshold:
            conflict = {
                "type": "implicit",
                "parameter": counter["parameter"],
                "source": counter["source"],
                "sources": [counter["source"]],
                "service_domain": domain,
                "degraded_metric": "aggregated_cycle",
                "count": counter["count"],
                "threshold": self.imcd_threshold,
            }
            counter["count"] = 0
            self._record_counter(counter, now)
            self._pending_implicit.append(conflict)
            self._export_event(
                "imcd",
                {**self._event_header("implicit_conflict"), **conflict},
            )

    def _correlate_ledger(self, domain: str) -> tuple:
        entries = self._active_entries()
        correlated: List[Dict[str, Any]] = []
        touched: List[tuple] = []
        for entry in entries:
            parameters = entry["parameters"]
            relevant = {}
            energy_action = str(parameters.get("energy_action", "") or "").upper()
            if energy_action in {"CONDITIONAL_REDUCE", "POWER_DOWN", "POWER_DOWN_ECO", "REDUCE_POWER"}:
                relevant["energy_action"] = energy_action
            for key in parameters:
                if "power_percent" in str(key).lower():
                    relevant["power_percent"] = parameters[key]
            if not relevant:
                continue
            correlated.append({
                "ledger_id": entry["id"],
                "source": entry["source"],
                "control_target": entry["control_target"],
                "parameters": relevant,
            })
            for parameter in sorted(relevant):
                touched.append((str(entry["source"]), parameter))
        return correlated, touched

    def _record_counter(self, counter: Dict[str, Any], now: float) -> None:
        try:
            self.conn.execute(
                "INSERT INTO cmf_implicit_counters (counter_key, source, parameter, domain, "
                "count, threshold, breached, updated_at) VALUES (?,?,?,?,?,?,?,?)",
                (
                    f"{counter['source']}|{counter['parameter']}|{counter['domain']}",
                    counter["source"],
                    counter["parameter"],
                    counter["domain"],
                    int(counter["count"]),
                    self.imcd_threshold,
                    int(counter["count"] >= self.imcd_threshold),
                    now,
                ),
            )
            self.conn.commit()
        except Exception:
            return

    def drain_implicit_conflicts(self) -> List[Dict[str, Any]]:
        """Entrega os conflitos implicit reportados desde a ultima decisao."""
        drained = self._pending_implicit
        self._pending_implicit = []
        return drained
