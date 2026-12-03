"""Gate G3 tests: Categorical sequential TA-SAM (gamma=0.95, GAE), A1/A2/A3 wiring, seed isolation."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import torch

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT / "src", ROOT / "scripts"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from asgard_candidates import CAND_LABELS, N_SLOTS, build_candidate_slots
from asgard_cmf import E2ControlMessage
from asgard_gateway import AsgardControlGateway
from asgard_manifest import sha256_file
from asgard_tasam import (
    CTX_DIM,
    SLOT_DIM,
    TASAMPolicy,
    compute_gae,
    load_tasam_checkpoint,
    save_tasam_checkpoint,
)
from asgard_xapps import CellTelemetry, XAppSLAGuard


def _ckpt(tmp: Path, seed: int = 3) -> Path:
    torch.manual_seed(seed)
    pol = TASAMPolicy()
    return save_tasam_checkpoint(
        tmp / "tasam.pt",
        pol,
        {"lam_e": 1.0, "lam_s": 5.0, "lam_sw": 0.02, "lam_pp": 0.08, "gamma": 0.95, "e_ref": 952.125},
    )


def test_categorical_policy_masking_and_schema(tmp_path: Path) -> None:
    torch.manual_seed(0)
    assert SLOT_DIM == 21 and CTX_DIM == 15
    ck = _ckpt(tmp_path)
    pol, _ = load_tasam_checkpoint(ck)
    raw = torch.load(ck, map_location="cpu", weights_only=False)
    assert raw["schema"] == "asgard.tasam.v3"

    ctx = torch.randn(8, CTX_DIM)
    slot = torch.randn(8, N_SLOTS, SLOT_DIM)
    mask = torch.zeros(8, N_SLOTS)
    mask[:, 2] = 1.0
    mask[:, 5] = 1.0
    idx = pol.deterministic(ctx, slot, mask)
    assert idx.dtype == torch.int64 and torch.all((idx == 2) | (idx == 5))

    s_idx, lp, val = pol.sample_action(ctx, slot, mask)
    assert torch.all((s_idx == 2) | (s_idx == 5))
    assert lp.shape == (8,) and val.shape == (8,) and torch.all(torch.isfinite(lp))


def test_compute_gae_temporal_horizon_and_reset() -> None:
    # Single step reward at t=2 should propagate backwards to t=0 when gamma=0.95 and done=0
    rew = torch.tensor([[0.0, 0.0, 1.0], [0.0, 0.0, 1.0]])
    val = torch.zeros_like(rew)
    done = torch.tensor([[0.0, 0.0, 1.0], [1.0, 0.0, 1.0]])  # row 1 resets at t=0
    adv, ret = compute_gae(rew, val, done, gamma=0.95, gae_lambda=0.95)
    assert adv[0, 0].item() > 0.7  # propagated from t=2 across 2 steps
    assert abs(adv[1, 0].item()) < 1e-6  # reset at done=1
    assert torch.allclose(ret, adv + val)


def test_candidate_slots_dedupe_and_presence() -> None:
    cell = CellTelemetry(
        cell_id="2", t_sim_ms=0, cam_thr_mbps=10.0, cam_p95_ms=500.0, prb_util=0.3, tx_power_pct=50,
        cell_sleep=0, dl_symbols_bp=5000, prb_alloc_pct=40, prb_priority_bp=5000, sensor_delivery_ratio=0.9,
    )
    base = {"tx_power_pct": 50, "cell_sleep": 0, "prb_alloc_pct": 40, "dl_symbols_bp": 5000, "prb_priority_bp": 5000}
    guard = XAppSLAGuard().step({"2": cell})
    assert CAND_LABELS[2] == "cmf_resolved"
    slots = build_candidate_slots(
        cid="2", base_act=base, last_safe=dict(base), guard_msgs=guard, slicer_msgs=[], energy_msgs=[], resolved_msgs=[]
    )
    assert len(slots) == N_SLOTS
    labels = {l: v for l, _, v, _ in slots}
    cmf_flags = {l: f for l, _, _, f in slots}
    assert labels["keep_current"] and not labels["last_safe"]
    assert cmf_flags["keep_current"]
    assert labels["only_sla_guard"] and not labels["only_slicer"] and not labels["only_energy_saver"]

    res_msg = [
        E2ControlMessage(
            source="xApp-Slicer", command="Modify", targetParameter="PRBAllocation",
            targetValue=60, targetCell="2", t_sim_ms=0, controlTimespan=5000, status="applied",
        )
    ]
    slots2 = build_candidate_slots(
        cid="2", base_act=base, last_safe=dict(base), guard_msgs=guard, slicer_msgs=[], energy_msgs=[], resolved_msgs=res_msg
    )
    labels2 = {l: v for l, _, v, _ in slots2}
    cmf2 = {l: f for l, _, _, f in slots2}
    assert labels2["cmf_resolved"] and cmf2["cmf_resolved"] and not cmf2["keep_current"]


def _payload(t: int) -> dict:
    cell = {
        "cam_thr_mbps": 31.0, "cam_p95_ms": 14.0, "prb_util": 0.14, "tx_power_pct": 100, "cell_sleep": 0,
        "dl_symbols_bp": 10000, "prb_alloc_pct": 50, "prb_priority_bp": 5000, "window_energy_j": 1100.0,
    }
    return {"t_sim_ms": t, "sensor_delivery_ratio": 1.0, "cells": {"2": dict(cell), "3": dict(cell), "4": dict(cell)}}


def _run(arm: str, out: Path, ckpt: Path, tmp: Path, explore: bool = False):
    gw = AsgardControlGateway(
        arm_id=arm, socket_path=tmp / f"{out.name}.sock", output_dir=out,
        models_dir=ROOT / "models", tasam_ckpt=ckpt,
        tasam_explore_sigma=(1.0 if explore else None), tasam_round_seed=1, seed=7,
    )
    r1 = gw.handle_step(_payload(1000))
    r2 = gw.handle_step(_payload(2000))
    return gw, r1, r2


def test_a3_deterministic_and_a1_has_no_armd_a2_has_no_gate_block(tmp_path: Path) -> None:
    ck = _ckpt(tmp_path)
    gw_a, a1, a2 = _run("A3", tmp_path / "a", ck, tmp_path)
    gw_b, b1, b2 = _run("A3", tmp_path / "b", ck, tmp_path)
    assert a1["actions"] == b1["actions"] and a2["actions"] == b2["actions"]
    assert sha256_file(gw_a.tasam_path) == sha256_file(gw_b.tasam_path)
    assert sha256_file(gw_a.gate_events_path) == sha256_file(gw_b.gate_events_path)
    assert gw_a.armd is not None

    gw1, _, _ = _run("A1", tmp_path / "c", ck, tmp_path)
    assert gw1.armd is None and gw1.gate is not None

    gw2, _, _ = _run("A2", tmp_path / "d", ck, tmp_path)
    evs = [json.loads(l) for l in gw2.gate_events_path.read_text().splitlines() if l.strip()]
    assert evs and all(e["decision"] == "admitted" for e in evs if e["pred_mean"])


def test_explore_logs_rollouts_with_action_idx(tmp_path: Path) -> None:
    ck = _ckpt(tmp_path)
    gw, _, _ = _run("A3", tmp_path / "e", ck, tmp_path, explore=True)
    rolls = [json.loads(l) for l in gw.rollout_path.read_text().splitlines() if l.strip()]
    assert len(rolls) >= 3
    r = rolls[0]
    assert len(r["slot"]) == N_SLOTS and len(r["slot"][0]) == SLOT_DIM and len(r["ctx"]) == CTX_DIM
    assert np.isfinite(r["logp_old"]) and 0 <= int(r["action_idx"]) < N_SLOTS


def test_surrogate_episodes_and_baselines() -> None:
    from asgard_shadow import ShadowEnsemble
    from asgard_tasam_env import TorchShadow, build_episode_batches, evaluate_baselines

    ds = dict(np.load(ROOT / "runs/g2_val_calibration/g2_val_dataset.npz", allow_pickle=False))
    ens = ShadowEnsemble.from_checkpoint(ROOT / "models" / "shadow_predictor.pt")
    sh = TorchShadow(ens, torch.device("cpu"))
    ep = build_episode_batches({k: ds[k][:306] for k in ("X", "trans_seed", "trans_arm", "trans_cell", "trans_t_ms")}, sh, 952.125)
    assert ep["slot"].shape[-2:] == (N_SLOTS, SLOT_DIM)
    assert torch.all(ep["mask"] <= ep["valid_mask"])
    assert ep["ctx"][..., 10:13].abs().sum().item() > 0.0
    base = evaluate_baselines(ep, sh, 952.125)
    assert set(base) == {"keep_current", "a4_rule"}


def test_g3_training_data_partition_isolation() -> None:
    parts = json.loads((ROOT / "config" / "asgard_seeds.json").read_text())["partitions"]
    tr = np.load(ROOT / "runs/g2_train_interventions/g2_train_dataset.npz")["series_seeds"]
    va = np.load(ROOT / "runs/g2_val_calibration/g2_val_dataset.npz")["series_seeds"]
    forbidden = set(parts["test"]) | set(parts["reserve"])
    assert set(map(int, tr)) <= set(parts["train"]) and set(map(int, va)) <= set(parts["val"])
    assert not (set(map(int, tr)) | set(map(int, va))) & forbidden
