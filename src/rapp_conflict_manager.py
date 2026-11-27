"""Scenario-specific conflict classification and mitigation for GreenRAN.

Dois caminhos coexistem, com origem rotulada por decisão:

- **Caminho do artigo** (Adamczyk & Kliks 2023): mensagens de controle de
  fontes independentes (``service_guard``/``energy_saver``) passam pelo
  CD Agent (DCD/ICD pre-action) e o ImCD reativo (PMon + counters).
  Endpoint: ``process_control_messages``.
- **Regra operacional local** (adaptada): alvo da intent de energia +
  estado de serviço. Não é o método DCD/ICD do artigo. Endpoint:
  ``resolve_baseline_intents`` (contrato legado preservado).

Resolution remains strategy-pluggable:
disabled | priority_service | priority_energy.
"""

from __future__ import annotations

import math
import os
from typing import Any, Dict, List, Optional, Tuple

from rapp_cmf_cd_agent import CMFCDAgent
from rapp_cr_agent import CRConflictResolutionAgent
from cmf_control_message import (
    ENERGY_REDUCTION_ACTIONS,
    build_cycle_messages,
)


VALID_CMF_STRATEGIES = {"disabled", "priority_service", "priority_energy"}


_VALID_MODES = {"disabled", "shadow", "cooperative", "standalone"}
_CAPACITY_PARAMETERS = (
    "power_percent",
    "total_budget_fraction",
    "usable_budget",
    "r_ran",
    "r_ai",
)
_NUMERIC_TOLERANCE = 1e-6
def _number(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _config_float(key: str, default: float, env_name: str = "") -> float:
    """Param do runtime config com override opcional por env (PMon/ImCD)."""
    raw = os.environ.get(env_name) if env_name else ""
    if raw:
        value = _number(raw)
        if value is not None:
            return value
    try:
        from greenran_runtime import load_runtime_config

        value = _number(
            (load_runtime_config().get("orchestrator") or {}).get(key)
        )
        if value is not None:
            return value
    except Exception:
        pass
    return default


def _config_str(key: str, default: str, env_name: str = "") -> str:
    """Param string do runtime config com override opcional por env."""
    raw = os.environ.get(env_name) if env_name else ""
    raw = str(raw or "").strip()
    if raw:
        return raw
    try:
        from greenran_runtime import load_runtime_config

        value = (load_runtime_config().get("orchestrator") or {}).get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    except Exception:
        pass
    return default


def _service_state_context(
    slicer_intent: Optional[Dict[str, Any]],
    vehicle_intent: Optional[Dict[str, Any]],
    decision: Dict[str, Any],
) -> Tuple[List[str], List[str], Dict[str, List[str]]]:
    """Estados de serviço (CRITICAL/WARNING) para o caminho local."""
    service_intents = {
        "camera": slicer_intent if isinstance(slicer_intent, dict) else {},
        "vehicle": vehicle_intent if isinstance(vehicle_intent, dict) else {},
    }
    app2_metrics = decision.get("app2_metrics")
    app2_violation = str(decision.get("priority_violation") or "").upper()
    if app2_violation == "SENSOR_P95_PROTECTION" or (
        isinstance(app2_metrics, dict)
        and app2_metrics.get("available")
        and app2_violation in {"APP2_MTC_CRITICAL", "APP2_MTC_WARNING"}
    ):
        service_intents["sensor"] = {
            "STATE": (
                "WARNING"
                if app2_violation == "APP2_MTC_WARNING"
                else "CRITICAL"
            )
        }
    critical: List[str] = []
    warning: List[str] = []
    for domain, intent in service_intents.items():
        state = str(intent.get("STATE") or intent.get("state") or "").strip().upper()
        if state in {"CRITICAL", "BLOCKED"}:
            critical.append(domain)
        elif state in {"WARNING", "CONDITIONAL"}:
            warning.append(domain)
    return critical, warning, service_intents


def _proposal_intents(proposal: Dict[str, Any]) -> Dict[str, Any]:
    energy = proposal.get("energy_advice")
    energy = energy if isinstance(energy, dict) else {}
    resource = (
        proposal.get("resource_allocation")
        or proposal.get("resource_advice")
        or proposal.get("resource_proposal")
        or {}
    )
    resource = resource if isinstance(resource, dict) else {}

    intents: Dict[str, Any] = {}
    verdict = proposal.get("verdict") or proposal.get("expected_energy_saver") or proposal.get("decision")
    if verdict is not None:
        intents["network.verdict"] = str(verdict).strip().upper()
    action = proposal.get("action") or proposal.get("expected_action") or energy.get("action")
    if action is not None:
        intents["network.action"] = str(action).strip().upper()

    for key in _CAPACITY_PARAMETERS:
        value = resource.get(key, proposal.get(key))
        if key == "power_percent":
            value = energy.get("power_percent", value)
        if value is not None and _number(value) is not None:
            intents[f"radio_capacity.{key}"] = _number(value)

    cell_power = proposal.get("power_percent_by_cell", resource.get("power_percent_by_cell"))
    if isinstance(cell_power, dict):
        for cell, value in cell_power.items():
            numeric = _number(value)
            if numeric is not None:
                intents[f"radio_power.cell:{cell}"] = numeric
    return intents


class RAppConflictManager:
    """Detect conflicts for either standalone xApps or assistant proposals."""

    def __init__(
        self,
        mode: str = "disabled",
        strategy: str = "priority_service",
        cd_agent: Optional[CMFCDAgent] = None,
        use_cd_agent: bool = True,
    ):
        normalized = str(mode or "disabled").strip().lower()
        if normalized not in _VALID_MODES:
            raise ValueError(
                f"invalid CMF mode {mode!r}; expected one of {sorted(_VALID_MODES)}"
            )
        self.mode = normalized
        # A strategy vem explícita de quem constrói (factory lê
        # GREENRAN_CMF_STRATEGY / runtime config). Sem fallback de env aqui
        # para o construtor testar de forma determinística.
        normalized_strategy = str(strategy or "priority_service").strip().lower()
        if normalized_strategy not in VALID_CMF_STRATEGIES:
            raise ValueError(
                f"invalid CMF strategy {strategy!r}; expected one of {sorted(VALID_CMF_STRATEGIES)}"
            )
        self.strategy = normalized_strategy
        self.cr_agent = CRConflictResolutionAgent(strategy=self.strategy)
        self.cd_agent: Optional[CMFCDAgent] = cd_agent
        if use_cd_agent and self.cd_agent is None and self.mode in {"standalone", "shadow"}:
            try:
                self.cd_agent = CMFCDAgent(
                    effective_window_s=_config_float(
                        "cmf_pmon_window_seconds", 60.0, "GREENRAN_CMF_PMON_WINDOW"
                    ),
                    imcd_threshold=int(
                        _config_float("cmf_imcd_threshold", 3, "GREENRAN_CMF_IMCD_THRESHOLD")
                    ),
                    pmon_degradation_pct=_config_float(
                        "cmf_pmon_degradation_pct", 25.0, "GREENRAN_CMF_PMON_DEGRADATION_PCT"
                    ),
                )
            except Exception:
                self.cd_agent = None

    @classmethod
    def from_environment(cls, cd_agent: Optional[CMFCDAgent] = None):
        """Monta o manager a partir de GREENRAN_CMF_MODE/STRATEGY.

        A env ``GREENRAN_CMF_MODE`` era exportada pelos scripts de
        campanha sem consumo em runtime; esta fábrica torna o valor
        operacional (default ``disabled`` — zero mudança de comportamento
        quando a env não existe).
        """
        mode = _config_str("cmf_mode", "disabled", "GREENRAN_CMF_MODE").lower()
        strategy = _config_str(
            "cmf_strategy", "priority_service", "GREENRAN_CMF_STRATEGY"
        ).lower()
        return cls(mode=mode, strategy=strategy, cd_agent=cd_agent)

    def analyze(
        self,
        armd_proposal: Optional[Dict[str, Any]],
        tasam_proposal: Optional[Dict[str, Any]],
    ) -> Dict[str, Any]:
        result: Dict[str, Any] = {
            "mode": self.mode,
            "active": self.mode != "disabled",
            "classification": "none",
            "conflicts": [],
            "resolution": "unchanged",
            "resolution_applied": False,
        }
        if self.mode == "disabled":
            return result

        armd = _proposal_intents(armd_proposal or {})
        tasam = _proposal_intents(tasam_proposal or {})
        conflicts = []
        direct_keys = sorted(set(armd) & set(tasam))
        for key in direct_keys:
            left, right = armd[key], tasam[key]
            different = (
                abs(left - right) > _NUMERIC_TOLERANCE
                if isinstance(left, (float, int)) and isinstance(right, (float, int))
                else left != right
            )
            if different:
                conflicts.append({
                    "type": "direct",
                    "parameter": key,
                    "armd_value": left,
                    "tasam_value": right,
                })

        armd_capacity = {
            key: value for key, value in armd.items()
            if key.startswith("radio_capacity.")
        }
        tasam_capacity = {
            key: value for key, value in tasam.items()
            if key.startswith("radio_capacity.")
        }
        if not (set(armd_capacity) & set(tasam_capacity)) and armd_capacity and tasam_capacity:
            conflicts.append({
                "type": "indirect",
                "parameter": "radio_capacity.shared_envelope",
                "armd_value": armd_capacity,
                "tasam_value": tasam_capacity,
            })

        classification = (
            "direct" if any(item["type"] == "direct" for item in conflicts)
            else "indirect" if conflicts
            else "none"
        )
        result["classification"] = classification
        result["conflicts"] = conflicts
        result["resolution"] = (
            "cooperative_hierarchy"
            if self.mode == "cooperative" and classification != "none"
            else "judge_unchanged"
        )
        return result

    def _legacy_service_result_skeleton(self, mode_active: bool) -> Dict[str, Any]:
        return {
            "mode": self.mode,
            "strategy": self.strategy,
            "active": mode_active,
            "classification": "none",
            "classification_source": "legacy_local_rule",
            "conflicts": [],
            "resolution": "baseline_unchanged",
            "resolution_applied": False,
            "verdict": "allowed",
            "controller": "baseline_service_states",
        }

    def resolve_baseline_intents(
        self,
        slicer_intent: Optional[Dict[str, Any]],
        energy_intent: Optional[Dict[str, Any]],
        vehicle_intent: Optional[Dict[str, Any]],
        decision: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Classify and resolve baseline intents using GreenRAN service states."""
        result = self._legacy_service_result_skeleton(self.mode == "standalone")
        if self.mode not in {"standalone", "shadow"}:
            return result

        critical, warning, _service_intents = _service_state_context(
            slicer_intent, vehicle_intent, decision
        )
        target = str(
            (energy_intent or {}).get("TARGET_DOMAIN")
            or (energy_intent or {}).get("target_domain")
            or ""
        ).strip().lower()
        energy_intent_dict = energy_intent if isinstance(energy_intent, dict) else {}
        energy_action = str(
            energy_intent_dict.get("ACTION")
            or decision.get("action")
            or ""
        ).strip().upper()
        if not energy_intent or energy_action not in ENERGY_REDUCTION_ACTIONS:
            return result
        affected = critical + warning
        if not affected:
            return result

        if target and target in affected:
            result["classification"] = "direct"
        else:
            result["classification"] = "indirect"
        result["conflicts"] = [{
            "type": result["classification"],
            "target_domain": target or "shared_radio",
            "affected_services": affected,
        }]
        if self.mode == "shadow":
            # Diagnóstico sem mutação: registra a classificação local e sai
            # antes do CR (shadow nunca altera a decisão em atuação).
            return result
        conflict_type = str(result["classification"])

        cr = self.cr_agent.resolve(
            conflict_type,
            [{"type": conflict_type, "non_article": True}],
            critical,
            warning,
            decision,
            energy_action=energy_action,
            conflict_noun="service-state",
        )
        result["resolution"] = cr["resolution"]
        result["resolution_applied"] = cr["resolution_applied"]
        result["verdict"] = cr["verdict"]
        return result

    # ------------------------------------------------------------------
    # Caminho do artigo: mensagens de controle -> DCD/ICD/ImCD -> CR
    # ------------------------------------------------------------------
    def process_control_messages(
        self,
        decision: Dict[str, Any],
        slicer_intent: Optional[Dict[str, Any]] = None,
        energy_intent: Optional[Dict[str, Any]] = None,
        vehicle_intent: Optional[Dict[str, Any]] = None,
        cycle: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Avalia o ciclo pelo fluxo do artigo (Fig. 3/4 do artigo).

        Nunca lança exceção: qualquer falha de CD/CR degrada para o
        resultado local sem interromper o ciclo do rApp.
        """
        result: Dict[str, Any] = {
            "schema": "greenran.cmf.process.v1",
            "mode": self.mode,
            "strategy": self.strategy,
            "active": self.mode in {"standalone", "shadow"},
            "classification": "none",
            "classification_article": "none",
            "classification_legacy": "none",
            "classification_source": "none",
            "conflicts": [],
            "article_conflicts": [],
            "resolution": "baseline_unchanged",
            "resolution_applied": False,
            "verdict": "allowed",
            "control_messages": [],
            "message_verdicts": {},
            "implicit_conflicts": [],
        }
        try:
            return self._process_control_messages_inner(
                result, decision, slicer_intent, energy_intent, vehicle_intent, cycle
            )
        except Exception as exc:  # pragma: no cover - defensive path
            result["error"] = f"{type(exc).__name__}: {exc}"
            return result

    def _process_article_detection(
        self,
        result: Dict[str, Any],
        decision: Dict[str, Any],
        energy_intent: Optional[Dict[str, Any]],
        cycle: Optional[int],
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Any], List[Dict[str, Any]]]:
        """Mensagem Infrastructure → CD Agent (DCD/ICD) — Fig. 2/3 do artigo.

        TODAS as mensagens de controle recebidas neste ciclo (redirecionadas
        pela Message Infrastructure ao CM) são salvas no ledger e comparadas
        contra as decisões de controle ainda em efeito. Cada mensagem fica
        com seu id de ledger para o veredito do CR ser registrado depois
        (DCD5/ICD3). O ImCD reativo é drenado ao final.
        """
        direct: List[Dict[str, Any]] = []
        indirect: List[Dict[str, Any]] = []
        implicit: List[Any] = []
        evaluated: List[Dict[str, Any]] = []
        if self.cd_agent is None:
            return direct, indirect, implicit, evaluated

        messages = build_cycle_messages(
            result["_critical"], result["_warning"], energy_intent, decision, cycle=cycle
        )

        # Cada nova mensagem é salva no Database e comparada às decisões
        # de controle atualmente em efeito (procedimento DCD/ICD).
        for message in messages:
            msg_direct = self.cd_agent.detect_direct(
                message.source,
                message.control_target,
                message.comparison_parameters(),
            )
            msg_indirect = self.cd_agent.detect_indirect(
                message.source,
                message.comparison_parameters(),
            )
            ledger_id = self.cd_agent.observe_control_message(
                source=message.source,
                control_target=message.control_target,
                parameters=message.comparison_parameters(),
                verdict="pending",
                control_span_s=message.control_span_s,
                cycle=cycle,
            )
            for item in msg_direct:
                direct.append({"message_source": message.source, **item})
            for item in msg_indirect:
                indirect.append({"message_source": message.source, **item})
            payload = message.to_payload()
            payload["ledger_id"] = ledger_id
            evaluated.append(payload)
            result["control_messages"].append(payload)

        # ImCD (post-action): correlação degradação-decisão cruza o
        # threshold e reporta conflitos implícitos ao CR.
        implicit = list(self.cd_agent.drain_implicit_conflicts())
        return direct, indirect, implicit, evaluated

    def _process_control_messages_inner(
        self,
        result: Dict[str, Any],
        decision: Dict[str, Any],
        slicer_intent: Optional[Dict[str, Any]],
        energy_intent: Optional[Dict[str, Any]],
        vehicle_intent: Optional[Dict[str, Any]],
        cycle: Optional[int],
    ) -> Dict[str, Any]:
        critical, warning, _service_intents = _service_state_context(
            slicer_intent, vehicle_intent, decision
        )
        result["_critical"] = critical
        result["_warning"] = warning
        result["_slicer_intent"] = slicer_intent
        result["_vehicle_intent"] = vehicle_intent

        # Caminho local (adaptado) — nunca deve faltar no resultado.
        legacy = self.resolve_baseline_intents(
            slicer_intent, energy_intent, vehicle_intent, decision
        )
        result["classification_legacy"] = legacy.get("classification", "none")
        result["legacy"] = legacy

        classification_article = "none"
        direct: List[Dict[str, Any]] = []
        indirect: List[Dict[str, Any]] = []
        implicit: List[Any] = []
        evaluated_messages: List[Dict[str, Any]] = []
        if self.mode in {"standalone", "shadow"}:
            (direct, indirect, implicit, evaluated_messages) = self._process_article_detection(
                result, decision, energy_intent, cycle
            )
            if direct:
                classification_article = "direct"
            elif indirect:
                classification_article = "indirect"
            elif implicit:
                classification_article = "implicit"
        result["classification_article"] = classification_article
        article_conflicts = (
            [{"type": "direct", "origin": "dcd", **item} for item in direct]
            + [{"type": "indirect", "origin": "icd", **item} for item in indirect]
        )
        result["article_conflicts"] = article_conflicts
        result["implicit_conflicts"] = [
            {"type": "implicit", "origin": "imcd", **item} for item in implicit
        ]

        # Classificação efetiva: artigo quando detecta, senão herda a local.
        if classification_article == "direct":
            effective = "direct"
            source = "article_dcd"
        elif classification_article == "indirect":
            effective = "indirect"
            source = "article_icd"
        elif classification_article == "implicit":
            effective = "implicit"
            source = "article_imcd"
        else:
            effective = str(legacy.get("classification", "none"))
            source = (
                "legacy_local_rule" if effective != "none" else "none"
            )
        result["classification"] = effective
        result["classification_source"] = source
        result["conflicts"] = (
            result["article_conflicts"] + result["implicit_conflicts"]
            if source != "legacy_local_rule"
            else list(legacy.get("conflicts") or [])
        )

        energy_intent_dict = energy_intent if isinstance(energy_intent, dict) else {}
        energy_action = str(
            energy_intent_dict.get("ACTION") or decision.get("action") or ""
        ).strip().upper()

        if self.mode == "standalone":
            if source.startswith("article_") and effective in {"direct", "indirect"}:
                cr = self.cr_agent.resolve(
                    effective,
                    result["article_conflicts"],
                    critical,
                    warning,
                    decision,
                    energy_action=energy_action,
                    conflict_noun="control-message",
                )
                result["resolution"] = cr["resolution"]
                result["resolution_applied"] = cr["resolution_applied"]
                result["verdict"] = cr["verdict"]
                # Sincroniza os campos com o contrato legado para auditoria.
                result["legacy"]["resolution"] = "superseded_by_article_path"
            elif effective == "implicit":
                result["resolution"] = "implicit_reported_not_applied"
                result["verdict"] = "allowed"
                result["resolution_applied"] = False
            else:
                result["resolution"] = legacy.get("resolution", "baseline_unchanged")
                result["resolution_applied"] = bool(legacy.get("resolution_applied"))
                result["verdict"] = legacy.get("verdict", "allowed")
        elif self.mode == "shadow":
            result["resolution"] = "shadow_observed"
            result["verdict"] = "allowed"
        else:
            result["resolution"] = legacy.get("resolution", "baseline_unchanged")
            result["resolution_applied"] = bool(legacy.get("resolution_applied"))
            result["verdict"] = legacy.get("verdict", "allowed")

        # Veredito do CR por mensagem (o CR Agent decide "which and when
        # the conflicting messages take effect", Fig. 2/3): a estratégia
        # define a fonte que prevalece; as demais são denied/modified.
        # ``verdict`` (nível de decisão) continua descrevendo o efeito na
        # atuação; ``message_verdicts`` é o registro DCD5/ICD3 por mensagem.
        winner_source = {
            "priority_service": "service_guard",
            "priority_energy": "energy_saver",
        }.get(self.strategy)
        message_verdicts: Dict[str, str] = {}
        if self.cd_agent is not None and self.mode in {"standalone", "shadow"}:
            for payload in evaluated_messages:
                msg_source = str(payload.get("source") or "")
                if self.mode == "shadow" or not article_conflicts:
                    msg_verdict = result["verdict"]
                elif winner_source is None:
                    msg_verdict = result["verdict"]
                elif msg_source == winner_source:
                    # A mensagem da fonte vencedora toma efeito.
                    msg_verdict = "allowed"
                elif result["resolution"] == "warning_service_guard":
                    msg_verdict = "modified"
                else:
                    msg_verdict = "blocked"
                message_verdicts[msg_source] = msg_verdict
                self.cd_agent.record_verdict(payload.get("ledger_id"), msg_verdict)
                payload["verdict"] = msg_verdict
                payload["classification_source"] = source
            result["message_verdicts"] = message_verdicts

        # Limpa chaves de trabalho privadas antes de devolver/serializar.
        for key in ("_critical", "_warning", "_slicer_intent", "_vehicle_intent"):
            result.pop(key, None)
        return result

    def note_metrics_from_decision(self, decision: Dict[str, Any]) -> int:
        """Alimenta o PMon com KPIs de serviço do snapshot da decisão.

        Devolve o total de degradações detectadas neste ciclo (o PMon é
        cronometrado junto ao ciclo, mas não gera os rótulos direct/
        indirect deste caminho).
        """
        if self.cd_agent is None:
            return 0
        detected = 0
        camera = decision.get("camera_metrics") or {}
        if isinstance(camera, dict):
            metrics = {}
            throughput = _number(camera.get("throughput_mbps"))
            latency = _number(camera.get("latency_ms"))
            if throughput is not None:
                metrics["throughput_mbps"] = throughput
            if latency is not None:
                metrics["latency_ms"] = latency
            if metrics:
                detected += len(
                    self.cd_agent.note_network_observation("camera", metrics)
                )
        vehicle = decision.get("vehicle_metrics") or {}
        if isinstance(vehicle, dict):
            metrics = {}
            latency = _number(vehicle.get("max_latency_ms"))
            loss = _number(vehicle.get("max_packet_loss_percent"))
            if latency is not None:
                metrics["max_latency_ms"] = latency
            if loss is not None:
                metrics["max_packet_loss_percent"] = loss
            if metrics:
                detected += len(
                    self.cd_agent.note_network_observation("vehicle", metrics)
                )
        return detected
