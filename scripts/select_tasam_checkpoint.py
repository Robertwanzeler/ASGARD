#!/usr/bin/env python3
"""Select 1 frozen TA-SAM checkpoint strictly on `val[0..1]` in real ns-3 (S=6, 120s)."""

from __future__ import annotations

import argparse
import concurrent.futures
import csv
import json
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
SCRIPTS = ROOT / "scripts"
for p in (SRC, SCRIPTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from asgard_gate import summarize_gate_events
from asgard_manifest import load_asgard_slots, sha256_file
from run_asgard_arm import execute_asgard_arm

SEEDS_FILE = ROOT / "config" / "asgard_seeds.json"


def _load_val_pair() -> List[int]:
    parts = json.loads(SEEDS_FILE.read_text(encoding="utf-8"))["partitions"]
    tr = {int(x) for x in parts["train"]}
    va = [int(x) for x in parts["val"]]
    te = {int(x) for x in parts["test"]}
    rs = {int(x) for x in parts["reserve"]}
    sel = va[:2]
    assert set(sel).isdisjoint(tr | te | rs), "Seed partition overlap detected"
    return sel


def _summarize_selection_run(
    *,
    run_dir: Path,
    b0_perf_csv: Path,
    e_ref_j: float,
    warmup_ms: int,
) -> Dict[str, Any]:
    perf_csv = run_dir / "ns3_energy" / "AsgardPerfStream1s.csv"
    wall_csv = run_dir / "control" / "inference_wall_ms.csv"
    tasam_jsonl = run_dir / "control" / "tasam_decisions.jsonl"
    gate_jsonl = run_dir / "control" / "gate_events.jsonl"

    rows = [r for r in csv.DictReader(perf_csv.open("r", encoding="utf-8")) if int(r["t_sim_ms"]) > warmup_ms]
    b0_rows = [r for r in csv.DictReader(b0_perf_csv.open("r", encoding="utf-8")) if int(r["t_sim_ms"]) > warmup_ms]

    cam_sla = float(np.mean([float(r["cam_sla_met"]) for r in rows]))
    sens_mean = float(np.mean([float(r["sensor_delivery_ratio"]) for r in rows]))
    energy_j = float(sum(float(r["window_energy_j"]) for r in rows))
    b0_energy_j = float(sum(float(r["window_energy_j"]) for r in b0_rows))
    savings_pct = 100.0 * (b0_energy_j - energy_j) / max(1.0, b0_energy_j)
    max_p95_ms = float(np.max([min(float(r["cam_p95_max_ms"]), 2000.0) for r in rows]))

    t_recs = [
        json.loads(line)
        for line in tasam_jsonl.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    post_t = [r for r in t_recs if int(r["t_sim_ms"]) > warmup_ms]
    fb_rate = (
        float(np.mean([1.0 if (r.get("gate_fallback") or sum(r.get("mask", [])) == 0) else 0.0 for r in post_t]))
        if post_t
        else 0.0
    )
    sw_rate = float(np.mean([1.0 if r.get("switched") else 0.0 for r in post_t])) if post_t else 0.0
    pp_rate = float(np.mean([1.0 if r.get("ping_pong") else 0.0 for r in post_t])) if post_t else 0.0

    w_rows = list(csv.DictReader(wall_csv.open("r", encoding="utf-8")))
    walls = [float(r["wall_inference_ms"]) for r in w_rows]

    n_post = max(1, len(rows))
    e_norm = energy_j / (n_post * 3.0 * e_ref_j)
    j_real = -e_norm - 10.0 * (1.0 - cam_sla) - 0.05 * pp_rate

    return {
        "post_warmup_windows": len(rows),
        "cam_sla_met_rate": round(cam_sla, 4),
        "sensor_delivery_mean": round(sens_mean, 4),
        "post_warmup_energy_j": round(energy_j, 2),
        "b0_energy_j": round(b0_energy_j, 2),
        "energy_savings_pct": round(savings_pct, 2),
        "max_cam_p95_ms": round(max_p95_ms, 3),
        "gate_fallback_rate": round(fb_rate, 4),
        "switch_rate": round(sw_rate, 4),
        "ping_pong_rate": round(pp_rate, 4),
        "inference_wall_p95_ms": round(float(np.percentile(walls, 95)), 4) if walls else 0.0,
        "j_real": round(j_real, 5),
        "gate_summary": summarize_gate_events(gate_jsonl, perf_csv),
    }


def _is_cached_ok(run_dir: Path, sim_time: int, ckpt_sha: str) -> Dict[str, Any] | None:
    m_path = run_dir / "manifest.json"
    perf = run_dir / "ns3_energy" / "AsgardPerfStream1s.csv"
    if not (m_path.is_file() and perf.is_file() and (run_dir / "control" / "tasam_decisions.jsonl").is_file()):
        return None
    m = json.loads(m_path.read_text(encoding="utf-8"))
    if m.get("status") != "OK" or int(m.get("sim_time_s", -1)) != sim_time:
        return None
    if m.get("checkpoint_hashes", {}).get("tasam") != ckpt_sha:
        return None
    return {
        "arm_id": m["arm_id"],
        "seed": int(m["seed"]),
        "run_dir": str(run_dir),
        "status": "OK",
        "perf_csv": str(perf),
        "perf_sha256": sha256_file(perf),
        "ledger_sha256": sha256_file(run_dir / "control" / "control_ledger.jsonl"),
        "events_sha256": sha256_file(run_dir / "control" / "cmf_events.jsonl"),
        "gate_sha256": sha256_file(run_dir / "control" / "gate_events.jsonl"),
        "tasam_sha256": sha256_file(run_dir / "control" / "tasam_decisions.jsonl"),
        "cached": True,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--sim-time", type=int, default=120)
    ap.add_argument("--out-dir", type=Path, default=ROOT / "runs" / "g3_selection")
    ap.add_argument("--val-dir", type=Path, default=ROOT / "runs" / "g2_val_calibration")
    ap.add_argument("--models-dir", type=Path, default=ROOT / "models")
    ap.add_argument("--candidates", type=str, default="c0_offline,round1,round2")
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()

    out_root = args.out_dir.resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    models_dir = args.models_dir.resolve()
    tasam_dir = models_dir / "tasam"
    cal_g2 = json.loads((models_dir / "g2_calibration.json").read_text(encoding="utf-8"))
    e_ref_j = float(cal_g2["e_ref_j"])

    cand_map = {
        "c0_offline": tasam_dir / "tasam_c0_offline.pt",
        "round1": tasam_dir / "tasam_round1.pt",
        "round2": tasam_dir / "tasam_round2.pt",
    }
    candidates: List[Tuple[str, Path]] = [
        (lbl.strip(), cand_map[lbl.strip()])
        for lbl in args.candidates.split(",")
        if lbl.strip()
    ]
    for lbl, ck in candidates:
        if not ck.is_file():
            raise FileNotFoundError(f"Missing candidate checkpoint {lbl}: {ck}")

    val_pair = _load_val_pair()
    slots = load_asgard_slots()
    b0_by_seed = {
        s: args.val_dir / f"B0_seed{s}" / "ns3_energy" / "AsgardPerfStream1s.csv"
        for s in val_pair
    }
    for s, p in b0_by_seed.items():
        if not p.is_file():
            raise FileNotFoundError(f"Missing paired B0 perf CSV for val seed {s}: {p}")

    jobs: List[Tuple[str, Path, int, Path]] = []
    results: List[Dict[str, Any]] = []
    for lbl, ck in candidates:
        ck_sha = sha256_file(ck)
        for s in val_pair:
            rdir = out_root / f"{lbl}_seed{s}"
            cached = None if args.force else _is_cached_ok(rdir, args.sim_time, ck_sha)
            if cached is not None:
                cached["candidate_label"] = lbl
                cached["ckpt_path"] = str(ck)
                cached["ckpt_sha256"] = ck_sha
                results.append(cached)
                print(f"[G3-Sel] Reusing cached {lbl} seed={s}", flush=True)
            else:
                jobs.append((lbl, ck, s, rdir))

    for w_start in range(0, len(jobs), 6):
        wave = jobs[w_start : w_start + 6]
        print(f"[G3-Sel] Launching wave ({len(wave)} jobs, {args.sim_time}s)...", flush=True)
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(wave)) as pool:
            futs = {
                pool.submit(
                    execute_asgard_arm,
                    arm_id="A3",
                    seed=seed,
                    slot=slots[idx],
                    run_dir=rdir,
                    sim_time_s=args.sim_time,
                    cmf_policy="sla_first",
                    param_groups_mode="incomplete",
                    paired_b0_perf_csv=b0_by_seed[seed],
                    models_dir=models_dir,
                    tasam_ckpt=ck,
                    tasam_explore=False,
                ): (lbl, ck, seed, rdir)
                for idx, (lbl, ck, seed, rdir) in enumerate(wave)
            }
            for fut in concurrent.futures.as_completed(futs):
                lbl, ck, seed, _ = futs[fut]
                res = fut.result()
                res["candidate_label"] = lbl
                res["ckpt_path"] = str(ck)
                res["ckpt_sha256"] = sha256_file(ck)
                print(f"[G3-Sel] Completed {lbl} seed={seed} status={res['status']}", flush=True)
                results.append(res)

    if not all(r["status"] == "OK" for r in results):
        raise RuntimeError("One or more G3 selection runs failed")

    warmup_ms = 18000 if args.sim_time >= 100 else 4500
    for r in results:
        r["metrics"] = _summarize_selection_run(
            run_dir=Path(r["run_dir"]),
            b0_perf_csv=b0_by_seed[int(r["seed"])],
            e_ref_j=e_ref_j,
            warmup_ms=warmup_ms,
        )

    cand_summaries: List[Dict[str, Any]] = []
    for lbl, ck in candidates:
        sub = [r for r in results if r["candidate_label"] == lbl]
        sla = float(np.mean([r["metrics"]["cam_sla_met_rate"] for r in sub]))
        sens = float(np.mean([r["metrics"]["sensor_delivery_mean"] for r in sub]))
        sav = float(np.mean([r["metrics"]["energy_savings_pct"] for r in sub]))
        fb = float(np.mean([r["metrics"]["gate_fallback_rate"] for r in sub]))
        sw = float(np.mean([r["metrics"]["switch_rate"] for r in sub]))
        pp = float(np.mean([r["metrics"]["ping_pong_rate"] for r in sub]))
        j_mean = float(np.mean([r["metrics"]["j_real"] for r in sub]))
        p95 = float(np.max([r["metrics"]["max_cam_p95_ms"] for r in sub]))
        cand_summaries.append(
            {
                "label": lbl,
                "ckpt_path": str(ck),
                "ckpt_sha256": sha256_file(ck),
                "mean_cam_sla_met_rate": round(sla, 4),
                "mean_sensor_delivery": round(sens, 4),
                "mean_energy_savings_pct": round(sav, 2),
                "mean_gate_fallback_rate": round(fb, 4),
                "mean_switch_rate": round(sw, 4),
                "mean_ping_pong_rate": round(pp, 4),
                "mean_j_real": round(j_mean, 5),
                "max_cam_p95_ms": round(p95, 3),
            }
        )

    sla_ok = [c for c in cand_summaries if c["mean_cam_sla_met_rate"] >= 0.99]
    pool_cands = sla_ok if sla_ok else cand_summaries
    winner = max(pool_cands, key=lambda c: (c["mean_j_real"], c["mean_energy_savings_pct"]))

    selected_dst = models_dir / "tasam_selected.pt"
    shutil.copy2(winner["ckpt_path"], selected_dst)

    cal_g3 = {
        "schema": "asgard.g3_calibration.v1",
        "sim_time_s": args.sim_time,
        "selection_seeds": val_pair,
        "selected_label": winner["label"],
        "source_checkpoint": winner["ckpt_path"],
        "selected_checkpoint": str(selected_dst),
        "tasam_ckpt_sha256": sha256_file(selected_dst),
        "armd_ckpt_sha256": cal_g2.get("armd_ckpt_sha256"),
        "shadow_ckpt_sha256": cal_g2.get("shadow_ckpt_sha256"),
        "candidates": cand_summaries,
        "runs": results,
    }
    cal_out = models_dir / "g3_calibration.json"
    cal_out.write_text(json.dumps(cal_g3, indent=2) + "\n", encoding="utf-8")
    print(
        f"[G3-Sel] Selected {winner['label']} -> {selected_dst} "
        f"(SLA={winner['mean_cam_sla_met_rate']} savings={winner['mean_energy_savings_pct']}% J_real={winner['mean_j_real']})",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
