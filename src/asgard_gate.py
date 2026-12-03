"""Fail-Closed Gate (G2) for ASGARD pre-actuation safety verification."""

from __future__ import annotations

import csv
import json
import math
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from asgard_shadow import ShadowEnsemble

DEFAULT_SAFE_ACTION: Dict[str, int] = {
    "tx_power_pct": 100,
    "cell_sleep": 0,
    "prb_alloc_pct": 50,
    "dl_symbols_bp": 10000,
    "prb_priority_bp": 5000,
}


class FailClosedGate:
    """Blocks unsafe, anomalous, or late actions before RAN actuation."""

    def __init__(
        self,
        *,
        predictor: Any,
        z_margin: float = 1.0,
        near_rt_budget_ms: float = 10.0,
        modeled_latency_ms: float = 0.0,
        enforce_wall_timeout: bool = False,
        thr_sla_mbps: float = 25.0,
        p95_sla_ms: float = 100.0,
        sensor_sla_ratio: float = 0.95,
    ) -> None:
        self.predictor = predictor
        self.z_margin = float(z_margin)
        self.near_rt_budget_ms = float(near_rt_budget_ms)
        self.modeled_latency_ms = float(modeled_latency_ms)
        self.enforce_wall_timeout = bool(enforce_wall_timeout)
        self.thr_sla_mbps = float(thr_sla_mbps)
        self.p95_sla_ms = float(p95_sla_ms)
        self.sensor_sla_ratio = float(sensor_sla_ratio)
        self._last_safe: Dict[str, Dict[str, int]] = {}

    def get_last_safe(self, cell_id: str) -> Dict[str, int]:
        return dict(self._last_safe.get(str(cell_id), DEFAULT_SAFE_ACTION))

    def observe_outcome(
        self,
        *,
        cell_id: str,
        tel: Dict[str, float],
        sens_deliv: float,
    ) -> None:
        """Update last known safe action only when current observed state satisfies SLA."""
        cid = str(cell_id)
        if (
            int(tel.get("cell_sleep", 0)) == 0
            and float(tel["cam_thr_mbps"]) >= self.thr_sla_mbps
            and float(tel["cam_p95_ms"]) <= self.p95_sla_ms
            and float(sens_deliv) >= self.sensor_sla_ratio
        ):
            self._last_safe[cid] = {
                "tx_power_pct": max(25, min(100, int(tel["tx_power_pct"]))),
                "cell_sleep": 0,
                "prb_alloc_pct": max(10, min(100, int(tel["prb_alloc_pct"]))),
                "dl_symbols_bp": max(1000, min(10000, int(tel["dl_symbols_bp"]))),
                "prb_priority_bp": max(1000, min(10000, int(tel["prb_priority_bp"]))),
            }

    @staticmethod
    def _is_finite_dict(d: Dict[str, float]) -> bool:
        return all(isinstance(v, (int, float)) and math.isfinite(float(v)) for v in d.values())

    def check_prediction_safe(
        self,
        *,
        mean: Dict[str, float],
        std: Dict[str, float],
    ) -> Tuple[bool, str]:
        if not (self._is_finite_dict(mean) and self._is_finite_dict(std)):
            return False, "fault_non_finite_prediction"

        lcb_thr = float(mean["cam_thr_mbps"]) - self.z_margin * float(std["cam_thr_mbps"])
        ucb_p95 = float(mean["cam_p95_ms"]) + self.z_margin * float(std["cam_p95_ms"])
        lcb_sens = float(mean["sensor_delivery_ratio"]) - self.z_margin * float(
            std["sensor_delivery_ratio"]
        )

        reasons: List[str] = []
        if lcb_thr < self.thr_sla_mbps:
            reasons.append("sla_risk_thr")
        if ucb_p95 > self.p95_sla_ms:
            reasons.append("sla_risk_p95")
        if lcb_sens < self.sensor_sla_ratio:
            reasons.append("sla_risk_sensor")
        if reasons:
            return False, "+".join(reasons)
        return True, "ok"

    def evaluate_candidates(
        self,
        *,
        t_sim_ms: int,
        cell_id: str,
        tel: Dict[str, float],
        prev_tel: Optional[Dict[str, float]],
        sens_deliv: float,
        candidates: Sequence[Tuple[str, Dict[str, int]]],
    ) -> Dict[str, Any]:
        """Evaluate candidate actions via Shadow Predictor in a single batched pass.

        Returns per-candidate status + prediction + measured `wall_ms`.
        On any predictor exception, NaN/Inf, or Near-RT timeout, EVERY candidate
        is blocked fail-closed and `safe_fallback` holds `last_safe_action`.
        """
        cid = str(cell_id)
        safe_fallback = self.get_last_safe(cid)
        actions = [dict(act) for _, act in candidates]
        labels = [str(lbl) for lbl, _ in candidates]

        t0 = time.perf_counter()
        fault_reason: Optional[str] = None
        means: List[Dict[str, float]] = []
        stds: List[Dict[str, float]] = []
        pred_wall_ms = 0.0

        try:
            means, stds, pred_wall_ms = self.predictor.predict_candidates(
                tel=tel,
                prev_tel=prev_tel,
                sens_deliv=sens_deliv,
                actions=actions,
            )
            wall_ms = max(float(pred_wall_ms), (time.perf_counter() - t0) * 1000.0)
            effective_lat_ms = wall_ms if self.enforce_wall_timeout else self.modeled_latency_ms
            if len(means) != len(actions) or len(stds) != len(actions):
                fault_reason = "fault_shape_mismatch"
            elif effective_lat_ms > self.near_rt_budget_ms:
                fault_reason = "timeout_near_rt_budget"
        except Exception as exc:  # fail-closed on any runtime/numerical exception
            wall_ms = (time.perf_counter() - t0) * 1000.0
            fault_reason = f"fault_exception:{type(exc).__name__}"

        evaluated: List[Dict[str, Any]] = []
        for idx, (lbl, act) in enumerate(zip(labels, actions)):
            if fault_reason is not None:
                m = means[idx] if idx < len(means) else {}
                s = stds[idx] if idx < len(stds) else {}
                ok, reason = False, fault_reason
            else:
                m = means[idx]
                s = stds[idx]
                ok, reason = self.check_prediction_safe(mean=m, std=s)

            evaluated.append(
                {
                    "t_sim_ms": int(t_sim_ms),
                    "targetCell": cid,
                    "candidateLabel": lbl,
                    "decision": "admitted" if ok else "blocked",
                    "reason": reason,
                    "z_margin": self.z_margin,
                    "modeled_latency_ms": round(self.modeled_latency_ms, 4),
                    "pred_mean": {k: round(float(v), 4) for k, v in m.items()} if m else {},
                    "pred_std": {k: round(float(v), 4) for k, v in s.items()} if s else {},
                    "candidate_action": act,
                }
            )

        return {
            "cell_id": cid,
            "wall_ms": float(wall_ms),
            "safe_fallback": safe_fallback,
            "evaluated": evaluated,
        }

    def gate_action(
        self,
        *,
        t_sim_ms: int,
        cell_id: str,
        tel: Dict[str, float],
        prev_tel: Optional[Dict[str, float]],
        sens_deliv: float,
        candidate_action: Dict[str, int],
        candidate_label: str = "proposed",
    ) -> Tuple[Dict[str, int], bool, str, Dict[str, Any]]:
        """Single-action convenience wrapper returning (applied_action, allowed, reason, event)."""
        res = self.evaluate_candidates(
            t_sim_ms=t_sim_ms,
            cell_id=cell_id,
            tel=tel,
            prev_tel=prev_tel,
            sens_deliv=sens_deliv,
            candidates=[(candidate_label, candidate_action)],
        )
        ev = res["evaluated"][0]
        allowed = ev["decision"] == "admitted"
        applied = dict(candidate_action) if allowed else dict(res["safe_fallback"])
        ev["applied_action"] = applied
        return applied, allowed, ev["reason"], ev


def evaluate_offline_gate_counterfactuals(
    *,
    predictor: ShadowEnsemble,
    X: np.ndarray,
    Y: np.ndarray,
    z_margin: float,
    thr_sla_mbps: float = 25.0,
    p95_sla_ms: float = 100.0,
    sensor_sla_ratio: float = 0.95,
) -> Dict[str, Any]:
    """Calibrate z_margin on labeled val transitions: block recall vs false-veto rate."""
    mean, std, wall_ms = predictor.predict_batch(X)
    lcb_thr = mean[:, 0] - z_margin * std[:, 0]
    ucb_p95 = mean[:, 1] + z_margin * std[:, 1]
    lcb_sens = mean[:, 2] - z_margin * std[:, 2]
    blocked = (lcb_thr < thr_sla_mbps) | (ucb_p95 > p95_sla_ms) | (lcb_sens < sensor_sla_ratio)

    true_viol = (Y[:, 0] < thr_sla_mbps) | (Y[:, 1] > p95_sla_ms) | (Y[:, 2] < sensor_sla_ratio)
    true_safe = ~true_viol

    tp = int(np.sum(blocked & true_viol))
    fp = int(np.sum(blocked & true_safe))  # false vetoes
    fn = int(np.sum((~blocked) & true_viol))
    tn = int(np.sum((~blocked) & true_safe))

    recall = tp / (tp + fn) if (tp + fn) else 1.0
    precision = tp / (tp + fp) if (tp + fp) else 1.0
    false_veto_rate = fp / int(np.sum(true_safe)) if np.sum(true_safe) else 0.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0
    return {
        "z_margin": float(z_margin),
        "tp_prevented_violations": tp,
        "fp_false_vetoes": fp,
        "fn_missed_violations": fn,
        "tn_admitted_safe": tn,
        "violation_recall": round(recall, 4),
        "veto_precision": round(precision, 4),
        "false_veto_rate": round(false_veto_rate, 4),
        "f1": round(f1, 4),
        "batch_wall_ms": round(wall_ms, 3),
    }


def summarize_gate_events(
    gate_events_jsonl: Path,
    perf_csv: Optional[Path] = None,
    *,
    thr_sla_mbps: float = 25.0,
    p95_sla_ms: float = 100.0,
    sensor_sla_ratio: float = 0.95,
) -> Dict[str, Any]:
    """Summarize runtime gate activations, block causes, and conservative-veto diagnostics."""
    records = [
        json.loads(line)
        for line in Path(gate_events_jsonl).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    total_candidates = len(records)
    admitted = sum(1 for r in records if r.get("decision") == "admitted")
    blocked = [r for r in records if r.get("decision") == "blocked"]

    sla_blocks = 0
    fault_blocks = 0
    timeout_blocks = 0
    mean_safe_vetoes = 0  # candidate mean alone looked SLA-safe, vetoed by uncertainty/fault/timeout

    for r in blocked:
        reason = str(r.get("reason", ""))
        if "timeout" in reason:
            timeout_blocks += 1
        elif "fault" in reason:
            fault_blocks += 1
        elif "sla_risk" in reason:
            sla_blocks += 1

        pm = r.get("pred_mean", {})
        if (
            pm
            and float(pm.get("cam_thr_mbps", 0.0)) >= thr_sla_mbps
            and float(pm.get("cam_p95_ms", 9999.0)) <= p95_sla_ms
            and float(pm.get("sensor_delivery_ratio", 0.0)) >= sensor_sla_ratio
        ):
            mean_safe_vetoes += 1

    steps_with_fallback = len(
        {
            (int(r["t_sim_ms"]), str(r["targetCell"]))
            for r in records
            if r.get("selected_via") == "fail_closed_fallback"
        }
    )

    fallback_sla_ok = 0
    fallback_sla_total = 0
    if perf_csv and Path(perf_csv).is_file():
        perf_by_t: Dict[int, Dict[str, str]] = {}
        for row in csv.DictReader(Path(perf_csv).open("r", encoding="utf-8")):
            perf_by_t[int(row["t_sim_ms"])] = row
        seen_fb = set()
        for r in records:
            if r.get("selected_via") != "fail_closed_fallback":
                continue
            key = (int(r["t_sim_ms"]), str(r["targetCell"]))
            if key in seen_fb:
                continue
            seen_fb.add(key)
            nxt = perf_by_t.get(int(r["t_sim_ms"]) + 1000)
            if nxt is not None:
                fallback_sla_total += 1
                cam_idx = int(r["targetCell"]) - 1
                ok = (
                    float(nxt[f"cam{cam_idx}_thr_mbps"]) >= thr_sla_mbps
                    and float(nxt[f"cam{cam_idx}_p95_ms"]) <= p95_sla_ms
                    and float(nxt["sensor_delivery_ratio"]) >= sensor_sla_ratio
                )
                if ok:
                    fallback_sla_ok += 1

    return {
        "total_candidate_evals": total_candidates,
        "admitted_candidates": admitted,
        "blocked_candidates": len(blocked),
        "block_rate": round(len(blocked) / total_candidates, 4) if total_candidates else 0.0,
        "blocked_sla_risk": sla_blocks,
        "blocked_fault": fault_blocks,
        "blocked_timeout": timeout_blocks,
        "mean_safe_conservative_vetoes": mean_safe_vetoes,
        "steps_with_fail_closed_fallback": steps_with_fallback,
        "fallback_next_step_sla_ok": fallback_sla_ok,
        "fallback_next_step_sla_total": fallback_sla_total,
    }
