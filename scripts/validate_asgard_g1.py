#!/usr/bin/env python3
"""Gate G1 real ns-3 validation across 3 val seeds (arms B0, B1, B3) + 3x determinism.

Uses ONLY `val` seeds from config/asgard_seeds.json (never `test`).
Runs in 2 parallel S=6 waves:
  - Wave 1 (S=6): B0 on val[0..2] (slots 0..2) + B1 on val[0..2] (slots 3..5)
  - Wave 2 (S=6): B3 (SLA-first, incomplete groups) on val[0..2] (slots 0..2)
                  + B3 3x repetition on val[0] (slots 3..5)
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
SCRIPTS = ROOT / "scripts"
for p in (str(SRC), str(SCRIPTS)):
    if p not in sys.path:
        sys.path.insert(0, p)

from asgard_manifest import load_asgard_slots
from run_asgard_arm import execute_asgard_arm

SEEDS_PATH = ROOT / "config" / "asgard_seeds.json"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=ROOT / "runs" / "g1_validation")
    parser.add_argument("--sim-time", type=int, default=30)
    args = parser.parse_args()

    out_root = args.out_dir.resolve()
    if out_root.exists():
        shutil.rmtree(out_root)
    out_root.mkdir(parents=True, exist_ok=True)

    val_seeds: List[int] = [
        int(s) for s in json.loads(SEEDS_PATH.read_text(encoding="utf-8"))["partitions"]["val"][:3]
    ]
    slots = load_asgard_slots()
    sim_s = int(args.sim_time)

    # Wave 1: B0 on val[0..2] + B1 on val[0..2] (parallel S=6)
    print(f"[G1] Wave 1 (S=6, {sim_s}s): B0 + B1 across 3 val seeds {val_seeds}...", flush=True)
    wave1_jobs = []
    for i, seed in enumerate(val_seeds):
        wave1_jobs.append(("B0", seed, slots[i], out_root / f"B0_seed{seed}"))
        wave1_jobs.append(("B1", seed, slots[i + 3], out_root / f"B1_seed{seed}"))

    wave1_results: List[Dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        futs = [
            pool.submit(
                execute_asgard_arm,
                arm_id=arm,
                seed=seed,
                slot=slot,
                run_dir=rdir,
                sim_time_s=sim_s,
            )
            for arm, seed, slot, rdir in wave1_jobs
        ]
        for fut in concurrent.futures.as_completed(futs):
            wave1_results.append(fut.result())

    b0_by_seed = {r["seed"]: Path(r["perf_csv"]) for r in wave1_results if r["arm_id"] == "B0"}
    print(
        f"[G1] Wave 1 done: all_ok={all(r['status']=='OK' for r in wave1_results)}",
        flush=True,
    )

    # Wave 2: B3 (incomplete) on val[0..2], B3 (complete) on val[0], + 2 extra B3 reps (3x determinism)
    print(
        f"[G1] Wave 2 (S=6, {sim_s}s): B3(incomplete) on 3 val seeds + B3(complete) on val[0] + 3x determinism on val[0]={val_seeds[0]}...",
        flush=True,
    )
    wave2_jobs = []
    for i, seed in enumerate(val_seeds):
        wave2_jobs.append((seed, slots[i], out_root / f"B3_seed{seed}", b0_by_seed.get(seed), "incomplete"))
    wave2_jobs.append((val_seeds[0], slots[3], out_root / f"B3_complete_seed{val_seeds[0]}", b0_by_seed.get(val_seeds[0]), "complete"))
    for rep in range(2):
        wave2_jobs.append((val_seeds[0], slots[rep + 4], out_root / f"B3_det_rep{rep}", b0_by_seed.get(val_seeds[0]), "incomplete"))

    wave2_results: List[Dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        futs = [
            pool.submit(
                execute_asgard_arm,
                arm_id="B3",
                seed=seed,
                slot=slot,
                run_dir=rdir,
                sim_time_s=sim_s,
                cmf_policy="sla_first",
                param_groups_mode=pg_mode,
                paired_b0_perf_csv=b0_perf,
            )
            for seed, slot, rdir, b0_perf, pg_mode in wave2_jobs
        ]
        for fut in concurrent.futures.as_completed(futs):
            wave2_results.append(fut.result())

    b3_main = [r for r in wave2_results if "B3_seed" in r["run_dir"]]
    b3_complete = next(r for r in wave2_results if "B3_complete_seed" in r["run_dir"])
    b3_det = [r for r in wave2_results if "B3_det_rep" in r["run_dir"]]
    b3_val0_main = next(r for r in b3_main if r["seed"] == val_seeds[0])
    det_group = [b3_val0_main, *b3_det]

    det_perf_ok = len({r["perf_sha256"] for r in det_group}) == 1
    det_ledger_ok = len({r["ledger_sha256"] for r in det_group}) == 1
    det_events_ok = len({r["events_sha256"] for r in det_group}) == 1
    det_truth_ok = len({r["truth_sha256"] for r in det_group}) == 1
    determinism_ok = det_perf_ok and det_ledger_ok and det_events_ok and det_truth_ok

    agg_truth = {"direct": 0, "indirect": 0, "implicit": 0}
    for r in wave1_results + b3_main:
        tc = (r.get("truth_summary") or {}).get("truth_counts", {})
        for k in agg_truth:
            agg_truth[k] += int(tc.get(k, 0))

    summary = {
        "schema": "asgard.g1_validation.v2",
        "sim_time_s": sim_s,
        "val_seeds": val_seeds,
        "all_12_ok": all(r["status"] == "OK" for r in wave1_results + wave2_results),
        "aggregate_truth_counts": agg_truth,
        "all_three_conflict_types_observed": all(v > 0 for v in agg_truth.values()),
        "b3_determinism_3x": {
            "ok": determinism_ok,
            "perf_ok": det_perf_ok,
            "ledger_ok": det_ledger_ok,
            "events_ok": det_events_ok,
            "truth_ok": det_truth_ok,
        },
        "b3_complete_run": b3_complete,
        "wave1": wave1_results,
        "wave2": wave2_results,
    }
    summary_path = out_root / "g1_validation_summary.json"
    summary_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(f"[G1] Saved {summary_path} | all_12_ok={summary['all_12_ok']} truth={agg_truth} det={determinism_ok}", flush=True)
    return 0 if (summary["all_12_ok"] and summary["all_three_conflict_types_observed"] and determinism_ok) else 2


if __name__ == "__main__":
    raise SystemExit(main())
