#!/usr/bin/env python3
"""Gate G3 Pilot: 5 val seeds x 7 arms (B0, B1, B3, A1, A2, A3, A4) + 3x A3 determinism."""

from __future__ import annotations

import argparse
import concurrent.futures
import csv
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

from asgard_gate import summarize_gate_events
from asgard_manifest import load_asgard_slots, sha256_file
from run_asgard_arm import execute_asgard_arm

SEEDS_FILE = ROOT / "config" / "asgard_seeds.json"
ARMS = ["B0", "B1", "B3", "A1", "A2", "A3", "A4"]


def _load_val_5() -> List[int]:
    parts = json.loads(SEEDS_FILE.read_text(encoding="utf-8"))["partitions"]
    val = [int(s) for s in parts["val"][:5]]
    forbidden = {int(s) for s in parts["train"]} | {int(s) for s in parts["test"]} | {int(s) for s in parts["reserve"]}
    assert set(val).isdisjoint(forbidden), "Seed partition leakage in G3 pilot"
    assert len(val) == 5
    return val


def _check_reusable(
    rdir: Path,
    *,
    arm: str,
    seed: int,
    sim_time: int,
    expected_ckpts: Dict[str, Optional[str]],
) -> Optional[Dict[str, Any]]:
    m_path = rdir / "manifest.json"
    perf = rdir / "ns3_energy" / "AsgardPerfStream1s.csv"
    ctrl = rdir / "control"
    if not (m_path.is_file() and perf.is_file() and (ctrl / "inference_wall_ms.csv").is_file()):
        return None
    m = json.loads(m_path.read_text(encoding="utf-8"))
    if m.get("status") != "OK" or m.get("arm_id") != arm or int(m.get("seed", -1)) != seed:
        return None
    if int(m.get("sim_time_s", -1)) != sim_time:
        return None
    ck_map = m.get("checkpoint_hashes") or {}
    for k, want in expected_ckpts.items():
        if want and ck_map.get(k) != want:
            return None
    if arm == "A4" and not (ctrl / "gate_events.jsonl").is_file():
        return None
    if arm in {"A1", "A2", "A3"} and not (ctrl / "tasam_decisions.jsonl").is_file():
        return None

    truth_csv = ctrl / "ground_truth_conflicts.csv"
    return {
        "arm_id": arm,
        "seed": seed,
        "slot_id": m.get("slot_id", "cached"),
        "run_dir": str(rdir),
        "status": "OK",
        "wall_time_sec": float(m.get("wall_time_sec", 0.0)),
        "perf_csv": str(perf),
        "perf_sha256": sha256_file(perf),
        "ledger_sha256": sha256_file(ctrl / "control_ledger.jsonl") if (ctrl / "control_ledger.jsonl").is_file() else None,
        "events_sha256": sha256_file(ctrl / "cmf_events.jsonl") if (ctrl / "cmf_events.jsonl").is_file() else None,
        "gate_sha256": sha256_file(ctrl / "gate_events.jsonl") if (ctrl / "gate_events.jsonl").is_file() else None,
        "tasam_sha256": sha256_file(ctrl / "tasam_decisions.jsonl") if (ctrl / "tasam_decisions.jsonl").is_file() else None,
        "truth_sha256": sha256_file(truth_csv) if truth_csv.is_file() else None,
        "reused": True,
    }


def _find_cached(
    arm: str,
    seed: int,
    candidates: List[Path],
    sim_time: int,
    expected_ckpts: Dict[str, Optional[str]],
) -> Optional[Dict[str, Any]]:
    for cand in candidates:
        hit = _check_reusable(
            cand,
            arm=arm,
            seed=seed,
            sim_time=sim_time,
            expected_ckpts=expected_ckpts,
        )
        if hit is not None:
            return hit
    return None


def _run_wave(
    jobs: List[Tuple[str, int, Path]],
    *,
    slots: List[Any],
    sim_time: int,
    b0_by_seed: Dict[int, Path],
    models_dir: Path,
    tasam_ckpt: Path,
) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for w_start in range(0, len(jobs), 6):
        wave = jobs[w_start : w_start + 6]
        print(
            f"[G3-Pilot] Launching wave ({len(wave)} jobs): {[(a, s, d.name) for a, s, d in wave]}",
            flush=True,
        )
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(wave)) as pool:
            futs = {
                pool.submit(
                    execute_asgard_arm,
                    arm_id=arm,
                    seed=seed,
                    slot=slots[idx],
                    run_dir=rdir,
                    sim_time_s=sim_time,
                    cmf_policy="sla_first",
                    param_groups_mode="incomplete",
                    paired_b0_perf_csv=b0_by_seed.get(seed),
                    models_dir=models_dir,
                    tasam_ckpt=tasam_ckpt if arm in {"A1", "A2", "A3"} else None,
                    tasam_explore=False,
                ): (arm, seed, rdir)
                for idx, (arm, seed, rdir) in enumerate(wave)
            }
            for fut in concurrent.futures.as_completed(futs):
                res = fut.result()
                print(
                    f"[G3-Pilot] Completed {res['arm_id']} seed={res['seed']} "
                    f"({Path(res['run_dir']).name}) status={res['status']} wall={res['wall_time_sec']}s",
                    flush=True,
                )
                out.append(res)
    return out


def _summarize_kpis(
    entry: Dict[str, Any],
    *,
    b0_energy_by_seed: Dict[int, float],
    warmup_ms: int,
) -> None:
    rdir = Path(entry["run_dir"])
    perf_csv = Path(entry["perf_csv"])
    wall_csv = rdir / "control" / "inference_wall_ms.csv"
    rows = [r for r in csv.DictReader(perf_csv.open("r", encoding="utf-8")) if int(r["t_sim_ms"]) > warmup_ms]
    if not rows:
        rows = list(csv.DictReader(perf_csv.open("r", encoding="utf-8")))
    sla = float(np.mean([float(r["cam_sla_met"]) for r in rows]))
    sens = float(np.mean([float(r["sensor_delivery_ratio"]) for r in rows]))
    en = float(sum(float(r["window_energy_j"]) for r in rows))
    p95 = float(np.max([min(float(r["cam_p95_max_ms"]), 2000.0) for r in rows]))

    walls = [float(r["wall_inference_ms"]) for r in csv.DictReader(wall_csv.open("r", encoding="utf-8"))]
    seed = int(entry["seed"])
    b0_en = b0_energy_by_seed.get(seed, en)
    sav_pct = 100.0 * (b0_en - en) / max(1.0, b0_en)

    app_jsonl = rdir / "control" / "applied_actions.jsonl"
    sw_total = 0
    pp_total = 0
    n_cell_steps = 0
    if app_jsonl.is_file():
        prev_a: Dict[str, Tuple[int, int, int, int]] = {}
        prev_tx_s: Dict[str, int] = {}
        prev_slp_s: Dict[str, int] = {}
        for line in app_jsonl.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            rec = json.loads(line)
            t_ms = int(rec["t_sim_ms"])
            for cid, cinfo in rec.get("cells", {}).items():
                act = cinfo.get("action") or cinfo.get("applied_action") or {}
                slp = int(act.get("cell_sleep", 0))
                tx = 0 if slp else int(act.get("tx_power_pct", 100))
                prb = int(act.get("prb_alloc_pct", 50))
                sym = int(act.get("dl_symbols_bp", 10000))
                cur_t = (slp, tx, prb, sym)
                if cid in prev_a:
                    p_slp, p_tx, p_prb, p_sym = prev_a[cid]
                    sw = cur_t != prev_a[cid]
                    tx_d = tx - p_tx
                    tx_s = 1 if tx_d > 0 else (-1 if tx_d < 0 else 0)
                    slp_d = slp - p_slp
                    slp_s = 1 if slp_d > 0 else (-1 if slp_d < 0 else 0)
                    pp = (tx_s != 0 and prev_tx_s.get(cid, 0) != 0 and tx_s == -prev_tx_s[cid]) or (
                        slp_s != 0 and prev_slp_s.get(cid, 0) != 0 and slp_s == -prev_slp_s[cid]
                    )
                    if tx_s != 0:
                        prev_tx_s[cid] = tx_s
                    if slp_s != 0:
                        prev_slp_s[cid] = slp_s
                    if t_ms > warmup_ms:
                        n_cell_steps += 1
                        sw_total += int(sw)
                        pp_total += int(pp)
                prev_a[cid] = cur_t

    kpis: Dict[str, Any] = {
        "post_warmup_windows": len(rows),
        "cam_sla_met_rate": round(sla, 4),
        "sensor_delivery_mean": round(sens, 4),
        "post_warmup_energy_j": round(en, 2),
        "b0_energy_j": round(b0_en, 2),
        "energy_savings_pct": round(sav_pct, 2),
        "max_cam_p95_ms": round(p95, 3),
        "switch_rate": round(sw_total / max(1, n_cell_steps), 4),
        "ping_pong_rate": round(pp_total / max(1, n_cell_steps), 4),
        "inference_wall_p95_ms": round(float(np.percentile(walls, 95)), 4) if walls else 0.0,
        "inference_wall_max_ms": round(float(np.max(walls)), 4) if walls else 0.0,
    }

    arm = entry["arm_id"]
    if arm in {"A1", "A2", "A3", "A4"}:
        entry["gate_summary"] = summarize_gate_events(rdir / "control" / "gate_events.jsonl", perf_csv)
    if arm in {"A1", "A2", "A3"}:
        t_recs = [
            json.loads(l)
            for l in (rdir / "control" / "tasam_decisions.jsonl").read_text(encoding="utf-8").splitlines()
            if l.strip()
        ]
        post_t = [r for r in t_recs if int(r["t_sim_ms"]) > warmup_ms]
        kpis["gate_fallback_rate"] = round(
            float(np.mean([1.0 if (r.get("gate_fallback") or sum(r.get("mask", [])) == 0) else 0.0 for r in post_t])) if post_t else 0.0,
            4,
        )
    entry["kpis"] = kpis


def _aggregate_subset(entries: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    agg: Dict[str, Dict[str, Any]] = {}
    for arm in ARMS:
        sub = [r for r in entries if r["arm_id"] == arm and "kpis" in r]
        if not sub:
            continue
        item: Dict[str, Any] = {
            "n_seeds": len(sub),
            "cam_sla_met_rate": round(float(np.mean([r["kpis"]["cam_sla_met_rate"] for r in sub])), 4),
            "sensor_delivery_mean": round(float(np.mean([r["kpis"]["sensor_delivery_mean"] for r in sub])), 4),
            "post_warmup_energy_j": round(float(np.mean([r["kpis"]["post_warmup_energy_j"] for r in sub])), 2),
            "energy_savings_pct": round(float(np.mean([r["kpis"]["energy_savings_pct"] for r in sub])), 2),
            "max_cam_p95_ms": round(float(np.max([r["kpis"]["max_cam_p95_ms"] for r in sub])), 3),
            "switch_rate": round(float(np.mean([r["kpis"]["switch_rate"] for r in sub])), 4),
            "ping_pong_rate": round(float(np.mean([r["kpis"]["ping_pong_rate"] for r in sub])), 4),
            "inference_wall_p95_ms": round(float(np.max([r["kpis"]["inference_wall_p95_ms"] for r in sub])), 4),
        }
        if any("gate_fallback_rate" in r["kpis"] for r in sub):
            item["gate_fallback_rate"] = round(float(np.mean([r["kpis"]["gate_fallback_rate"] for r in sub])), 4)
        if any("gate_summary" in r for r in sub):
            item["mean_gate_block_rate"] = round(
                float(np.mean([r["gate_summary"]["block_rate"] for r in sub])), 4
            )
            item["mean_steps_with_fallback"] = round(
                float(np.mean([r["gate_summary"]["steps_with_fail_closed_fallback"] for r in sub])), 1
            )
        agg[arm] = item
    return agg


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--sim-time", type=int, default=120)
    ap.add_argument("--out-dir", type=Path, default=ROOT / "runs" / "g3_pilot")
    ap.add_argument("--sel-dir", type=Path, default=ROOT / "runs" / "g3_selection")
    ap.add_argument("--models-dir", type=Path, default=ROOT / "models")
    ap.add_argument("--no-legacy-cache", action="store_true")
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()

    out_root = args.out_dir.resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    models_dir = args.models_dir.resolve()
    cal_g2 = json.loads((models_dir / "g2_calibration.json").read_text(encoding="utf-8"))
    cal_g3 = json.loads((models_dir / "g3_calibration.json").read_text(encoding="utf-8"))
    tasam_ckpt = Path(cal_g3["selected_checkpoint"])
    sel_lbl = cal_g3["selected_label"]
    expected_ckpts = {
        "armd_graphsage": cal_g2.get("armd_ckpt_sha256"),
        "shadow_predictor": cal_g2.get("shadow_ckpt_sha256"),
        "tasam": cal_g3.get("tasam_ckpt_sha256"),
    }

    val_5 = _load_val_5()
    slots = load_asgard_slots()
    g2_val_dir = ROOT / "runs" / "g2_val_calibration"
    g2_valn_dir = ROOT / "runs" / "g2_validation"
    g3_v1_dir = ROOT / "runs" / "g3_pilot"
    g3_sel_dir = args.sel_dir.resolve()

    # Phase 1: B0 across val[:5] so all arms have paired B0 baseline
    b0_entries: List[Dict[str, Any]] = []
    b0_jobs: List[Tuple[str, int, Path]] = []
    for s in val_5:
        cands_b0 = [out_root / f"B0_seed{s}"]
        if not args.no_legacy_cache:
            cands_b0.extend([g2_val_dir / f"B0_seed{s}", g3_v1_dir / f"B0_seed{s}"])
        hit = (
            None
            if args.force
            else _find_cached(
                "B0",
                s,
                cands_b0,
                args.sim_time,
                {},
            )
        )
        if hit is not None:
            print(f"[G3-Pilot] Reusing B0 seed={s} ({hit['run_dir']})", flush=True)
            b0_entries.append(hit)
        else:
            b0_jobs.append(("B0", s, out_root / f"B0_seed{s}"))

    if b0_jobs:
        b0_entries.extend(
            _run_wave(
                b0_jobs,
                slots=slots,
                sim_time=args.sim_time,
                b0_by_seed={},
                models_dir=models_dir,
                tasam_ckpt=tasam_ckpt,
            )
        )

    if not all(r["status"] == "OK" for r in b0_entries):
        raise RuntimeError("B0 baseline run failed in G3 pilot")

    b0_by_seed = {int(r["seed"]): Path(r["perf_csv"]) for r in b0_entries}

    # Phase 2: remaining 6 arms x 5 seeds + 2 extra A3 determinism reps on val[0]
    other_entries: List[Dict[str, Any]] = []
    other_jobs: List[Tuple[str, int, Path]] = []
    for arm in [a for a in ARMS if a != "B0"]:
        ck_req: Dict[str, Optional[str]] = {}
        if arm in {"A4", "A2", "A3"}:
            ck_req["armd_graphsage"] = expected_ckpts["armd_graphsage"]
        if arm in {"A4", "A1", "A2", "A3"}:
            ck_req["shadow_predictor"] = expected_ckpts["shadow_predictor"]
        if arm in {"A1", "A2", "A3"}:
            ck_req["tasam"] = expected_ckpts["tasam"]

        for s in val_5:
            cands = [out_root / f"{arm}_seed{s}"]
            if not args.no_legacy_cache:
                if arm == "B1":
                    cands.extend([g2_val_dir / f"B1_seed{s}", g3_v1_dir / f"B1_seed{s}"])
                elif arm in {"B3", "A4"}:
                    cands.extend([g2_valn_dir / f"{arm}_seed{s}", g3_v1_dir / f"{arm}_seed{s}"])
            if arm == "A3":
                cands.append(g3_sel_dir / f"{sel_lbl}_seed{s}")
            hit = (
                None
                if args.force
                else _find_cached(arm, s, cands, args.sim_time, ck_req)
            )
            if hit is not None:
                print(f"[G3-Pilot] Reusing {arm} seed={s} ({hit['run_dir']})", flush=True)
                other_entries.append(hit)
            else:
                other_jobs.append((arm, s, out_root / f"{arm}_seed{s}"))

    for rep in range(2):
        rdir = out_root / f"A3_det_rep{rep}"
        ck_req_a3 = {
            "armd_graphsage": expected_ckpts["armd_graphsage"],
            "shadow_predictor": expected_ckpts["shadow_predictor"],
            "tasam": expected_ckpts["tasam"],
        }
        hit = None if args.force else _find_cached("A3", val_5[0], [rdir], args.sim_time, ck_req_a3)
        if hit is not None:
            print(f"[G3-Pilot] Reusing A3_det_rep{rep}", flush=True)
            other_entries.append(hit)
        else:
            other_jobs.append(("A3", val_5[0], rdir))

    if other_jobs:
        other_entries.extend(
            _run_wave(
                other_jobs,
                slots=slots,
                sim_time=args.sim_time,
                b0_by_seed=b0_by_seed,
                models_dir=models_dir,
                tasam_ckpt=tasam_ckpt,
            )
        )

    all_entries = b0_entries + other_entries
    all_ok = all(r["status"] == "OK" for r in all_entries)

    warmup_ms = 18000 if args.sim_time >= 100 else 4500
    b0_energy_by_seed: Dict[int, float] = {}
    for r in b0_entries:
        rows = [
            row
            for row in csv.DictReader(Path(r["perf_csv"]).open("r", encoding="utf-8"))
            if int(row["t_sim_ms"]) > warmup_ms
        ]
        b0_energy_by_seed[int(r["seed"])] = float(sum(float(row["window_energy_j"]) for row in rows))

    for r in all_entries:
        if r["status"] == "OK":
            _summarize_kpis(r, b0_energy_by_seed=b0_energy_by_seed, warmup_ms=warmup_ms)

    # Re-partition main 7x5 matrix vs determinism reps
    det_reps = [r for r in other_entries if "A3_det_rep" in Path(r["run_dir"]).name]
    main_entries = [r for r in all_entries if "A3_det_rep" not in Path(r["run_dir"]).name]
    a3_val0 = next(r for r in main_entries if r["arm_id"] == "A3" and int(r["seed"]) == val_5[0])
    det_group = [a3_val0, *det_reps]

    det_perf = len({r.get("perf_sha256") for r in det_group}) == 1
    det_ledger = len({r.get("ledger_sha256") for r in det_group}) == 1
    det_events = len({r.get("events_sha256") for r in det_group}) == 1
    det_gate = len({r.get("gate_sha256") for r in det_group}) == 1
    det_tasam = len({r.get("tasam_sha256") for r in det_group}) == 1
    det_ok = det_perf and det_ledger and det_events and det_gate and det_tasam and len(det_group) == 3

    def _boot_ci(vals: List[float]) -> Dict[str, float]:
        rng = np.random.default_rng(2026)
        arr = np.asarray(vals, dtype=np.float64)
        idx = rng.integers(0, len(arr), size=(10000, len(arr)))
        means = arr[idx].mean(axis=1)
        return {
            "mean": round(float(arr.mean()), 4),
            "ci95_low": round(float(np.percentile(means, 2.5)), 4),
            "ci95_high": round(float(np.percentile(means, 97.5)), 4),
        }

    a3_by_s = {int(r["seed"]): r["kpis"] for r in main_entries if r["arm_id"] == "A3"}
    a4_by_s = {int(r["seed"]): r["kpis"] for r in main_entries if r["arm_id"] == "A4"}
    d_sav = [a3_by_s[s]["energy_savings_pct"] - a4_by_s[s]["energy_savings_pct"] for s in val_5]
    d_en = [a3_by_s[s]["post_warmup_energy_j"] - a4_by_s[s]["post_warmup_energy_j"] for s in val_5]
    d_pp = [a3_by_s[s]["ping_pong_rate"] - a4_by_s[s]["ping_pong_rate"] for s in val_5]
    ci_sav = _boot_ci(d_sav)
    ci_en = _boot_ci(d_en)
    ci_pp = _boot_ci(d_pp)
    a3_beats_a4 = ci_sav["mean"] > 0.0 and ci_sav["ci95_low"] > -0.5

    cal_set = set(val_5[:3])
    fresh_set = set(val_5[3:])
    summary = {
        "schema": "asgard.g3_pilot.v3",
        "sim_time_s": args.sim_time,
        "val_seeds": val_5,
        "selected_tasam_label": sel_lbl,
        "selected_tasam_sha256": cal_g3["tasam_ckpt_sha256"],
        "total_runs": len(all_entries),
        "all_ok": all_ok,
        "a3_determinism_3x": {
            "ok": det_ok,
            "perf_ok": det_perf,
            "ledger_ok": det_ledger,
            "events_ok": det_events,
            "gate_ok": det_gate,
            "tasam_ok": det_tasam,
        },
        "a3_vs_a4_bootstrap_ci95": {
            "delta_energy_savings_pct_a3_minus_a4": ci_sav,
            "delta_energy_j_a3_minus_a4": ci_en,
            "delta_ping_pong_rate_a3_minus_a4": ci_pp,
            "decision_recommendation": "keep_A3_tasam_primary" if a3_beats_a4 else "adopt_A4_argmin_primary_A3_ablation",
        },
        "aggregate_all_5": _aggregate_subset(main_entries),
        "aggregate_val_0_2": _aggregate_subset([r for r in main_entries if int(r["seed"]) in cal_set]),
        "aggregate_val_3_4_fresh": _aggregate_subset([r for r in main_entries if int(r["seed"]) in fresh_set]),
        "runs": all_entries,
    }
    summary_path = out_root / "g3_pilot_summary.json"
    summary_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(f"[G3-Pilot] Saved {summary_path} | all_ok={all_ok} det_ok={det_ok}", flush=True)
    return 0 if (all_ok and det_ok) else 2


if __name__ == "__main__":
    raise SystemExit(main())
