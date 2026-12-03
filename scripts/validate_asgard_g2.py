#!/usr/bin/env python3
"""Gate G2 Validation (S=6, 120s on val[0..2]): Arm A4 + 3x determinism + B3 comparison."""

from __future__ import annotations

import argparse
import concurrent.futures
import csv
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
SCRIPTS = ROOT / "scripts"
for p in (SRC, SCRIPTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from asgard_gate import summarize_gate_events
from asgard_manifest import load_asgard_slots
from run_asgard_arm import execute_asgard_arm


def _summarize_perf_and_lat(perf_csv: Path, wall_csv: Path, warmup_ms: int = 18000) -> Dict[str, Any]:
    rows = list(csv.DictReader(perf_csv.open("r", encoding="utf-8")))
    post = [r for r in rows if int(r["t_sim_ms"]) > warmup_ms]
    if not post:
        post = rows
    sla_rate = float(np.mean([float(r["cam_sla_met"]) for r in post]))
    sens_mean = float(np.mean([float(r["sensor_delivery_ratio"]) for r in post]))
    total_energy_j = float(sum(float(r["window_energy_j"]) for r in post))
    p95_max_ms = float(np.max([min(float(r["cam_p95_max_ms"]), 2000.0) for r in post]))

    w_rows = list(csv.DictReader(wall_csv.open("r", encoding="utf-8")))
    walls = [float(r["wall_inference_ms"]) for r in w_rows]
    return {
        "post_warmup_windows": len(post),
        "cam_sla_met_rate": round(sla_rate, 4),
        "sensor_delivery_mean": round(sens_mean, 4),
        "post_warmup_energy_j": round(total_energy_j, 2),
        "max_cam_p95_ms": round(p95_max_ms, 3),
        "inference_wall_p95_ms": round(float(np.percentile(walls, 95)), 4) if walls else 0.0,
        "inference_wall_max_ms": round(float(np.max(walls)), 4) if walls else 0.0,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=ROOT / "runs" / "g2_validation")
    parser.add_argument("--val-dir", type=Path, default=ROOT / "runs" / "g2_val_calibration")
    parser.add_argument("--models-dir", type=Path, default=ROOT / "models")
    parser.add_argument("--sim-time", type=int, default=120)
    args = parser.parse_args()

    out_root = args.out_dir.resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    slots = load_asgard_slots()
    seeds_data = json.loads((ROOT / "config" / "asgard_seeds.json").read_text(encoding="utf-8"))
    val_seeds: List[int] = [int(s) for s in seeds_data["partitions"]["val"][:3]]

    b0_by_seed = {
        s: args.val_dir / f"B0_seed{s}" / "ns3_energy" / "AsgardPerfStream1s.csv"
        for s in val_seeds
    }

    jobs = [
        ("A4", val_seeds[0], slots[0], out_root / f"A4_seed{val_seeds[0]}"),
        ("A4", val_seeds[1], slots[1], out_root / f"A4_seed{val_seeds[1]}"),
        ("A4", val_seeds[2], slots[2], out_root / f"A4_seed{val_seeds[2]}"),
        ("A4", val_seeds[0], slots[3], out_root / "A4_det_rep0"),
        ("A4", val_seeds[0], slots[4], out_root / "A4_det_rep1"),
        ("B3", val_seeds[0], slots[5], out_root / f"B3_seed{val_seeds[0]}"),
    ]

    print(
        f"[G2-Val] Launching S=6 ({args.sim_time}s): A4 across val[0..2] + 3x determinism + B3 on val[0]",
        flush=True,
    )
    results: List[Dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        futs = [
            pool.submit(
                execute_asgard_arm,
                arm_id=arm,
                seed=seed,
                slot=slot,
                run_dir=rdir,
                sim_time_s=args.sim_time,
                cmf_policy="sla_first",
                param_groups_mode="incomplete",
                paired_b0_perf_csv=b0_by_seed.get(seed),
                models_dir=args.models_dir,
            )
            for arm, seed, slot, rdir in jobs
        ]
        for fut in concurrent.futures.as_completed(futs):
            res = fut.result()
            rdir = Path(res["run_dir"])
            if res["status"] == "OK":
                res["kpis"] = _summarize_perf_and_lat(
                    Path(res["perf_csv"]),
                    rdir / "control" / "inference_wall_ms.csv",
                    warmup_ms=18000 if args.sim_time >= 100 else 4500,
                )
                b0_perf = b0_by_seed.get(int(res["seed"]))
                if b0_perf and b0_perf.is_file():
                    b0_k = _summarize_perf_and_lat(
                        b0_perf,
                        args.val_dir / f"B0_seed{res['seed']}" / "control" / "inference_wall_ms.csv",
                        warmup_ms=18000 if args.sim_time >= 100 else 4500,
                    )
                    res["kpis"]["b0_energy_j"] = b0_k["post_warmup_energy_j"]
                    res["kpis"]["energy_savings_pct"] = round(
                        100.0
                        * (b0_k["post_warmup_energy_j"] - res["kpis"]["post_warmup_energy_j"])
                        / max(1.0, b0_k["post_warmup_energy_j"]),
                        2,
                    )
                if res["arm_id"] == "A4":
                    res["gate_summary"] = summarize_gate_events(
                        rdir / "control" / "gate_events.jsonl",
                        Path(res["perf_csv"]),
                    )
            results.append(res)

    a4_main = [r for r in results if r["arm_id"] == "A4" and "A4_seed" in r["run_dir"]]
    a4_det = [r for r in results if "A4_det_rep" in r["run_dir"]]
    a4_val0 = next(r for r in a4_main if r["seed"] == val_seeds[0])
    det_group = [a4_val0, *a4_det]

    det_perf_ok = len({r.get("perf_sha256") for r in det_group}) == 1
    det_ledger_ok = len({r.get("ledger_sha256") for r in det_group}) == 1
    det_events_ok = len({r.get("events_sha256") for r in det_group}) == 1
    det_gate_ok = len({r.get("gate_sha256") for r in det_group}) == 1
    det_ok = det_perf_ok and det_ledger_ok and det_events_ok and det_gate_ok

    train_rep_path = args.models_dir / "g2_training_report.json"
    train_rep = (
        json.loads(train_rep_path.read_text(encoding="utf-8"))
        if train_rep_path.is_file()
        else {}
    )

    all_ok = all(r["status"] == "OK" for r in results)
    summary = {
        "schema": "asgard.g2_validation.v1",
        "sim_time_s": args.sim_time,
        "val_seeds": val_seeds,
        "all_ok": all_ok,
        "a4_determinism_3x": {
            "ok": det_ok,
            "perf_ok": det_perf_ok,
            "ledger_ok": det_ledger_ok,
            "events_ok": det_events_ok,
            "gate_ok": det_gate_ok,
        },
        "a4_aggregate": {
            "mean_sla_met_rate": round(
                float(np.mean([r["kpis"]["cam_sla_met_rate"] for r in a4_main if "kpis" in r])), 4
            )
            if a4_main
            else 0.0,
            "mean_energy_savings_pct": round(
                float(
                    np.mean(
                        [
                            r["kpis"].get("energy_savings_pct", 0.0)
                            for r in a4_main
                            if "kpis" in r
                        ]
                    )
                ),
                2,
            )
            if a4_main
            else 0.0,
            "max_inference_wall_p95_ms": max(
                (r["kpis"]["inference_wall_p95_ms"] for r in a4_main if "kpis" in r),
                default=0.0,
            ),
        },
        "training_and_discovery_benchmarks": train_rep,
        "runs": results,
    }
    summary_path = out_root / "g2_validation_summary.json"
    summary_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(f"[G2-Val] Saved {summary_path} | all_ok={all_ok} det_ok={det_ok}", flush=True)
    return 0 if (all_ok and det_ok) else 2


if __name__ == "__main__":
    raise SystemExit(main())
