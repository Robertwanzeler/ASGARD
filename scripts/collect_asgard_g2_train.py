#!/usr/bin/env python3
"""Collect isolated 120s ASGARD datasets on disjoint train or val seed partitions."""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
SCRIPTS = ROOT / "scripts"
for p in (SRC, SCRIPTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from asgard_manifest import load_asgard_slots, sha256_file
from run_asgard_arm import execute_asgard_arm

SEEDS_FILE = ROOT / "config" / "asgard_seeds.json"

NODE_NAMES = [
    "TxPower",
    "CellSleep",
    "PRBAllocation",
    "DLSymbols",
    "PRBPriority",
    "CameraThroughput",
    "CameraP95Latency",
    "PRBUtilization",
    "Energy",
]

FEATURE_NAMES = [
    "tel_cam_thr_mbps",
    "tel_cam_p95_ms",
    "tel_sensor_delivery_ratio",
    "tel_prb_util",
    "tel_window_energy_j",
    "curr_tx_power_pct",
    "curr_cell_sleep",
    "curr_prb_alloc_pct",
    "curr_dl_symbols_bp",
    "curr_prb_priority_bp",
    "delta_thr_mbps",
    "delta_p95_ms",
    "delta_prb_util",
    "cand_tx_power_pct",
    "cand_cell_sleep",
    "cand_prb_alloc_pct",
    "cand_dl_symbols_bp",
    "cand_prb_priority_bp",
    "diff_tx_power_pct",
    "diff_cell_sleep",
    "diff_prb_alloc_pct",
    "diff_dl_symbols_bp",
    "diff_prb_priority_bp",
]

TARGET_NAMES = [
    "next_cam_thr_mbps",
    "next_cam_p95_ms",
    "next_sensor_delivery_ratio",
    "next_cell_energy_j",
]


def load_disjoint_partition(split: str) -> List[int]:
    if split not in {"train", "val"}:
        raise ValueError(f"G2 collector only permits 'train' or 'val', got {split!r}")
    data = json.loads(SEEDS_FILE.read_text(encoding="utf-8"))
    parts = data["partitions"]
    seen = set()
    for name, lst in parts.items():
        s = set(int(x) for x in lst)
        overlap = seen & s
        if overlap:
            raise RuntimeError(f"Seed partition leakage detected in {name}: {sorted(overlap)}")
        seen |= s
    return [int(x) for x in parts[split]]


def build_transition_features(
    *,
    tel: Dict[str, float],
    prev_tel: Optional[Dict[str, float]],
    sens_deliv: float,
    action: Dict[str, int],
) -> np.ndarray:
    d_thr = float(tel["cam_thr_mbps"]) - float(prev_tel["cam_thr_mbps"]) if prev_tel else 0.0
    d_p95 = float(tel["cam_p95_ms"]) - float(prev_tel["cam_p95_ms"]) if prev_tel else 0.0
    d_prb = float(tel["prb_util"]) - float(prev_tel["prb_util"]) if prev_tel else 0.0

    c_pwr = float(tel["tx_power_pct"])
    c_slp = float(tel["cell_sleep"])
    c_prb = float(tel["prb_alloc_pct"])
    c_sym = float(tel["dl_symbols_bp"])
    c_pri = float(tel["prb_priority_bp"])

    a_pwr = float(action["tx_power_pct"])
    a_slp = float(action["cell_sleep"])
    a_prb = float(action["prb_alloc_pct"])
    a_sym = float(action["dl_symbols_bp"])
    a_pri = float(action["prb_priority_bp"])

    return np.array(
        [
            float(tel["cam_thr_mbps"]),
            float(tel["cam_p95_ms"]),
            float(sens_deliv),
            float(tel["prb_util"]),
            float(tel["window_energy_j"]),
            c_pwr,
            c_slp,
            c_prb,
            c_sym,
            c_pri,
            d_thr,
            d_p95,
            d_prb,
            a_pwr,
            a_slp,
            a_prb,
            a_sym,
            a_pri,
            a_pwr - c_pwr,
            a_slp - c_slp,
            a_prb - c_prb,
            a_sym - c_sym,
            a_pri - c_pri,
        ],
        dtype=np.float32,
    )


def _is_run_complete(run_dir: Path, sim_time_s: int) -> Optional[Dict[str, Any]]:
    manifest_path = run_dir / "manifest.json"
    perf_csv = run_dir / "ns3_energy" / "AsgardPerfStream1s.csv"
    applied_jsonl = run_dir / "control" / "applied_actions.jsonl"
    if not (manifest_path.is_file() and perf_csv.is_file() and applied_jsonl.is_file()):
        return None
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("status") != "OK":
        return None
    if int(manifest.get("extra", {}).get("sim_time_s", -1)) != int(sim_time_s):
        return None
    return {
        "arm_id": manifest["arm_id"],
        "seed": int(manifest["seed"]),
        "slot_id": manifest.get("extra", {}).get("slot_id", "cached"),
        "run_dir": str(run_dir),
        "status": "OK",
        "wall_time_sec": float(manifest.get("wall_time_sec", 0.0)),
        "perf_csv": str(perf_csv),
        "perf_sha256": sha256_file(perf_csv),
        "cached": True,
    }


def _run_jobs_in_waves(
    jobs: List[Tuple[str, int, Path, Optional[Path]]],
    *,
    sim_time_s: int,
    max_workers: int,
    force: bool,
) -> List[Dict[str, Any]]:
    slots = load_asgard_slots()
    n_workers = max(1, min(int(max_workers), len(slots)))
    pending: List[Tuple[str, int, Path, Optional[Path]]] = []
    results: List[Dict[str, Any]] = []

    for arm, seed, rdir, b0_perf in jobs:
        if not force:
            cached = _is_run_complete(rdir, sim_time_s)
            if cached is not None:
                print(f"[G2] Reusing cached {arm} seed={seed} ({rdir.name})", flush=True)
                results.append(cached)
                continue
        pending.append((arm, seed, rdir, b0_perf))

    for wave_idx, start in enumerate(range(0, len(pending), n_workers), 1):
        wave = pending[start : start + n_workers]
        print(
            f"[G2] Launching wave {wave_idx}: {len(wave)} jobs ({[(a, s) for a, s, _, _ in wave]})",
            flush=True,
        )
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(wave)) as pool:
            futs = [
                pool.submit(
                    execute_asgard_arm,
                    arm_id=arm,
                    seed=seed,
                    slot=slots[idx],
                    run_dir=rdir,
                    sim_time_s=sim_time_s,
                    cmf_policy="sla_first",
                    param_groups_mode="incomplete",
                    paired_b0_perf_csv=b0_perf,
                )
                for idx, (arm, seed, rdir, b0_perf) in enumerate(wave)
            ]
            for fut in concurrent.futures.as_completed(futs):
                res = fut.result()
                print(
                    f"[G2] Completed {res['arm_id']} seed={res['seed']} status={res['status']} wall={res['wall_time_sec']}s",
                    flush=True,
                )
                results.append(res)
    return results


def build_dataset_from_runs(
    run_entries: List[Dict[str, Any]],
    *,
    warmup_ms: int = 18000,
) -> Dict[str, Any]:
    cell_ids = ("2", "3", "4")
    all_X: List[np.ndarray] = []
    all_Y: List[np.ndarray] = []
    trans_seed: List[int] = []
    trans_arm: List[str] = []
    trans_cell: List[int] = []
    trans_t_ms: List[int] = []

    series_list: List[np.ndarray] = []
    series_seeds: List[int] = []
    series_arms: List[str] = []
    sla_violations = 0
    sleep_steps = 0

    for entry in sorted(run_entries, key=lambda r: (str(r["arm_id"]), int(r["seed"]))):
        rdir = Path(entry["run_dir"])
        applied_path = rdir / "control" / "applied_actions.jsonl"
        rows = [
            json.loads(line)
            for line in applied_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        rows.sort(key=lambda r: int(r["t_sim_ms"]))
        if len(rows) < 2:
            raise RuntimeError(f"Too few applied_actions rows in {applied_path}: {len(rows)}")

        # Build aligned causal window series (T-1, 3, 9): action chosen at t -> KPI measured at t+1
        t_len = len(rows) - 1
        seq = np.zeros((t_len, 3, 9), dtype=np.float32)

        for t_idx in range(t_len):
            cur = rows[t_idx]
            nxt = rows[t_idx + 1]
            t_ms = int(cur["t_sim_ms"])
            prev = rows[t_idx - 1] if t_idx > 0 else None
            sens_cur = float(cur["sensor_delivery_ratio"])
            sens_nxt = float(nxt["sensor_delivery_ratio"])

            for c_idx, cid in enumerate(cell_ids):
                act = cur["cells"][cid]["action"]
                tel_cur = cur["cells"][cid]["telemetry"]
                tel_nxt = nxt["cells"][cid]["telemetry"]
                prev_tel = prev["cells"][cid]["telemetry"] if prev is not None else None

                seq[t_idx, c_idx] = np.array(
                    [
                        float(act["tx_power_pct"]),
                        float(act["cell_sleep"]),
                        float(act["prb_alloc_pct"]),
                        float(act["dl_symbols_bp"]),
                        float(act["prb_priority_bp"]),
                        float(tel_nxt["cam_thr_mbps"]),
                        float(tel_nxt["cam_p95_ms"]),
                        float(tel_nxt["prb_util"]),
                        float(tel_nxt["window_energy_j"]),
                    ],
                    dtype=np.float32,
                )

                if t_ms >= warmup_ms:
                    x_vec = build_transition_features(
                        tel=tel_cur,
                        prev_tel=prev_tel,
                        sens_deliv=sens_cur,
                        action=act,
                    )
                    y_vec = np.array(
                        [
                            float(tel_nxt["cam_thr_mbps"]),
                            float(tel_nxt["cam_p95_ms"]),
                            float(sens_nxt),
                            float(tel_nxt["window_energy_j"]),
                        ],
                        dtype=np.float32,
                    )
                    all_X.append(x_vec)
                    all_Y.append(y_vec)
                    trans_seed.append(int(entry["seed"]))
                    trans_arm.append(str(entry["arm_id"]))
                    trans_cell.append(int(cid))
                    trans_t_ms.append(t_ms)
                    if act["cell_sleep"] == 1:
                        sleep_steps += 1
                    if y_vec[0] < 25.0 or y_vec[1] > 100.0 or y_vec[2] < 0.95:
                        sla_violations += 1

        series_list.append(seq)
        series_seeds.append(int(entry["seed"]))
        series_arms.append(str(entry["arm_id"]))

    min_t = min(s.shape[0] for s in series_list)
    series_arr = np.stack([s[:min_t] for s in series_list], axis=0)
    X_arr = np.stack(all_X, axis=0)
    Y_arr = np.stack(all_Y, axis=0)

    return {
        "X": X_arr,
        "Y": Y_arr,
        "trans_seed": np.array(trans_seed, dtype=np.int64),
        "trans_arm": np.array(trans_arm),
        "trans_cell": np.array(trans_cell, dtype=np.int64),
        "trans_t_ms": np.array(trans_t_ms, dtype=np.int64),
        "series": series_arr,
        "series_seeds": np.array(series_seeds, dtype=np.int64),
        "series_arms": np.array(series_arms),
        "feature_names": np.array(FEATURE_NAMES),
        "target_names": np.array(TARGET_NAMES),
        "node_names": np.array(NODE_NAMES),
        "stats": {
            "num_runs": len(series_list),
            "series_steps": int(min_t),
            "num_transitions": int(X_arr.shape[0]),
            "sleep_steps_post_warmup": int(sleep_steps),
            "sla_violations_post_warmup": int(sla_violations),
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", default="train", choices=["train", "val"])
    parser.add_argument("--arms", default=None, help="Comma-separated arms")
    parser.add_argument("--max-seeds", type=int, default=None)
    parser.add_argument("--sim-time", type=int, default=120)
    parser.add_argument("--max-workers", type=int, default=6)
    parser.add_argument("--out-dir", type=Path, default=None)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()

    seeds = load_disjoint_partition(args.split)
    if args.max_seeds is not None:
        seeds = seeds[: args.max_seeds]
    elif args.split == "val":
        seeds = seeds[:3]

    if args.arms is None:
        arms = ["G2_INTERVENTION"] if args.split == "train" else ["B0", "B1", "B3", "G2_INTERVENTION"]
    else:
        arms = [a.strip().upper() for a in args.arms.split(",") if a.strip()]

    out_root = (
        args.out_dir
        if args.out_dir is not None
        else (ROOT / "runs" / ("g2_train_interventions" if args.split == "train" else "g2_val_calibration"))
    ).resolve()
    out_root.mkdir(parents=True, exist_ok=True)

    # Run B0 first if requested so B3 can pair against B0 on the same seed.
    all_results: List[Dict[str, Any]] = []
    b0_by_seed: Dict[int, Path] = {}
    if "B0" in arms:
        b0_jobs = [("B0", s, out_root / f"B0_seed{s}", None) for s in seeds]
        b0_res = _run_jobs_in_waves(
            b0_jobs, sim_time_s=args.sim_time, max_workers=args.max_workers, force=args.force
        )
        all_results.extend(b0_res)
        for r in b0_res:
            if r["status"] == "OK":
                b0_by_seed[int(r["seed"])] = Path(r["perf_csv"])

    rest_jobs: List[Tuple[str, int, Path, Optional[Path]]] = []
    for arm in arms:
        if arm == "B0":
            continue
        for s in seeds:
            b0_perf = b0_by_seed.get(s) if arm == "B3" else None
            rest_jobs.append((arm, s, out_root / f"{arm}_seed{s}", b0_perf))

    if rest_jobs:
        rest_res = _run_jobs_in_waves(
            rest_jobs, sim_time_s=args.sim_time, max_workers=args.max_workers, force=args.force
        )
        all_results.extend(rest_res)

    all_ok = all(r["status"] == "OK" for r in all_results)
    summary: Dict[str, Any] = {
        "schema": "asgard.g2_collection.v1",
        "split": args.split,
        "arms": arms,
        "seeds": seeds,
        "sim_time_s": args.sim_time,
        "all_ok": all_ok,
        "runs": all_results,
    }

    if all_ok and all_results:
        ds = build_dataset_from_runs(all_results, warmup_ms=18000 if args.sim_time >= 100 else 4500)
        npz_path = out_root / f"g2_{args.split}_dataset.npz"
        np.savez_compressed(
            npz_path,
            **{k: v for k, v in ds.items() if k != "stats"},
        )
        summary["dataset_npz"] = str(npz_path)
        summary["dataset_sha256"] = sha256_file(npz_path)
        summary["dataset_stats"] = ds["stats"]

    summary_path = out_root / f"g2_{args.split}_summary.json"
    summary_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(f"[G2] Saved {summary_path} | all_ok={all_ok}", flush=True)
    return 0 if all_ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
