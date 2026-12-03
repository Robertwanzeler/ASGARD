"""Gate G2 Unit Tests: ARMD, Baselines, Shadow Ensemble, Fail-Closed Gate, Seed Isolation."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Dict, List

import numpy as np
import torch

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
SCRIPTS = ROOT / "scripts"
for p in (SRC, SCRIPTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from asgard_armd import (
    NODE_NAMES,
    ARMDDetector,
    ARMDGraphSAGE,
    granger_edge_scores,
    manual_parameter_pairs,
    pearson_edge_scores,
    random_edge_scores,
)
from asgard_cmf import ControlLedger
from asgard_gate import FailClosedGate, summarize_gate_events
from asgard_gateway import AsgardControlGateway
from asgard_manifest import sha256_file
from asgard_shadow import (
    ShadowEnsemble,
    ShadowMLP,
    save_shadow_checkpoint,
)
from collect_asgard_g2_train import load_disjoint_partition


def test_armd_windowing_60s_10s_and_baselines(tmp_path: Path) -> None:
    rng = np.random.default_rng(7)
    t_steps = 80
    # Synthetic series: TxPower negatively correlated with Energy & positively with CameraThroughput;
    # PRBAllocation positively correlated with PRBUtilization & EnergySaver coupling.
    tx = 50.0 + 30.0 * np.sin(np.linspace(0, 6 * np.pi, t_steps))
    slp = np.zeros(t_steps)
    prb = 40.0 + 25.0 * np.cos(np.linspace(0, 5 * np.pi, t_steps))
    sym = np.full(t_steps, 10000.0)
    prio = np.full(t_steps, 5000.0)
    thr = 15.0 + 0.35 * tx + 0.25 * prb + rng.normal(0, 0.2, t_steps)
    p95 = 40.0 - 0.20 * tx + rng.normal(0, 0.2, t_steps)
    util = 0.05 + 0.004 * prb - 0.001 * tx + rng.normal(0, 0.002, t_steps)
    energy = 400.0 + 8.0 * tx + 1.5 * prb + rng.normal(0, 1.0, t_steps)

    w = np.stack([tx, slp, prb, sym, prio, thr, p95, util, energy], axis=1).astype(np.float32)
    p_scores, _ = pearson_edge_scores(w[:60])
    g_scores, _ = granger_edge_scores(w[:60])
    r_scores, _ = random_edge_scores(seed=42)
    assert p_scores.shape == (20,) and g_scores.shape == (20,) and r_scores.shape == (20,)
    # Check manual incomplete deliberately omits TxPower <-> PRBAllocation
    inc_pairs = manual_parameter_pairs("incomplete")
    cmp_pairs = manual_parameter_pairs("complete")
    assert inc_pairs[("TxPower", "PRBAllocation")] == 0.0
    assert cmp_pairs[("TxPower", "PRBAllocation")] == 1.0

    # Test ARMDDetector 60s warmup + 10s update cadence on t_sim_ms + ControlLedger update
    model = ARMDGraphSAGE()
    # Bias final layer high so untrained test verifies thresholded ledger update cleanly
    with torch.no_grad():
        model.edge_mlp[-1].bias.fill_(3.0)
    det = ARMDDetector(
        model=model,
        node_mean=np.mean(w, axis=0),
        node_std=np.maximum(np.std(w, axis=0), 1e-4),
        tau=0.5,
    )
    ledger = ControlLedger(ROOT / "config" / "cmf_parameter_groups_incomplete.json")
    assert ledger.groups_for_parameter("TxPower") == ["EnergyControl"]

    events_at: List[int] = []
    for idx in range(t_steps):
        t_ms = (idx + 1) * 1000
        det.push_sample("2", w[idx])
        evs = det.step_cell(cell_id="2", t_sim_ms=t_ms, ledger=ledger)
        if evs:
            events_at.append(t_ms)

    assert events_at == [60000, 70000, 80000]
    assert "ARMD_CameraThroughput" in ledger.groups_for_parameter("TxPower")
    assert "ARMD_CameraThroughput" in ledger.groups_for_parameter("PRBAllocation")


def test_shadow_ensemble_cpu_determinism_and_checkpoint(tmp_path: Path) -> None:
    torch.manual_seed(11)
    models = [ShadowMLP(in_dim=23, hidden_dim=32, out_dim=4) for _ in range(5)]
    ckpt_path = tmp_path / "shadow.pt"
    save_shadow_checkpoint(
        ckpt_path,
        models=models,
        x_mean=np.zeros(23, dtype=np.float32),
        x_std=np.ones(23, dtype=np.float32),
        y_mean=np.array([30.0, 3.0, 0.99, 1000.0], dtype=np.float32),
        y_std=np.array([5.0, 0.5, 0.05, 200.0], dtype=np.float32),
        e_ref_j=1000.0,
        train_seeds=[721269],
    )
    ens = ShadowEnsemble.from_checkpoint(ckpt_path)
    tel = {
        "cam_thr_mbps": 30.0,
        "cam_p95_ms": 14.0,
        "prb_util": 0.14,
        "window_energy_j": 1050.0,
        "tx_power_pct": 80,
        "cell_sleep": 0,
        "prb_alloc_pct": 50,
        "dl_symbols_bp": 10000,
        "prb_priority_bp": 5000,
    }
    act = {
        "tx_power_pct": 60,
        "cell_sleep": 0,
        "prb_alloc_pct": 40,
        "dl_symbols_bp": 8000,
        "prb_priority_bp": 5000,
    }
    m1, s1, _ = ens.predict_candidates(tel=tel, prev_tel=None, sens_deliv=1.0, actions=[act])
    m2, s2, _ = ens.predict_candidates(tel=tel, prev_tel=None, sens_deliv=1.0, actions=[act])
    assert m1 == m2 and s1 == s2


class _MockPredictor:
    def __init__(self, mode: str) -> None:
        self.mode = mode

    def predict_candidates(self, *, tel, prev_tel, sens_deliv, actions):
        if self.mode == "raise":
            raise RuntimeError("boom")
        if self.mode == "nan":
            return (
                [{"cam_thr_mbps": float("nan"), "cam_p95_ms": 15.0, "sensor_delivery_ratio": 1.0, "window_energy_j": 900.0}],
                [{"cam_thr_mbps": 0.1, "cam_p95_ms": 0.1, "sensor_delivery_ratio": 0.01, "window_energy_j": 5.0}],
                0.2,
            )
        if self.mode == "slow":
            time.sleep(0.015)
            return (
                [{"cam_thr_mbps": 30.0, "cam_p95_ms": 15.0, "sensor_delivery_ratio": 1.0, "window_energy_j": 900.0}],
                [{"cam_thr_mbps": 0.5, "cam_p95_ms": 1.0, "sensor_delivery_ratio": 0.01, "window_energy_j": 5.0}],
                15.0,
            )
        if self.mode == "risk":
            # Raw mean is 26.0 >= 25.0, but std=2.0 with z_margin=1.5 gives LCB = 23.0 < 25.0
            return (
                [{"cam_thr_mbps": 26.0, "cam_p95_ms": 20.0, "sensor_delivery_ratio": 0.99, "window_energy_j": 800.0}],
                [{"cam_thr_mbps": 2.0, "cam_p95_ms": 1.0, "sensor_delivery_ratio": 0.005, "window_energy_j": 10.0}],
                0.2,
            )
        return (
            [{"cam_thr_mbps": 32.0, "cam_p95_ms": 14.0, "sensor_delivery_ratio": 1.0, "window_energy_j": 850.0}],
            [{"cam_thr_mbps": 0.5, "cam_p95_ms": 1.0, "sensor_delivery_ratio": 0.005, "window_energy_j": 10.0}],
            0.2,
        )


def test_fail_closed_gate_blocks_risk_nan_exception_and_timeout() -> None:
    safe_tel = {
        "cam_thr_mbps": 31.0,
        "cam_p95_ms": 14.0,
        "prb_util": 0.15,
        "window_energy_j": 1000.0,
        "tx_power_pct": 90,
        "cell_sleep": 0,
        "prb_alloc_pct": 50,
        "dl_symbols_bp": 9000,
        "prb_priority_bp": 5000,
    }
    risky_cand = {
        "tx_power_pct": 0,
        "cell_sleep": 1,
        "prb_alloc_pct": 10,
        "dl_symbols_bp": 1000,
        "prb_priority_bp": 5000,
    }

    for mode, expected_prefix in [
        ("risk", "sla_risk_thr"),
        ("nan", "fault_non_finite_prediction"),
        ("raise", "fault_exception"),
        ("slow", "timeout_near_rt_budget"),
    ]:
        gate = FailClosedGate(
            predictor=_MockPredictor(mode),
            z_margin=1.5,
            near_rt_budget_ms=5.0,
            enforce_wall_timeout=(mode == "slow"),
        )
        gate.observe_outcome(cell_id="2", tel=safe_tel, sens_deliv=1.0)
        applied, allowed, reason, _ = gate.gate_action(
            t_sim_ms=20000,
            cell_id="2",
            tel=safe_tel,
            prev_tel=None,
            sens_deliv=1.0,
            candidate_action=risky_cand,
        )
        assert not allowed
        assert reason.startswith(expected_prefix)
        assert applied["tx_power_pct"] == 90 and applied["cell_sleep"] == 0

    # Deterministic modeled latency budget violation (no host wall-clock jitter)
    gate_modeled = FailClosedGate(
        predictor=_MockPredictor("ok"),
        z_margin=1.5,
        near_rt_budget_ms=5.0,
        modeled_latency_ms=15.0,
        enforce_wall_timeout=False,
    )
    gate_modeled.observe_outcome(cell_id="2", tel=safe_tel, sens_deliv=1.0)
    applied_m, allowed_m, reason_m, _ = gate_modeled.gate_action(
        t_sim_ms=20000,
        cell_id="2",
        tel=safe_tel,
        prev_tel=None,
        sens_deliv=1.0,
        candidate_action=risky_cand,
    )
    assert not allowed_m and reason_m == "timeout_near_rt_budget" and applied_m["tx_power_pct"] == 90

    # Clean admission case
    gate_ok = FailClosedGate(predictor=_MockPredictor("ok"), z_margin=1.5, near_rt_budget_ms=5.0)
    applied, allowed, reason, _ = gate_ok.gate_action(
        t_sim_ms=20000,
        cell_id="2",
        tel=safe_tel,
        prev_tel=None,
        sens_deliv=1.0,
        candidate_action=risky_cand,
    )
    assert allowed and reason == "ok" and applied == risky_cand


def test_g2_collector_forbids_test_and_reserve_partitions() -> None:
    tr = load_disjoint_partition("train")
    va = load_disjoint_partition("val")
    assert len(tr) == 20 and len(va) == 10
    assert set(tr).isdisjoint(set(va))
    for bad in ("test", "reserve"):
        try:
            load_disjoint_partition(bad)
            raise AssertionError(f"Expected ValueError for partition {bad}")
        except ValueError:
            pass


def test_a4_gateway_step_deterministic_scoring_and_fail_closed(tmp_path: Path) -> None:
    models_dir = ROOT / "models"
    assert (models_dir / "armd_graphsage.pt").is_file()
    assert (models_dir / "shadow_predictor.pt").is_file()

    def _run_two_steps(out_sub: Path, *, force_timeout: bool = False) -> dict:
        gw = AsgardControlGateway(
            arm_id="A4",
            socket_path=tmp_path / f"{out_sub.name}.sock",
            output_dir=out_sub,
            models_dir=models_dir,
        )
        if force_timeout:
            assert gw.gate is not None
            gw.gate.modeled_latency_ms = 15.0
            gw.gate.near_rt_budget_ms = 10.0
        payload = {
            "t_sim_ms": 1000,
            "sensor_delivery_ratio": 1.0,
            "cells": {
                "2": {
                    "cam_thr_mbps": 31.0,
                    "cam_p95_ms": 14.0,
                    "prb_util": 0.14,
                    "tx_power_pct": 100,
                    "cell_sleep": 0,
                    "dl_symbols_bp": 10000,
                    "prb_alloc_pct": 50,
                    "prb_priority_bp": 5000,
                    "window_energy_j": 1100.0,
                },
                "3": {
                    "cam_thr_mbps": 31.0,
                    "cam_p95_ms": 14.0,
                    "prb_util": 0.14,
                    "tx_power_pct": 100,
                    "cell_sleep": 0,
                    "dl_symbols_bp": 10000,
                    "prb_alloc_pct": 50,
                    "prb_priority_bp": 5000,
                    "window_energy_j": 1100.0,
                },
                "4": {
                    "cam_thr_mbps": 31.0,
                    "cam_p95_ms": 14.0,
                    "prb_util": 0.14,
                    "tx_power_pct": 100,
                    "cell_sleep": 0,
                    "dl_symbols_bp": 10000,
                    "prb_alloc_pct": 50,
                    "prb_priority_bp": 5000,
                    "window_energy_j": 1100.0,
                },
            },
        }
        r1 = gw.handle_step(payload)
        payload["t_sim_ms"] = 2000
        r2 = gw.handle_step(payload)
        return {
            "r1": r1,
            "r2": r2,
            "gate_events": gw.gate_events_path,
            "applied": gw.applied_path,
        }

    run_a = _run_two_steps(tmp_path / "run_a")
    run_b = _run_two_steps(tmp_path / "run_b")
    assert run_a["r1"]["actions"] == run_b["r1"]["actions"]
    assert run_a["r2"]["actions"] == run_b["r2"]["actions"]
    assert sha256_file(run_a["gate_events"]) == sha256_file(run_b["gate_events"])
    summary_ok = summarize_gate_events(run_a["gate_events"])
    assert summary_ok["total_candidate_evals"] > 0
    assert summary_ok["admitted_candidates"] > 0

    run_fb = _run_two_steps(tmp_path / "run_fb", force_timeout=True)
    summary_fb = summarize_gate_events(run_fb["gate_events"])
    assert summary_fb["blocked_timeout"] == summary_fb["total_candidate_evals"]
    assert summary_fb["steps_with_fail_closed_fallback"] == 6
    for cid in ("2", "3", "4"):
        assert run_fb["r2"]["actions"][cid]["cell_sleep"] == 0
        assert run_fb["r2"]["actions"][cid]["tx_power_pct"] == 100
