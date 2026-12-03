"""Faithful O-RAN Conflict Mitigation Framework (O-RAN_CMF_CM2023) & ControlLedger.

Implements:
  - Exact E2ControlMessage JSON schema
  - 4 SDL-equivalent tables in ControlLedger:
      1. RecentlyChangedParameters
      2. ParameterGroups (complete / incomplete + dynamic updates)
      3. RecentlyChangedParameterGroups
      4. RANKPIDegradationOccurrences
  - DCD (Direct Conflict Detection) -> exact DCD 5 Notify payload
  - ICD (Indirect Conflict Detection) -> exact ICD 7 Notify payload
  - PMon + ImCD (Implicit Conflict Detection) -> exact ImCD 9 Notify payload (>= M occurrences)
  - B3 Resolution (`sla_first` default, configurable `energy_first`)
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple


ROOT = Path(__file__).resolve().parents[1]
COMPLETE_GROUPS_PATH = ROOT / "config" / "cmf_parameter_groups_complete.json"
INCOMPLETE_GROUPS_PATH = ROOT / "config" / "cmf_parameter_groups_incomplete.json"

VALID_STATUSES = {"proposed", "blocked", "modified", "applied"}
POLICY_SLA_FIRST = {"xApp-SLAGuard": 3, "xApp-Slicer": 2, "xApp-EnergySaver": 1}
POLICY_ENERGY_FIRST = {"xApp-EnergySaver": 3, "xApp-SLAGuard": 2, "xApp-Slicer": 1}


@dataclass
class E2ControlMessage:
    source: str
    command: str
    targetParameter: str
    targetValue: Any
    targetCell: str
    t_sim_ms: int
    controlTimespan: int
    status: str = "proposed"

    def __post_init__(self) -> None:
        self.targetCell = str(self.targetCell)
        self.t_sim_ms = int(self.t_sim_ms)
        self.controlTimespan = int(self.controlTimespan)
        if self.status not in VALID_STATUSES:
            raise ValueError(f"Invalid E2ControlMessage status: {self.status!r}")

    def is_active_at(self, now_t_sim_ms: int) -> bool:
        return self.t_sim_ms <= now_t_sim_ms <= (self.t_sim_ms + self.controlTimespan)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "source": self.source,
            "command": self.command,
            "targetParameter": self.targetParameter,
            "targetValue": self.targetValue,
            "targetCell": self.targetCell,
            "t_sim_ms": self.t_sim_ms,
            "controlTimespan": self.controlTimespan,
            "status": self.status,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "E2ControlMessage":
        return cls(
            source=str(data["source"]),
            command=str(data.get("command", "Modify")),
            targetParameter=str(data["targetParameter"]),
            targetValue=data["targetValue"],
            targetCell=str(data["targetCell"]),
            t_sim_ms=int(data["t_sim_ms"]),
            controlTimespan=int(data["controlTimespan"]),
            status=str(data.get("status", "proposed")),
        )


class ControlLedger:
    """Four-table SDL-equivalent state store for CMF (O-RAN_CMF_CM2023)."""

    def __init__(self, parameter_groups_path: Optional[Path] = None) -> None:
        self.recently_changed_parameters: List[E2ControlMessage] = []
        self.parameter_groups: List[Dict[str, Any]] = []
        self.recently_changed_parameter_groups: Dict[Tuple[str, str], List[E2ControlMessage]] = {}
        self.ran_kpi_degradation_occurrences: List[Dict[str, Any]] = []
        self.history: List[Dict[str, Any]] = []

        if parameter_groups_path is not None:
            self.load_parameter_groups(parameter_groups_path)

    def load_parameter_groups(self, path: Path) -> None:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, list):
            raise ValueError(f"ParameterGroups JSON must be a list: {path}")
        self.parameter_groups = raw

    def add_parameter_group(
        self,
        group_name: str,
        parameters: Iterable[Tuple[str, str]],
    ) -> None:
        """Dynamically add or update a group in ParameterGroups (used by ARMD in G2)."""
        param_entries = [
            {"changeTarget": str(target), "parameterName": str(name)}
            for target, name in parameters
        ]
        for group in self.parameter_groups:
            if group.get("groupName") == group_name:
                existing = {
                    (p.get("changeTarget", "Cell"), p.get("parameterName"))
                    for p in group.get("parameters", [])
                }
                for entry in param_entries:
                    key = (entry["changeTarget"], entry["parameterName"])
                    if key not in existing:
                        group.setdefault("parameters", []).append(entry)
                        existing.add(key)
                return
        self.parameter_groups.append({"groupName": group_name, "parameters": param_entries})

    def groups_for_parameter(self, parameter_name: str, change_target: str = "Cell") -> List[str]:
        matched: List[str] = []
        for group in self.parameter_groups:
            for item in group.get("parameters", []):
                if (
                    item.get("parameterName") == parameter_name
                    and item.get("changeTarget", "Cell") == change_target
                ):
                    matched.append(str(group["groupName"]))
                    break
        return matched

    def prune_expired(self, now_t_sim_ms: int) -> None:
        self.recently_changed_parameters = [
            msg for msg in self.recently_changed_parameters if msg.is_active_at(now_t_sim_ms)
        ]
        rebuilt: Dict[Tuple[str, str], List[E2ControlMessage]] = {}
        for key, msgs in self.recently_changed_parameter_groups.items():
            active = [msg for msg in msgs if msg.is_active_at(now_t_sim_ms)]
            if active:
                rebuilt[key] = active
        self.recently_changed_parameter_groups = rebuilt

    def record_history(self, msg: E2ControlMessage) -> None:
        self.history.append(msg.to_dict())

    def commit_active(self, msg: E2ControlMessage, now_t_sim_ms: int) -> None:
        """Store an applied/modified decision in RecentlyChangedParameters & Groups."""
        self.prune_expired(now_t_sim_ms)
        # Replace older entry from the exact same (source, targetCell, targetParameter)
        self.recently_changed_parameters = [
            existing
            for existing in self.recently_changed_parameters
            if not (
                existing.source == msg.source
                and existing.targetCell == msg.targetCell
                and existing.targetParameter == msg.targetParameter
            )
        ]
        self.recently_changed_parameters.append(msg)

        for group_name in self.groups_for_parameter(msg.targetParameter):
            key = (msg.targetCell, group_name)
            group_list = [
                existing
                for existing in self.recently_changed_parameter_groups.get(key, [])
                if not (
                    existing.source == msg.source
                    and existing.targetParameter == msg.targetParameter
                )
            ]
            group_list.append(msg)
            self.recently_changed_parameter_groups[key] = group_list

    def supersede(self, target_cell: str, target_parameter: str, source: str) -> None:
        self.recently_changed_parameters = [
            msg
            for msg in self.recently_changed_parameters
            if not (
                msg.targetCell == str(target_cell)
                and msg.targetParameter == target_parameter
                and msg.source == source
            )
        ]
        for group_name in self.groups_for_parameter(target_parameter):
            key = (str(target_cell), group_name)
            if key in self.recently_changed_parameter_groups:
                self.recently_changed_parameter_groups[key] = [
                    msg
                    for msg in self.recently_changed_parameter_groups[key]
                    if not (msg.targetParameter == target_parameter and msg.source == source)
                ]
                if not self.recently_changed_parameter_groups[key]:
                    del self.recently_changed_parameter_groups[key]


class FaithfulCMF:
    """Faithful O-RAN CMF (DCD, ICD, PMon + ImCD, and static priority CR)."""

    def __init__(
        self,
        *,
        groups_mode: str = "complete",
        parameter_groups_path: Optional[Path] = None,
        resolution_policy: str = "sla_first",
        pmon_degradation_pct: float = 15.0,
        imcd_recurrence_m: int = 2,
    ) -> None:
        if parameter_groups_path is None:
            parameter_groups_path = (
                COMPLETE_GROUPS_PATH if groups_mode == "complete" else INCOMPLETE_GROUPS_PATH
            )
        self.groups_mode = groups_mode
        self.ledger = ControlLedger(parameter_groups_path=parameter_groups_path)
        self.resolution_policy = resolution_policy
        self.priority_map = (
            POLICY_ENERGY_FIRST if resolution_policy == "energy_first" else POLICY_SLA_FIRST
        )
        self.pmon_degradation_pct = float(pmon_degradation_pct)
        self.imcd_recurrence_m = max(1, int(imcd_recurrence_m))
        self.events: List[Dict[str, Any]] = []
        # Track decision identities already covered by DCD/ICD per (cell, t_sim_ms)
        self._covered_decisions: set[Tuple[str, str, str, int]] = set()
        self._imcd_pattern_counts: Dict[Tuple[str, str, Tuple[Tuple[str, str], ...]], List[Dict[str, Any]]] = {}
        self._imcd_last_notified_len: Dict[Tuple[str, str, Tuple[Tuple[str, str], ...]], int] = {}

    def _priority(self, source: str) -> int:
        return int(self.priority_map.get(source, 0))

    @staticmethod
    def _values_diverge(v1: Any, v2: Any) -> bool:
        try:
            return abs(float(v1) - float(v2)) > 1e-6
        except (TypeError, ValueError):
            return str(v1) != str(v2)

    def detect_direct(
        self,
        msg: E2ControlMessage,
        now_t_sim_ms: int,
    ) -> Optional[Dict[str, Any]]:
        """DCD: same (targetCell, targetParameter), distinct source, divergent value within controlTimespan."""
        self.ledger.prune_expired(now_t_sim_ms)
        conflicts: List[E2ControlMessage] = []
        for active in self.ledger.recently_changed_parameters:
            if (
                active.targetCell == msg.targetCell
                and active.targetParameter == msg.targetParameter
                and active.source != msg.source
                and self._values_diverge(active.targetValue, msg.targetValue)
            ):
                conflicts.append(active)
        if not conflicts:
            return None
        decisions = [*conflicts, msg]
        for d in decisions:
            self._covered_decisions.add((d.targetCell, d.source, d.targetParameter, d.t_sim_ms))
        return {
            "source": "DCD",
            "command": "Notify",
            "conflictType": "direct",
            "targetCell": msg.targetCell,
            "targetParameter": msg.targetParameter,
            "t_sim_ms": int(now_t_sim_ms),
            "decisions": [d.to_dict() for d in decisions],
        }

    def detect_indirect(
        self,
        msg: E2ControlMessage,
        now_t_sim_ms: int,
    ) -> List[Dict[str, Any]]:
        """ICD: distinct sources writing distinct parameters in the same ParameterGroup for the same cell."""
        self.ledger.prune_expired(now_t_sim_ms)
        notifications: List[Dict[str, Any]] = []
        for group_name in self.ledger.groups_for_parameter(msg.targetParameter):
            key = (msg.targetCell, group_name)
            group_entries = self.ledger.recently_changed_parameter_groups.get(key, [])
            conflicts = [
                active
                for active in group_entries
                if active.source != msg.source and active.targetParameter != msg.targetParameter
            ]
            if not conflicts:
                continue
            decisions = [*conflicts, msg]
            for d in decisions:
                self._covered_decisions.add((d.targetCell, d.source, d.targetParameter, d.t_sim_ms))
            notifications.append(
                {
                    "source": "ICD",
                    "command": "Notify",
                    "conflictType": "indirect",
                    "groupName": group_name,
                    "targetCell": msg.targetCell,
                    "t_sim_ms": int(now_t_sim_ms),
                    "decisions": [d.to_dict() for d in decisions],
                }
            )
        return notifications

    def process_message_batch(
        self,
        proposals: List[E2ControlMessage],
        now_t_sim_ms: int,
    ) -> Tuple[List[E2ControlMessage], List[Dict[str, Any]]]:
        """Run DCD/ICD + B3 priority resolution on a batch of proposed messages at `now_t_sim_ms`."""
        self.ledger.prune_expired(now_t_sim_ms)
        # Process higher-priority proposals first for deterministic SLA-first (or Energy-first) arbitration
        ordered = sorted(
            proposals,
            key=lambda m: (-self._priority(m.source), m.targetCell, m.targetParameter, m.source),
        )
        batch_events: List[Dict[str, Any]] = []
        resolved: List[E2ControlMessage] = []

        for raw_msg in ordered:
            msg = E2ControlMessage.from_dict(raw_msg.to_dict())
            msg.status = "proposed"

            dcd_event = self.detect_direct(msg, now_t_sim_ms)
            icd_events = self.detect_indirect(msg, now_t_sim_ms)
            if dcd_event is not None:
                batch_events.append(dcd_event)
            batch_events.extend(icd_events)

            blocked_by_higher = False
            to_supersede: List[E2ControlMessage] = []

            # Inspect conflicting active decisions returned by DCD and ICD
            conflicting_active: List[E2ControlMessage] = []
            if dcd_event is not None:
                for d_dict in dcd_event["decisions"][:-1]:
                    conflicting_active.append(E2ControlMessage.from_dict(d_dict))
            for ev in icd_events:
                for d_dict in ev["decisions"][:-1]:
                    conflicting_active.append(E2ControlMessage.from_dict(d_dict))

            my_prio = self._priority(msg.source)
            for other in conflicting_active:
                other_prio = self._priority(other.source)
                if other_prio >= my_prio:
                    blocked_by_higher = True
                    break
                to_supersede.append(other)

            if blocked_by_higher:
                msg.status = "blocked"
                self.ledger.record_history(msg)
                resolved.append(msg)
                continue

            for lower in to_supersede:
                self.ledger.supersede(lower.targetCell, lower.targetParameter, lower.source)

            msg.status = "applied"
            self.ledger.record_history(msg)
            self.ledger.commit_active(msg, now_t_sim_ms)
            resolved.append(msg)

        self.events.extend(batch_events)
        return resolved, batch_events

    def observe_perf_stream(
        self,
        now_t_sim_ms: int,
        target_cell: str,
        observed_kpis: Dict[str, float],
        baseline_kpis: Optional[Dict[str, float]] = None,
    ) -> List[Dict[str, Any]]:
        """PMon + ImCD: observe 1s telemetry and detect recurring implicit conflicts."""
        self.ledger.prune_expired(now_t_sim_ms)
        cell_str = str(target_cell)
        base = baseline_kpis or {}

        degradations: List[Tuple[str, float, float, float]] = []
        thr_obs = float(observed_kpis.get("CameraThroughput", 30.0))
        thr_base = float(base.get("CameraThroughput", 27.5))
        if thr_base > 0.0:
            drop_pct = ((thr_base - thr_obs) / thr_base) * 100.0
            if thr_obs < 25.0 or drop_pct >= self.pmon_degradation_pct:
                degradations.append(("CameraThroughput", thr_base, thr_obs, max(0.0, drop_pct)))

        lat_obs = float(observed_kpis.get("CameraP95Latency", 15.0))
        lat_base = float(base.get("CameraP95Latency", 20.0))
        if lat_base > 0.0:
            inc_pct = ((lat_obs - lat_base) / lat_base) * 100.0
            if lat_obs > 100.0 or (lat_obs > 30.0 and inc_pct >= self.pmon_degradation_pct):
                degradations.append(("CameraP95Latency", lat_base, lat_obs, max(0.0, inc_pct)))

        sens_obs = float(observed_kpis.get("SensorDelivery", 1.0))
        sens_base = float(base.get("SensorDelivery", 0.99))
        if sens_base > 0.0:
            sdrop_pct = ((sens_base - sens_obs) / sens_base) * 100.0
            if sens_obs < 0.95 or sdrop_pct >= 5.0:
                degradations.append(("SensorDelivery", sens_base, sens_obs, max(0.0, sdrop_pct)))

        if not degradations:
            return []

        active_cell_decisions = [
            msg
            for msg in self.ledger.recently_changed_parameters
            if msg.targetCell == cell_str and msg.status in {"applied", "modified"}
        ]
        if not active_cell_decisions:
            return []

        # Decisions not already explained by DCD/ICD in this cell window
        uncovered = [
            msg
            for msg in active_cell_decisions
            if (msg.targetCell, msg.source, msg.targetParameter, msg.t_sim_ms) not in self._covered_decisions
        ]
        if not uncovered:
            return []

        emitted: List[Dict[str, Any]] = []
        sig = tuple(sorted({(d.source, d.targetParameter) for d in uncovered}))
        for kpi_name, b_val, o_val, deg_pct in degradations:
            occ = {
                "KPI": kpi_name,
                "targetCell": cell_str,
                "t_sim_ms": int(now_t_sim_ms),
                "baselineValue": round(b_val, 4),
                "observedValue": round(o_val, 4),
                "degradationPct": round(deg_pct, 2),
                "conflictingDecisions": [d.to_dict() for d in uncovered],
            }
            self.ledger.ran_kpi_degradation_occurrences.append(occ)
            pkey = (kpi_name, cell_str, sig)
            bucket = self._imcd_pattern_counts.setdefault(pkey, [])
            bucket.append(occ)

            if len(bucket) >= self.imcd_recurrence_m:
                last_notified = self._imcd_last_notified_len.get(pkey, 0)
                if len(bucket) > last_notified:
                    self._imcd_last_notified_len[pkey] = len(bucket)
                    note = {
                        "source": "ImCD",
                        "command": "Notify",
                        "conflictType": "implicit",
                        "degradKPI": kpi_name,
                        "targetCell": cell_str,
                        "t_sim_ms": int(now_t_sim_ms),
                        "degradOccurrences": list(bucket),
                    }
                    emitted.append(note)
                    self.events.append(note)
        return emitted
