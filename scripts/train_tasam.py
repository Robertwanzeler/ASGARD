#!/usr/bin/env python3
"""TA-SAM training: sequential Categorical PPO (gamma=0.95, GAE) on Shadow surrogate
and real-rollout PPO rounds (`train` seeds only).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

import numpy as np
import torch

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from asgard_manifest import sha256_file
from asgard_shadow import ShadowEnsemble
from asgard_tasam import (
    TASAMPolicy,
    compute_gae,
    load_tasam_checkpoint,
    ppo_update,
    reward_fn,
    save_tasam_checkpoint,
    violation_hinge,
)
from asgard_tasam_env import (
    TorchShadow,
    build_episode_batches,
    evaluate_baselines,
    evaluate_policy,
    rollout_episodes,
)

SEEDS_FILE = ROOT / "config" / "asgard_seeds.json"
MODELS = ROOT / "models"


def _check_seed_partitions(train_npz: Dict[str, Any], val_npz: Dict[str, Any]) -> None:
    parts = json.loads(SEEDS_FILE.read_text())["partitions"]
    tr = {int(s) for s in train_npz["series_seeds"]}
    va = {int(s) for s in val_npz["series_seeds"]}
    assert tr <= {int(s) for s in parts["train"]}, "non-train seed in train data"
    assert va <= {int(s) for s in parts["val"]}, "non-val seed in val data"
    forbidden = {int(s) for s in parts["test"]} | {int(s) for s in parts["reserve"]}
    assert not ((tr | va) & forbidden), "test/reserve leakage"


def _load_episodes(device: torch.device, e_ref: float):
    ens = ShadowEnsemble.from_checkpoint(MODELS / "shadow_predictor.pt")
    shadow = TorchShadow(ens, device)
    tr = dict(np.load(ROOT / "runs/g2_train_interventions/g2_train_dataset.npz", allow_pickle=False))
    va = dict(np.load(ROOT / "runs/g2_val_calibration/g2_val_dataset.npz", allow_pickle=False))
    _check_seed_partitions(tr, va)
    ep_tr = build_episode_batches(tr, shadow, e_ref, use_gate_mask=True)
    ep_va = build_episode_batches(va, shadow, e_ref, use_gate_mask=True)
    return shadow, ep_tr, ep_va


def train_offline_config(
    ep_tr, ep_va, shadow, e_ref, device, *, lam_s, lam_sw, lam_pp, iters, seed
) -> Dict[str, Any]:
    torch.manual_seed(seed)
    policy = TASAMPolicy().to(device)
    opt = torch.optim.Adam(policy.parameters(), lr=1e-3)
    best = {"J": -1e9, "state": None, "iter": -1, "val": None}
    for it in range(1, iters + 1):
        policy.eval()
        data, _ = rollout_episodes(
            policy, ep_tr, shadow, e_ref,
            explore=True, gamma=0.95, gae_lambda=0.95,
            lam_s=lam_s, lam_sw=lam_sw, lam_pp=lam_pp,
        )
        policy.train()
        ppo_update(policy, opt, data, epochs=4, minibatch=512, ent_coef=0.01)
        if it % 20 == 0 or it == iters:
            m = evaluate_policy(policy, ep_va, shadow, e_ref)
            if m["J_ref_reward"] > best["J"]:
                best = {
                    "J": m["J_ref_reward"],
                    "state": {k: v.detach().cpu().clone() for k, v in policy.state_dict().items()},
                    "iter": it,
                    "val": m,
                }
    return best


def cmd_offline(args: argparse.Namespace) -> int:
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    cal = json.loads((MODELS / "g2_calibration.json").read_text())
    e_ref = float(cal["e_ref_j"])
    shadow, ep_tr, ep_va = _load_episodes(device, e_ref)
    baselines = {
        "train": evaluate_baselines(ep_tr, shadow, e_ref),
        "val": evaluate_baselines(ep_va, shadow, e_ref),
    }
    print("[TA-SAM offline] baselines:", json.dumps(baselines["val"], indent=1), flush=True)
    results: List[Dict[str, Any]] = []
    best_cfg = None
    (MODELS / "tasam").mkdir(parents=True, exist_ok=True)
    lam_sw = 0.02
    for lam_s in (2.0, 5.0, 10.0):
        for lam_pp in (0.05, 0.15):
            best = train_offline_config(
                ep_tr, ep_va, shadow, e_ref, device,
                lam_s=lam_s, lam_sw=lam_sw, lam_pp=lam_pp, iters=args.iters, seed=2026,
            )
            pol = TASAMPolicy()
            pol.load_state_dict(best["state"])
            ck = MODELS / "tasam" / f"offline_lS{lam_s:g}_lPP{lam_pp:g}.pt"
            save_tasam_checkpoint(
                ck, pol,
                {"lam_e": 1.0, "lam_s": lam_s, "lam_sw": lam_sw, "lam_pp": lam_pp, "gamma": 0.95, "e_ref": e_ref, "iter": best["iter"]},
            )
            rec = {"lam_s": lam_s, "lam_pp": lam_pp, "best_iter": best["iter"], "val": best["val"], "ckpt": str(ck)}
            results.append(rec)
            print("[TA-SAM offline]", json.dumps(rec), flush=True)
            if best_cfg is None or best["J"] > best_cfg["J"]:
                best_cfg = {**rec, "J": best["J"]}
    c0 = MODELS / "tasam" / "tasam_c0_offline.pt"
    pol, meta = load_tasam_checkpoint(Path(best_cfg["ckpt"]))
    save_tasam_checkpoint(c0, pol, meta)
    report = {
        "schema": "asgard.g3_offline_report.v3",
        "device": str(device),
        "gamma": 0.95,
        "iters": args.iters,
        "baselines_surrogate": baselines,
        "grid": results,
        "chosen": {k: best_cfg[k] for k in ("lam_s", "lam_pp", "best_iter", "val")},
        "c0_ckpt": str(c0),
        "c0_sha256": sha256_file(c0),
    }
    (MODELS / "g3_offline_report.json").write_text(json.dumps(report, indent=2) + "\n")
    print("[TA-SAM offline] chosen:", json.dumps(report["chosen"]), flush=True)
    return 0


def _load_round_data(
    round_dirs: List[Path], lam_e: float, lam_s: float, lam_sw: float, lam_pp: float, e_ref: float, gamma: float
) -> Dict[str, Any]:
    trajs: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    for rd in round_dirs:
        ctrl = rd / "control"
        roll = [json.loads(l) for l in (ctrl / "tasam_rollout.jsonl").read_text().splitlines() if l.strip()]
        app = {
            int(r["t_sim_ms"]): r
            for r in (json.loads(l) for l in (ctrl / "applied_actions.jsonl").read_text().splitlines() if l.strip())
        }
        for r in roll:
            t_ms = int(r["t_sim_ms"])
            if t_ms < 18000 or sum(r["mask"]) < 0.5:
                continue
            nxt = app.get(t_ms + 1000)
            if nxt is None:
                continue
            tel = nxt["cells"][r["cell"]]["telemetry"]
            r_aug = dict(r)
            r_aug["energy"] = float(tel["window_energy_j"])
            r_aug["thr"] = float(tel["cam_thr_mbps"])
            r_aug["p95"] = float(tel["cam_p95_ms"])
            r_aug["sens"] = float(nxt["sensor_delivery_ratio"])
            trajs.setdefault((str(rd), str(r["cell"])), []).append(r_aug)

    ctx_l, slot_l, mask_l, act_l, lp_l, val_l, done_l = [], [], [], [], [], [], []
    energy_l, thr_l, p95_l, sens_l, sw_l, pp_l = [], [], [], [], [], []
    for key in sorted(trajs):
        seq = sorted(trajs[key], key=lambda x: int(x["t_sim_ms"]))
        for j, r in enumerate(seq):
            ctx_l.append(r["ctx"])
            slot_l.append(r["slot"])
            mask_l.append(r["mask"])
            act_l.append(r["action_idx"])
            lp_l.append(r["logp_old"])
            val_l.append(r["value_old"])
            done_l.append(1.0 if j == len(seq) - 1 else 0.0)
            energy_l.append(r["energy"])
            thr_l.append(r["thr"])
            p95_l.append(r["p95"])
            sens_l.append(r["sens"])
            sw_l.append(r["switched"])
            pp_l.append(r["ping_pong"])

    t_f = lambda x: torch.tensor(np.asarray(x, dtype=np.float32))
    rewards = reward_fn(
        t_f(energy_l),
        violation_hinge(t_f(thr_l), t_f(p95_l), t_f(sens_l)),
        t_f(sw_l),
        t_f(pp_l),
        e_ref=e_ref,
        lam_e=lam_e,
        lam_s=lam_s,
        lam_sw=lam_sw,
        lam_pp=lam_pp,
    )
    adv, ret = compute_gae(rewards, t_f(val_l), t_f(done_l), gamma=gamma, gae_lambda=0.95)
    data = {
        "ctx": t_f(ctx_l),
        "slot": t_f(slot_l),
        "mask": t_f(mask_l),
        "action_idx": torch.tensor(np.asarray(act_l, dtype=np.int64)),
        "logp_old": t_f(lp_l),
        "advantages": adv,
        "returns": ret,
        "_stats": {
            "n": int(len(energy_l)),
            "mean_energy_over_eref": float(np.mean(energy_l) / e_ref),
            "mean_violation_hinge": float(violation_hinge(t_f(thr_l), t_f(p95_l), t_f(sens_l)).mean()),
            "mean_switch": float(np.mean(sw_l)),
            "mean_ping_pong": float(np.mean(pp_l)),
            "mean_reward": float(rewards.mean()),
        },
    }
    return data


def cmd_round(args: argparse.Namespace) -> int:
    policy, meta = load_tasam_checkpoint(Path(args.ckpt_in))
    policy.train()
    data = _load_round_data(
        [Path(p) for p in args.round_dirs],
        float(meta.get("lam_e", 1.0)),
        float(meta.get("lam_s", 5.0)),
        float(meta.get("lam_sw", 0.02)),
        float(meta.get("lam_pp", 0.08)),
        float(meta["e_ref"]),
        float(meta.get("gamma", 0.95)),
    )
    stats = data.pop("_stats")
    opt = torch.optim.Adam(policy.parameters(), lr=3e-4)
    info = ppo_update(policy, opt, data, epochs=args.epochs, minibatch=512, ent_coef=0.005)
    meta = dict(meta)
    meta["rounds"] = int(meta.get("rounds", 0)) + 1
    save_tasam_checkpoint(Path(args.ckpt_out), policy, meta)
    out = {"round_stats": stats, "ppo": info, "ckpt_out": args.ckpt_out, "sha256": sha256_file(Path(args.ckpt_out))}
    Path(args.ckpt_out).with_suffix(".json").write_text(json.dumps(out, indent=2) + "\n")
    print("[TA-SAM round]", json.dumps(out), flush=True)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("offline")
    a.add_argument("--iters", type=int, default=200)
    a.set_defaults(fn=cmd_offline)
    b = sub.add_parser("round")
    b.add_argument("--ckpt-in", required=True)
    b.add_argument("--ckpt-out", required=True)
    b.add_argument("--round-dirs", nargs="+", required=True)
    b.add_argument("--epochs", type=int, default=10)
    b.set_defaults(fn=cmd_round)
    args = ap.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
