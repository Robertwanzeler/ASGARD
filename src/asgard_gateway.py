"""Synchronous simulated-time (t_sim_ms) ASGARD Control Gateway over Unix domain socket."""

from __future__ import annotations

import csv
import json
import os
import socket
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import torch

from asgard_armd import ARMDDetector
from asgard_candidates import ACTION_KEYS, N_SLOTS, apply_message_to_action, build_candidate_slots
from asgard_cmf import E2ControlMessage, FaithfulCMF
from asgard_gate import FailClosedGate
from asgard_shadow import ShadowEnsemble
from asgard_tasam import (
    add_slot_onehot,
    context_features,
    load_tasam_checkpoint,
    slot_features,
)
from asgard_xapps import CellTelemetry, XAppEnergySaver, XAppSLAGuard, XAppSlicer

TASAM_ARMS = {"A1", "A2", "A3"}


def _default_cell_action(cell: CellTelemetry) -> Dict[str, int]:
    return {
        "tx_power_pct": int(cell.tx_power_pct if cell.cell_sleep == 0 else 100),
        "cell_sleep": int(cell.cell_sleep),
        "prb_alloc_pct": int(cell.prb_alloc_pct),
        "dl_symbols_bp": int(cell.dl_symbols_bp),
        "prb_priority_bp": int(cell.prb_priority_bp),
    }


def _apply_message_to_action(act: Dict[str, int], msg: E2ControlMessage) -> None:
    apply_message_to_action(act, msg)


class AsgardControlGateway:
    """Runs one isolated arm loop (B0, B1, B3, G2_INTERVENTION, A4) synchronized on `t_sim_ms`."""

    def __init__(
        self,
        *,
        arm_id: str,
        socket_path: Path,
        output_dir: Path,
        seed: int = 0,
        cmf_policy: str = "sla_first",
        param_groups_mode: str = "incomplete",
        paired_b0_perf_csv: Optional[Path] = None,
        imcd_recurrence_m: int = 2,
        ttl_ms: int = 5000,
        models_dir: Optional[Path] = None,
        modeled_delay_ms: float = 0.0,
        tasam_ckpt: Optional[Path] = None,
        tasam_explore_sigma: Optional[float] = None,
        tasam_round_seed: int = 0,
    ) -> None:
        self.arm_id = arm_id.upper()
        if self.arm_id not in {"B0", "B1", "B3", "G2_INTERVENTION", "A4"} | TASAM_ARMS:
            raise ValueError(f"Unsupported arm_id: {arm_id!r}")
        self.seed = int(seed)
        self.socket_path = Path(socket_path)
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.ttl_ms = int(ttl_ms)
        self._tx_counter = 0
        self.models_dir = (
            Path(models_dir)
            if models_dir is not None
            else (Path(__file__).resolve().parents[1] / "models")
        )

        self.slicer = XAppSlicer(control_timespan_ms=self.ttl_ms)
        self.energy_saver = XAppEnergySaver(control_timespan_ms=self.ttl_ms)
        self.sla_guard = XAppSLAGuard(control_timespan_ms=self.ttl_ms)
        arbitrated = {"A4"} | TASAM_ARMS
        self.cmf = (
            FaithfulCMF(
                groups_mode=param_groups_mode,
                resolution_policy=cmf_policy,
                imcd_recurrence_m=imcd_recurrence_m,
            )
            if self.arm_id in ({"B3"} | arbitrated)
            else None
        )

        self.armd: Optional[ARMDDetector] = None
        self.shadow: Optional[ShadowEnsemble] = None
        self.gate: Optional[FailClosedGate] = None
        self.tasam = None
        self.tasam_explore_sigma = tasam_explore_sigma
        self._tasam_rng = np.random.default_rng([int(seed) & 0x7FFFFFFF, int(tasam_round_seed)])
        self.e_ref_j: float = 952.125
        if self.arm_id in arbitrated:
            torch.set_num_threads(1)
            cal_path = self.models_dir / "g2_calibration.json"
            cal: Dict[str, Any] = (
                json.loads(cal_path.read_text(encoding="utf-8")) if cal_path.is_file() else {}
            )
            if self.arm_id != "A1":  # A1 = no ARMD (manual groups only)
                self.armd = ARMDDetector.from_checkpoint(
                    self.models_dir / "armd_graphsage.pt",
                    tau_override=cal.get("armd_tau"),
                )
            self.shadow = ShadowEnsemble.from_checkpoint(self.models_dir / "shadow_predictor.pt")
            self.e_ref_j = float(cal.get("e_ref_j", getattr(self.shadow, "e_ref_j", 952.125)))
            self.gate = FailClosedGate(
                predictor=self.shadow,
                z_margin=float(cal.get("gate_z_margin", 0.0)),
                near_rt_budget_ms=float(cal.get("near_rt_budget_ms", 10.0)),
                modeled_latency_ms=float(modeled_delay_ms),
                enforce_wall_timeout=False,
            )
            if self.arm_id in TASAM_ARMS:
                if tasam_ckpt is None:
                    raise ValueError(f"Arm {self.arm_id} requires tasam_ckpt")
                self.tasam, _ = load_tasam_checkpoint(Path(tasam_ckpt))

        self._prev_telemetry: Dict[str, Dict[str, float]] = {}
        self._prev_actions: Dict[str, Dict[str, int]] = {}
        self._prev_tx_delta: Dict[str, int] = {}
        self._steps_since_switch: Dict[str, int] = {}
        self._prev_tx_sign: Dict[str, int] = {}
        self._prev_sleep_sign: Dict[str, int] = {}

        self.b0_baseline_by_t: Dict[int, Dict[str, Dict[str, float]]] = {}
        if paired_b0_perf_csv and paired_b0_perf_csv.is_file():
            for row in csv.DictReader(paired_b0_perf_csv.open("r", encoding="utf-8")):
                t_ms = int(row["t_sim_ms"])
                per_cell: Dict[str, Dict[str, float]] = {}
                for cid in ("2", "3", "4"):
                    cam_idx = int(cid) - 1
                    per_cell[cid] = {
                        "CameraThroughput": float(row[f"cam{cam_idx}_thr_mbps"]),
                        "CameraP95Latency": float(row[f"cam{cam_idx}_p95_ms"]),
                        "SensorDelivery": float(row["sensor_delivery_ratio"]),
                    }
                self.b0_baseline_by_t[t_ms] = per_cell

        self.proposed_path = self.output_dir / "proposed_messages.jsonl"
        self.ledger_path = self.output_dir / "control_ledger.jsonl"
        self.events_path = self.output_dir / "cmf_events.jsonl"
        self.applied_path = self.output_dir / "applied_actions.jsonl"
        self.gate_events_path = self.output_dir / "gate_events.jsonl"
        self.tasam_path = self.output_dir / "tasam_decisions.jsonl"
        self.rollout_path = self.output_dir / "tasam_rollout.jsonl"
        self.wall_lat_path = self.output_dir / "inference_wall_ms.csv"
        for p in (
            self.proposed_path,
            self.ledger_path,
            self.events_path,
            self.applied_path,
            self.gate_events_path,
            self.tasam_path,
            self.rollout_path,
        ):
            p.write_text("", encoding="utf-8")
        self.wall_lat_path.write_text("t_sim_ms,arm_id,wall_inference_ms\n", encoding="utf-8")

        self._stop_event = threading.Event()
        self._server_sock: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None
        self.error: Optional[BaseException] = None

    def _next_tx_id(self) -> int:
        self._tx_counter += 1
        return self._tx_counter

    def handle_step(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        wall_start = time.perf_counter()
        t_sim_ms = int(payload["t_sim_ms"])
        sens_deliv = float(payload.get("sensor_delivery_ratio", 1.0))

        cells: Dict[str, CellTelemetry] = {}
        actions: Dict[str, Dict[str, int]] = {}
        for cid, raw in sorted(payload.get("cells", {}).items()):
            cell = CellTelemetry(
                cell_id=str(cid),
                t_sim_ms=t_sim_ms,
                cam_thr_mbps=float(raw["cam_thr_mbps"]),
                cam_p95_ms=float(raw["cam_p95_ms"]),
                prb_util=float(raw["prb_util"]),
                tx_power_pct=int(raw["tx_power_pct"]),
                cell_sleep=int(raw["cell_sleep"]),
                dl_symbols_bp=int(raw["dl_symbols_bp"]),
                prb_alloc_pct=int(raw["prb_alloc_pct"]),
                prb_priority_bp=int(raw["prb_priority_bp"]),
                sensor_delivery_ratio=sens_deliv,
                window_energy_j=float(raw.get("window_energy_j", 0.0)),
            )
            cells[str(cid)] = cell
            actions[str(cid)] = _default_cell_action(cell)

        if self.arm_id == "B0":
            for cid in actions:
                actions[cid] = {
                    "tx_power_pct": 100,
                    "cell_sleep": 0,
                    "prb_alloc_pct": 50,
                    "dl_symbols_bp": 10000,
                    "prb_priority_bp": 5000,
                }
        elif self.arm_id == "B1":
            # Deterministic unmitigated last-writer-wins alternating order across seconds
            guard_msgs = self.sla_guard.step(cells)
            slicer_msgs = self.slicer.step(cells)
            energy_msgs = self.energy_saver.step(cells)
            even_sec = (t_sim_ms // 1000) % 2 == 0
            if even_sec:
                proposals = slicer_msgs + guard_msgs + energy_msgs
            else:
                proposals = slicer_msgs + energy_msgs + guard_msgs
            self._append_jsonl(self.proposed_path, [m.to_dict() for m in proposals])
            applied: List[Dict[str, Any]] = []
            for m in proposals:
                m.status = "applied"
                applied.append(m.to_dict())
                _apply_message_to_action(actions[m.targetCell], m)
            self._append_jsonl(self.ledger_path, applied)
        elif self.arm_id == "B3":
            assert self.cmf is not None
            step_events: List[Dict[str, Any]] = []
            # Observe PMon + ImCD on 1s perfStream BEFORE processing new batch
            # so reactive proposals in this step do not mask prior degradations.
            b0_step = self.b0_baseline_by_t.get(t_sim_ms, {})
            for cid, c in sorted(cells.items()):
                obs = {
                    "CameraThroughput": c.cam_thr_mbps,
                    "CameraP95Latency": c.cam_p95_ms,
                    "SensorDelivery": c.sensor_delivery_ratio,
                }
                imcd_evs = self.cmf.observe_perf_stream(t_sim_ms, cid, obs, b0_step.get(cid))
                step_events.extend(imcd_evs)

            proposals = (
                self.sla_guard.step(cells)
                + self.slicer.step(cells)
                + self.energy_saver.step(cells)
            )
            self._append_jsonl(self.proposed_path, [m.to_dict() for m in proposals])
            resolved, cmf_events = self.cmf.process_message_batch(proposals, t_sim_ms)
            step_events.extend(cmf_events)
            self._append_jsonl(self.ledger_path, [m.to_dict() for m in resolved])
            for m in resolved:
                if m.status in {"applied", "modified"}:
                    _apply_message_to_action(actions[m.targetCell], m)
            self._append_jsonl(self.events_path, step_events)
        elif self.arm_id == "G2_INTERVENTION":
            self._step_g2_intervention(t_sim_ms, cells, actions)
        elif self.arm_id == "A4":
            self._step_a4(t_sim_ms, cells, sens_deliv, actions)
        elif self.arm_id in TASAM_ARMS:
            self._step_tasam(t_sim_ms, cells, sens_deliv, actions)

        for cid, c in cells.items():
            self._prev_telemetry[cid] = {
                "cam_thr_mbps": c.cam_thr_mbps,
                "cam_p95_ms": c.cam_p95_ms,
                "prb_util": c.prb_util,
                "window_energy_j": c.window_energy_j,
                "tx_power_pct": c.tx_power_pct,
                "cell_sleep": c.cell_sleep,
                "dl_symbols_bp": c.dl_symbols_bp,
                "prb_alloc_pct": c.prb_alloc_pct,
                "prb_priority_bp": c.prb_priority_bp,
            }
            self._prev_actions[cid] = dict(actions[cid])

        self._append_jsonl(
            self.applied_path,
            [
                {
                    "t_sim_ms": t_sim_ms,
                    "arm_id": self.arm_id,
                    "sensor_delivery_ratio": sens_deliv,
                    "cells": {
                        cid: {
                            "telemetry": {
                                "cam_thr_mbps": cells[cid].cam_thr_mbps,
                                "cam_p95_ms": cells[cid].cam_p95_ms,
                                "prb_util": cells[cid].prb_util,
                                "tx_power_pct": cells[cid].tx_power_pct,
                                "cell_sleep": cells[cid].cell_sleep,
                                "dl_symbols_bp": cells[cid].dl_symbols_bp,
                                "prb_alloc_pct": cells[cid].prb_alloc_pct,
                                "prb_priority_bp": cells[cid].prb_priority_bp,
                                "window_energy_j": cells[cid].window_energy_j,
                            },
                            "action": dict(actions[cid]),
                        }
                        for cid in sorted(cells)
                    },
                }
            ],
        )

        wall_ms = (time.perf_counter() - wall_start) * 1000.0
        with self.wall_lat_path.open("a", encoding="utf-8") as wf:
            wf.write(f"{t_sim_ms},{self.arm_id},{wall_ms:.4f}\n")

        return {
            "t_sim_ms": t_sim_ms,
            "tx_id": self._next_tx_id(),
            "ttl_ms": self.ttl_ms,
            "actions": actions,
        }

    def _step_g2_intervention(
        self,
        t_sim_ms: int,
        cells: Dict[str, CellTelemetry],
        actions: Dict[str, Dict[str, int]],
    ) -> None:
        """Excitation protocol strictly on t_sim_ms for ARMD + Shadow dataset collection."""
        if t_sim_ms <= 18000:
            for cid in actions:
                actions[cid] = {
                    "tx_power_pct": 100,
                    "cell_sleep": 0,
                    "prb_alloc_pct": 50,
                    "dl_symbols_bp": 10000,
                    "prb_priority_bp": 5000,
                }
            return

        if t_sim_ms <= 78000:
            step_idx = (t_sim_ms - 19000) // 1000  # 0..59
            cell_ids = sorted(cells)
            tx_sweep = [100, 90, 80, 70, 60, 50, 40, 30, 25, 100]
            prb_sweep = [10, 20, 40, 60, 80, 100]
            sym_sweep = [1000, 3000, 5000, 7000, 10000]
            prio_sweep = [1000, 5000, 9000]
            for c_idx, cid in enumerate(cell_ids):
                local = (step_idx + 8 * c_idx + (self.seed % 7)) % 24
                if step_idx >= 48:
                    # Coupled high-load low-power / low-symbol combinations in Phase B
                    combo_pwr = [30, 50, 70, 40, 25, 60, 80, 100, 35, 90, 45, 75]
                    combo_sym = [2000, 4000, 6000, 3000, 5000, 8000, 1000, 10000, 2500, 7000, 3500, 9000]
                    k = (step_idx - 48 + 4 * c_idx + (self.seed % 5)) % len(combo_pwr)
                    actions[cid] = {
                        "tx_power_pct": combo_pwr[k],
                        "cell_sleep": 0,
                        "prb_alloc_pct": prb_sweep[(k + c_idx) % len(prb_sweep)],
                        "dl_symbols_bp": combo_sym[k],
                        "prb_priority_bp": prio_sweep[(k + c_idx) % len(prio_sweep)],
                    }
                elif local < 10:
                    actions[cid] = {
                        "tx_power_pct": tx_sweep[local],
                        "cell_sleep": 0,
                        "prb_alloc_pct": 50,
                        "dl_symbols_bp": 10000,
                        "prb_priority_bp": 5000,
                    }
                elif local < 16:
                    k = local - 10
                    actions[cid] = {
                        "tx_power_pct": 80,
                        "cell_sleep": 0,
                        "prb_alloc_pct": prb_sweep[k],
                        "dl_symbols_bp": 10000,
                        "prb_priority_bp": prio_sweep[k % len(prio_sweep)],
                    }
                elif local < 21:
                    k = local - 16
                    actions[cid] = {
                        "tx_power_pct": 80,
                        "cell_sleep": 0,
                        "prb_alloc_pct": 50,
                        "dl_symbols_bp": sym_sweep[k],
                        "prb_priority_bp": prio_sweep[(k + 1) % len(prio_sweep)],
                    }
                else:
                    # Staggered CellSleep pulses: single-second or two-second sleep then wake at 100%
                    if local == 21 or (local == 22 and step_idx >= 24):
                        actions[cid] = {
                            "tx_power_pct": 0,
                            "cell_sleep": 1,
                            "prb_alloc_pct": 50,
                            "dl_symbols_bp": 10000,
                            "prb_priority_bp": 5000,
                        }
                    else:
                        actions[cid] = {
                            "tx_power_pct": 100,
                            "cell_sleep": 0,
                            "prb_alloc_pct": 50,
                            "dl_symbols_bp": 10000,
                            "prb_priority_bp": 5000,
                        }
            return

        # 78s..120s: coupled multi-xApp phase with deterministic seed-dependent order
        guard_msgs = self.sla_guard.step(cells)
        slicer_msgs = self.slicer.step(cells)
        energy_msgs = self.energy_saver.step(cells)
        mode = (self.seed + (t_sim_ms // 1000)) % 3
        if mode == 0:
            proposals = slicer_msgs + guard_msgs + energy_msgs
        elif mode == 1:
            proposals = slicer_msgs + energy_msgs + guard_msgs
        else:
            proposals = energy_msgs + slicer_msgs + guard_msgs
        self._append_jsonl(self.proposed_path, [m.to_dict() for m in proposals])
        applied: List[Dict[str, Any]] = []
        for m in proposals:
            m.status = "applied"
            applied.append(m.to_dict())
            _apply_message_to_action(actions[m.targetCell], m)
        self._append_jsonl(self.ledger_path, applied)

    def _step_tasam(
        self,
        t_sim_ms: int,
        cells: Dict[str, CellTelemetry],
        sens_deliv: float,
        actions: Dict[str, Dict[str, int]],
    ) -> None:
        """A1/A2/A3: candidates -> (Gate unless A2) -> TA-SAM convex weights + veto -> quantized action."""
        assert (
            self.cmf is not None
            and self.gate is not None
            and self.tasam is not None
            and self.shadow is not None
        )
        from asgard_shadow import TARGET_KEYS

        step_events: List[Dict[str, Any]] = []
        b0_step = self.b0_baseline_by_t.get(t_sim_ms, {})
        tel_by_cell: Dict[str, Dict[str, float]] = {}
        for cid, c in sorted(cells.items()):
            if self.armd is not None:
                prev_act = self._prev_actions.get(cid, _default_cell_action(c))
                vec_9 = np.array(
                    [
                        float(prev_act["tx_power_pct"]),
                        float(prev_act["cell_sleep"]),
                        float(prev_act["prb_alloc_pct"]),
                        float(prev_act["dl_symbols_bp"]),
                        float(prev_act["prb_priority_bp"]),
                        float(c.cam_thr_mbps),
                        float(c.cam_p95_ms),
                        float(c.prb_util),
                        float(c.window_energy_j),
                    ],
                    dtype=np.float32,
                )
                self.armd.push_sample(cid, vec_9)
                step_events.extend(
                    self.armd.step_cell(cell_id=cid, t_sim_ms=t_sim_ms, ledger=self.cmf.ledger)
                )
            obs = {
                "CameraThroughput": c.cam_thr_mbps,
                "CameraP95Latency": c.cam_p95_ms,
                "SensorDelivery": c.sensor_delivery_ratio,
            }
            step_events.extend(self.cmf.observe_perf_stream(t_sim_ms, cid, obs, b0_step.get(cid)))
            tel_cur = {
                "cam_thr_mbps": c.cam_thr_mbps,
                "cam_p95_ms": c.cam_p95_ms,
                "prb_util": c.prb_util,
                "window_energy_j": c.window_energy_j,
                "tx_power_pct": c.tx_power_pct,
                "cell_sleep": c.cell_sleep,
                "dl_symbols_bp": c.dl_symbols_bp,
                "prb_alloc_pct": c.prb_alloc_pct,
                "prb_priority_bp": c.prb_priority_bp,
            }
            tel_by_cell[cid] = tel_cur
            self.gate.observe_outcome(cell_id=cid, tel=tel_cur, sens_deliv=sens_deliv)

        guard_msgs = self.sla_guard.step(cells)
        slicer_msgs = self.slicer.step(cells)
        energy_msgs = self.energy_saver.step(cells)
        proposals = guard_msgs + slicer_msgs + energy_msgs
        self._append_jsonl(self.proposed_path, [m.to_dict() for m in proposals])
        resolved, cmf_events = self.cmf.process_message_batch(proposals, t_sim_ms)
        step_events.extend(cmf_events)
        self._append_jsonl(self.events_path, step_events)
        self._append_jsonl(self.ledger_path, [m.to_dict() for m in resolved])

        explore = self.tasam_explore_sigma is not None
        all_gate: List[Dict[str, Any]] = []
        decisions: List[Dict[str, Any]] = []
        rollouts: List[Dict[str, Any]] = []
        for cid, c in sorted(cells.items()):
            base_act = _default_cell_action(c)
            slots = build_candidate_slots(
                cid=cid,
                base_act=base_act,
                last_safe=self.gate.get_last_safe(cid),
                guard_msgs=guard_msgs,
                slicer_msgs=slicer_msgs,
                energy_msgs=energy_msgs,
                resolved_msgs=resolved,
            )
            gate_res = self.gate.evaluate_candidates(
                t_sim_ms=t_sim_ms,
                cell_id=cid,
                tel=tel_by_cell[cid],
                prev_tel=self._prev_telemetry.get(cid),
                sens_deliv=sens_deliv,
                candidates=[(lbl, act) for lbl, act, valid, _ in slots if valid],
            )
            evaluated = gate_res["evaluated"]
            if self.arm_id == "A2":  # Sem Gate: nothing is blocked
                for ev in evaluated:
                    if ev["pred_mean"]:
                        ev["decision"] = "admitted"
                        ev["reason"] = "gate_disabled"
            ev_by_label = {ev["candidateLabel"]: ev for ev in evaluated}

            mean = np.zeros((N_SLOTS, 4), dtype=np.float32)
            std = np.zeros((N_SLOTS, 4), dtype=np.float32)
            acts = np.zeros((N_SLOTS, 5), dtype=np.float32)
            mask = np.zeros(N_SLOTS, dtype=np.float32)
            is_cmf_arr = np.zeros(N_SLOTS, dtype=np.float32)
            base_vec = [base_act[k] for k in ACTION_KEYS]
            for k, (lbl, act, valid, is_cmf) in enumerate(slots):
                ev = ev_by_label.get(lbl)
                acts[k] = base_vec
                is_cmf_arr[k] = 1.0 if is_cmf else 0.0
                if valid and ev is not None and ev["decision"] == "admitted" and ev["pred_mean"]:
                    mask[k] = 1.0
                    acts[k] = [act[key] for key in ACTION_KEYS]
                    mean[k] = [ev["pred_mean"][key] for key in TARGET_KEYS]
                    std[k] = [ev["pred_std"][key] for key in TARGET_KEYS]
                elif ev is not None and ev["pred_mean"]:
                    mean[k] = [ev["pred_mean"][key] for key in TARGET_KEYS]
                    std[k] = [ev["pred_std"][key] for key in TARGET_KEYS]
            keep_ev = ev_by_label.get("keep_current")
            keep_safe = bool(
                keep_ev is not None
                and keep_ev["pred_mean"]
                and keep_ev["pred_mean"]["cam_thr_mbps"] >= 25.0
                and keep_ev["pred_mean"]["cam_p95_ms"] <= 100.0
                and keep_ev["pred_mean"]["sensor_delivery_ratio"] >= 0.95
            )
            safe_act = dict(gate_res["safe_fallback"])

            icd_count = sum(
                1
                for ev in step_events
                if ev.get("conflictType") == "indirect"
                and (
                    ev.get("targetCell") == cid
                    or any(d.get("targetCell") == cid for d in ev.get("decisions", []))
                )
            )
            ledger_blocked = 1.0 if any(m.targetCell == cid and m.status == "blocked" for m in resolved) else 0.0
            armd_groups = (
                float(sum(1 for g in self.cmf.ledger.parameter_groups if str(g.get("groupName", "")).startswith("ARMD_")))
                if self.armd is not None
                else 0.0
            )

            prev_txd = float(self._prev_tx_delta.get(cid, 0))
            steps_sw = float(self._steps_since_switch.get(cid, 0))

            if mask.sum() < 0.5:
                chosen_act = safe_act
                via = "fail_closed_fallback"
                gate_fallback = True
                chosen_slot = -1
                chosen_label = "fail_closed_fallback"
                rollout_rec: Optional[Dict[str, Any]] = None
            else:
                feat14 = slot_features(mean, std, acts, self.e_ref_j, is_cmf_resolved=is_cmf_arr)
                slot_in = add_slot_onehot(feat14)
                ctx_in = context_features(
                    np.float32(c.cam_thr_mbps),
                    np.float32(c.cam_p95_ms),
                    np.float32(c.prb_util),
                    np.float32(sens_deliv),
                    np.array(base_vec, dtype=np.float32),
                    np.float32(c.window_energy_j),
                    self.e_ref_j,
                    armd_icd_count=float(icd_count),
                    ledger_blocked=ledger_blocked,
                    armd_groups=armd_groups,
                    prev_tx_delta=prev_txd,
                    steps_since_switch=steps_sw,
                )
                ctx_t = torch.from_numpy(ctx_in).unsqueeze(0)
                slot_t = torch.from_numpy(slot_in).unsqueeze(0)
                mask_t = torch.from_numpy(mask).unsqueeze(0)
                with torch.no_grad():
                    if explore:
                        logits, val = self.tasam(ctx_t, slot_t, mask_t)
                        probs = torch.softmax(logits, dim=-1)[0].numpy().astype(np.float64)
                        probs = probs * mask.astype(np.float64)
                        probs = probs / max(1e-12, float(probs.sum()))
                        idx = int(self._tasam_rng.choice(N_SLOTS, p=probs))
                        lp = float(
                            torch.distributions.Categorical(logits=logits)
                            .log_prob(torch.tensor([idx]))[0]
                        )
                        rollout_rec = {
                            "t_sim_ms": t_sim_ms,
                            "cell": cid,
                            "ctx": ctx_in.tolist(),
                            "slot": slot_in.tolist(),
                            "mask": mask.tolist(),
                            "action_idx": idx,
                            "logp_old": lp,
                            "value_old": float(val[0]),
                        }
                    else:
                        idx = int(self.tasam.deterministic(ctx_t, slot_t, mask_t)[0])
                        rollout_rec = None
                chosen_act = dict(slots[idx][1])
                chosen_slot = idx
                chosen_label = slots[idx][0]
                via = "tasam_arbiter"
                gate_fallback = False

            tx_eff_prev = 0 if int(base_act["cell_sleep"]) else int(base_act["tx_power_pct"])
            tx_eff_new = 0 if int(chosen_act["cell_sleep"]) else int(chosen_act["tx_power_pct"])
            tx_delta = tx_eff_new - tx_eff_prev
            tx_sign = 1 if tx_delta > 0 else (-1 if tx_delta < 0 else 0)
            sleep_delta = int(chosen_act["cell_sleep"]) - int(base_act["cell_sleep"])
            sleep_sign = 1 if sleep_delta > 0 else (-1 if sleep_delta < 0 else 0)
            switched = (
                int(chosen_act["cell_sleep"]) != int(base_act["cell_sleep"])
                or tx_eff_new != tx_eff_prev
                or int(chosen_act["prb_alloc_pct"]) != int(base_act["prb_alloc_pct"])
                or int(chosen_act["dl_symbols_bp"]) != int(base_act["dl_symbols_bp"])
            )
            prev_tx_sign = self._prev_tx_sign.get(cid, 0)
            prev_slp_sign = self._prev_sleep_sign.get(cid, 0)
            ping_pong = bool(
                (tx_sign != 0 and prev_tx_sign != 0 and tx_sign == -prev_tx_sign)
                or (sleep_sign != 0 and prev_slp_sign != 0 and sleep_sign == -prev_slp_sign)
            )
            self._prev_tx_delta[cid] = tx_delta
            self._steps_since_switch[cid] = 0 if switched else (self._steps_since_switch.get(cid, 0) + 1)
            if tx_sign != 0:
                self._prev_tx_sign[cid] = tx_sign
            if sleep_sign != 0:
                self._prev_sleep_sign[cid] = sleep_sign

            if rollout_rec is not None:
                rollout_rec["switched"] = float(switched)
                rollout_rec["ping_pong"] = float(ping_pong)
                rollouts.append(rollout_rec)

            actions[cid] = chosen_act
            for ev in evaluated:
                ev["selected_via"] = via
                ev["applied_action"] = chosen_act
            all_gate.extend(evaluated)
            decisions.append(
                {
                    "t_sim_ms": t_sim_ms,
                    "targetCell": cid,
                    "chosen_slot": chosen_slot,
                    "chosen_label": chosen_label,
                    "gate_fallback": gate_fallback,
                    "switched": switched,
                    "ping_pong": ping_pong,
                    "mask": [int(x) for x in mask.tolist()],
                    "final_action": chosen_act,
                }
            )

        self._append_jsonl(self.gate_events_path, all_gate)
        self._append_jsonl(self.tasam_path, decisions)
        if rollouts:
            self._append_jsonl(self.rollout_path, rollouts)

    def _step_a4(
        self,
        t_sim_ms: int,
        cells: Dict[str, CellTelemetry],
        sens_deliv: float,
        actions: Dict[str, Dict[str, int]],
    ) -> None:
        """Arm A4: ARMD (60s/10s) + Shadow Predictor + Fail-Closed Gate + argmin scorer."""
        assert self.cmf is not None and self.armd is not None and self.gate is not None
        step_events: List[Dict[str, Any]] = []
        b0_step = self.b0_baseline_by_t.get(t_sim_ms, {})

        tel_by_cell: Dict[str, Dict[str, float]] = {}
        for cid, c in sorted(cells.items()):
            prev_act = self._prev_actions.get(cid, _default_cell_action(c))
            vec_9 = np.array(
                [
                    float(prev_act["tx_power_pct"]),
                    float(prev_act["cell_sleep"]),
                    float(prev_act["prb_alloc_pct"]),
                    float(prev_act["dl_symbols_bp"]),
                    float(prev_act["prb_priority_bp"]),
                    float(c.cam_thr_mbps),
                    float(c.cam_p95_ms),
                    float(c.prb_util),
                    float(c.window_energy_j),
                ],
                dtype=np.float32,
            )
            self.armd.push_sample(cid, vec_9)
            step_events.extend(self.armd.step_cell(cell_id=cid, t_sim_ms=t_sim_ms, ledger=self.cmf.ledger))

            obs = {
                "CameraThroughput": c.cam_thr_mbps,
                "CameraP95Latency": c.cam_p95_ms,
                "SensorDelivery": c.sensor_delivery_ratio,
            }
            step_events.extend(self.cmf.observe_perf_stream(t_sim_ms, cid, obs, b0_step.get(cid)))

            tel_cur = {
                "cam_thr_mbps": c.cam_thr_mbps,
                "cam_p95_ms": c.cam_p95_ms,
                "prb_util": c.prb_util,
                "window_energy_j": c.window_energy_j,
                "tx_power_pct": c.tx_power_pct,
                "cell_sleep": c.cell_sleep,
                "dl_symbols_bp": c.dl_symbols_bp,
                "prb_alloc_pct": c.prb_alloc_pct,
                "prb_priority_bp": c.prb_priority_bp,
            }
            tel_by_cell[cid] = tel_cur
            self.gate.observe_outcome(cell_id=cid, tel=tel_cur, sens_deliv=sens_deliv)

        guard_msgs = self.sla_guard.step(cells)
        slicer_msgs = self.slicer.step(cells)
        energy_msgs = self.energy_saver.step(cells)
        proposals = guard_msgs + slicer_msgs + energy_msgs
        self._append_jsonl(self.proposed_path, [m.to_dict() for m in proposals])

        resolved, cmf_events = self.cmf.process_message_batch(proposals, t_sim_ms)
        step_events.extend(cmf_events)
        self._append_jsonl(self.events_path, step_events)
        self._append_jsonl(self.ledger_path, [m.to_dict() for m in resolved])

        all_gate_events: List[Dict[str, Any]] = []
        for cid, c in sorted(cells.items()):
            base_act = _default_cell_action(c)
            raw_cands: List[Tuple[str, Dict[str, int]]] = [
                ("keep_current", dict(base_act)),
                ("last_safe", self.gate.get_last_safe(cid)),
            ]
            for lbl, grp in (
                ("only_sla_guard", guard_msgs),
                ("only_slicer", slicer_msgs),
                ("only_energy_saver", energy_msgs),
            ):
                cand_act = dict(base_act)
                touched = False
                for m in grp:
                    if m.targetCell == cid:
                        _apply_message_to_action(cand_act, m)
                        touched = True
                if touched:
                    raw_cands.append((lbl, cand_act))

            merged_act = dict(base_act)
            for m in slicer_msgs + energy_msgs + guard_msgs:
                if m.targetCell == cid:
                    _apply_message_to_action(merged_act, m)
            raw_cands.append(("merged_all_proposals", merged_act))

            cmf_act = dict(base_act)
            for m in resolved:
                if m.targetCell == cid and m.status in {"applied", "modified"}:
                    _apply_message_to_action(cmf_act, m)
            raw_cands.append(("cmf_resolved", cmf_act))

            seen_tuples: set[Tuple[int, int, int, int, int]] = set()
            unique_cands: List[Tuple[str, Dict[str, int]]] = []
            for lbl, act in raw_cands:
                key = (
                    int(act["tx_power_pct"]),
                    int(act["cell_sleep"]),
                    int(act["prb_alloc_pct"]),
                    int(act["dl_symbols_bp"]),
                    int(act["prb_priority_bp"]),
                )
                if key not in seen_tuples:
                    seen_tuples.add(key)
                    unique_cands.append((lbl, act))

            gate_res = self.gate.evaluate_candidates(
                t_sim_ms=t_sim_ms,
                cell_id=cid,
                tel=tel_by_cell[cid],
                prev_tel=self._prev_telemetry.get(cid),
                sens_deliv=sens_deliv,
                candidates=unique_cands,
            )

            best_idx: Optional[int] = None
            best_key: Optional[Tuple[float, int]] = None
            for idx, ev in enumerate(gate_res["evaluated"]):
                if ev["decision"] != "admitted":
                    continue
                pm = ev["pred_mean"]
                e_norm = float(pm["window_energy_j"]) / max(1.0, self.e_ref_j)
                thr_head = max(0.0, (float(pm["cam_thr_mbps"]) - 25.0) / 25.0)
                p95_head = max(0.0, (100.0 - float(pm["cam_p95_ms"])) / 100.0)
                sens_head = max(0.0, (float(pm["sensor_delivery_ratio"]) - 0.95) / 0.05)
                sla_headroom = min(thr_head, p95_head, sens_head)
                score = e_norm - 0.05 * sla_headroom
                cand_key = (score, idx)
                if best_key is None or cand_key < best_key:
                    best_key = cand_key
                    best_idx = idx

            if best_idx is None:
                chosen_act = dict(gate_res["safe_fallback"])
                for ev in gate_res["evaluated"]:
                    ev["selected_via"] = "fail_closed_fallback"
                    ev["applied_action"] = chosen_act
            else:
                chosen_act = dict(gate_res["evaluated"][best_idx]["candidate_action"])
                for idx, ev in enumerate(gate_res["evaluated"]):
                    ev["selected_via"] = "a4_shadow_argmin" if idx == best_idx else "evaluated_only"
                    ev["applied_action"] = chosen_act

            actions[cid] = chosen_act
            all_gate_events.extend(gate_res["evaluated"])

        self._append_jsonl(self.gate_events_path, all_gate_events)

    @staticmethod
    def _append_jsonl(path: Path, records: List[Dict[str, Any]]) -> None:
        if not records:
            return
        with path.open("a", encoding="utf-8") as handle:
            for rec in records:
                handle.write(json.dumps(rec, sort_keys=True) + "\n")

    def start(self) -> None:
        if self.socket_path.exists():
            self.socket_path.unlink()
        self.socket_path.parent.mkdir(parents=True, exist_ok=True)
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(str(self.socket_path))
        srv.listen(1)
        srv.settimeout(0.5)
        self._server_sock = srv
        self._thread = threading.Thread(target=self._serve_loop, daemon=True)
        self._thread.start()

    def _serve_loop(self) -> None:
        assert self._server_sock is not None
        try:
            while not self._stop_event.is_set():
                try:
                    conn, _ = self._server_sock.accept()
                except socket.timeout:
                    continue
                with conn:
                    buf = b""
                    while not self._stop_event.is_set():
                        chunk = conn.recv(8192)
                        if not chunk:
                            break
                        buf += chunk
                        while b"\n" in buf:
                            line, buf = buf.split(b"\n", 1)
                            text = line.decode("utf-8").strip()
                            if not text:
                                continue
                            req = json.loads(text)
                            resp = self.handle_step(req)
                            conn.sendall((json.dumps(resp, separators=(",", ":")) + "\n").encode("utf-8"))
        except BaseException as exc:  # pragma: no cover
            if not self._stop_event.is_set():
                self.error = exc

    def stop(self) -> None:
        self._stop_event.set()
        if self._server_sock is not None:
            try:
                self._server_sock.close()
            except OSError:
                pass
        if self._thread is not None:
            self._thread.join(timeout=3.0)
        if self.socket_path.exists():
            try:
                self.socket_path.unlink()
            except OSError:
                pass
