#!/usr/bin/env python3
"""Gate G0 parallel benchmark suite for ASGARD (uses ONLY reserve seeds).

Runs 4 clean waves (default --bench-sim-time=30s using asgard_3phase_bench_30s):
  Wave 1 (S=6 parallel): 3 distinct reserve seeds (slots 0..2) + 3x reserve[0] (slots 3..5)
                         -> validates CRN distinctness, 3x determinism, and S=6 scaling/RAM.
  Wave 2 (S=1 solo):     reserve[0] on slot-0 -> solo t_run, RSS, SLA, cross-check determinism.
  Wave 3 (S=4 parallel): reserve[0..3] on slots 0..3 -> S=4 scaling/RAM.
  Wave 4 (S=1 ped=8):    reserve[0] with --pedestrians=8 -> stability, overhead %, HO/ping-pong.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import csv
import json
import shutil
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from asgard_manifest import (
    AsgardSlot,
    cleanup_socket_dir,
    load_asgard_slots,
    prepare_isolated_run_env,
    sha256_file,
    write_manifest,
)

DEFAULT_BINARY = (
    ROOT
    / "ns-O-RAN-flexric/mmwave-LENA-oran/build-v10-release/scratch"
    / "ns3.42-Energy_saving_with_cell_utilization_scenario-optimized"
)
SEEDS_PATH = ROOT / "config" / "asgard_seeds.json"

# Empirical 60s single-instance anchor recorded on reserve seed 208236 before fast wave execution.
ANCHOR_60S_MEASUREMENT = {
    "seed": 208236,
    "sim_time_s": 60,
    "wall_time_sec": 826.6523,
    "rtf": 0.0726,
    "peak_rss_mib": 110.23,
    "status": "OK",
}


def _read_proc_rss_mib(pids: List[int]) -> float:
    total_kb = 0
    for pid in pids:
        status_path = Path(f"/proc/{pid}/status")
        try:
            for line in status_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                if line.startswith("VmRSS:"):
                    parts = line.split()
                    if len(parts) >= 2 and parts[1].isdigit():
                        total_kb += int(parts[1])
                    break
        except OSError:
            continue
    return total_kb / 1024.0


def _analyze_perf_stream(perf_csv: Path, sim_time_s: int) -> Dict[str, Any]:
    rows = list(csv.DictReader(perf_csv.open("r", encoding="utf-8")))
    timestamps = [int(r["t_sim_ms"]) for r in rows]
    expected_ts = [1000 * sec for sec in range(1, sim_time_s + 1)]
    exact_1s = timestamps == expected_ts

    by_phase: Dict[str, List[dict]] = {}
    for row in rows:
        by_phase.setdefault(row["phase"], []).append(row)

    phase_stats: Dict[str, Any] = {}
    for phase, p_rows in by_phase.items():
        thr_mins = [float(r["cam_thr_min_mbps"]) for r in p_rows]
        p95_maxs = [float(r["cam_p95_max_ms"]) for r in p_rows]
        sla_ok = [int(r["cam_sla_met"]) for r in p_rows]
        sens_tx = sum(int(r["sensor_tx_pkts"]) for r in p_rows)
        sens_rx = sum(int(r["sensor_rx_pkts"]) for r in p_rows)
        sens_deliv = (sens_rx / sens_tx) if sens_tx > 0 else 1.0
        power_w = [float(r["window_power_w"]) for r in p_rows]
        phase_stats[phase] = {
            "windows": len(p_rows),
            "cam_thr_min_mean_mbps": round(statistics.mean(thr_mins), 3),
            "cam_thr_min_p05_mbps": round(sorted(thr_mins)[max(0, int(0.05 * len(thr_mins)) - 1)], 3),
            "cam_p95_max_mean_ms": round(statistics.mean(p95_maxs), 3),
            "cam_p95_max_worst_ms": round(max(p95_maxs), 3),
            "cam_sla_pass_rate": round(sum(sla_ok) / len(sla_ok), 4),
            "sensor_tx_pkts": sens_tx,
            "sensor_rx_pkts": sens_rx,
            "sensor_delivery_ratio": round(sens_deliv, 4),
            "mean_power_w": round(statistics.mean(power_w), 3),
        }

    return {
        "row_count": len(rows),
        "exact_1s_grid": exact_1s,
        "total_energy_j": round(float(rows[-1]["cum_energy_j"]), 3) if rows else 0.0,
        "phases": phase_stats,
    }


def _analyze_handovers(ho_csv: Path, ping_pong_window_s: float = 5.0) -> Dict[str, int]:
    if not ho_csv.is_file():
        return {"total_handovers": 0, "ping_pong_handovers": 0}
    rows = list(csv.DictReader(ho_csv.open("r", encoding="utf-8")))
    last_by_imsi: Dict[str, tuple[float, str, str]] = {}
    ping_pong = 0
    for row in rows:
        t_s = float(row["TimeSeconds"])
        imsi = row["Imsi"]
        src = row["SourceCellId"]
        dst = row["TargetCellId"]
        prev = last_by_imsi.get(imsi)
        if prev is not None:
            prev_t, prev_src, prev_dst = prev
            if (t_s - prev_t) <= ping_pong_window_s and dst == prev_src and src == prev_dst:
                ping_pong += 1
        last_by_imsi[imsi] = (t_s, src, dst)
    return {"total_handovers": len(rows), "ping_pong_handovers": ping_pong}


def _profile_for_sim_time(sim_time_s: int) -> str:
    if sim_time_s >= 500:
        return "asgard_3phase_600s"
    if sim_time_s >= 250:
        return "asgard_3phase_300s"
    return "asgard_3phase_bench_30s"


def run_single_ns3(
    run_dir: Path,
    slot: AsgardSlot,
    seed: int,
    sim_time_s: int,
    pedestrians: int = 0,
    binary: Path = DEFAULT_BINARY,
    active_pids: List[int] | None = None,
    pid_lock: threading.Lock | None = None,
) -> Dict[str, Any]:
    run_dir.mkdir(parents=True, exist_ok=True)
    env = prepare_isolated_run_env(run_dir, slot)
    work_dir = Path(env["ASGARD_WORK_DIR"])
    energy_dir = Path(env["GREENRAN_NS3_ENERGY_OUTPUT_DIR"])
    profile = _profile_for_sim_time(sim_time_s)

    cmd = [
        str(binary),
        "--e2TermIp=127.0.0.1",
        f"--e2TermPort={slot.e2_term_port}",
        f"--e2LocalPort={slot.e2_local_port}",
        "--e2lteEnabled=false",
        "--e2nrEnabled=false",
        "--e2ControlEnabled=false",
        "--enableE2FileLogging=false",
        f"--simTime={sim_time_s}",
        f"--seed={seed}",
        "--mmWaveEnbNodes=3",
        "--activeCells=3",
        "--vehicles=0",
        f"--pedestrians={pedestrians}",
        f"--ranPressureProfile={profile}",
        "--energySamplePeriodMs=1000",
        "--enableTraces=true",
        "--nativeAggregatedEvidence=true",
        "--enableEnergyCsvDump=1",
        f"--energyOutputDir={energy_dir}",
    ]

    log_path = run_dir / "ns3.log"
    started = time.monotonic()
    rc = -1
    proc_peak_rss_mib = 0.0
    try:
        with log_path.open("w", encoding="utf-8") as log_f:
            proc = subprocess.Popen(
                cmd,
                cwd=work_dir,
                env=env,
                stdout=log_f,
                stderr=subprocess.STDOUT,
            )
            if active_pids is not None and pid_lock is not None:
                with pid_lock:
                    active_pids.append(proc.pid)
            while proc.poll() is None:
                rss = _read_proc_rss_mib([proc.pid])
                if rss > proc_peak_rss_mib:
                    proc_peak_rss_mib = rss
                time.sleep(0.25)
            rc = int(proc.returncode)
            if active_pids is not None and pid_lock is not None:
                with pid_lock:
                    if proc.pid in active_pids:
                        active_pids.remove(proc.pid)
    finally:
        cleanup_socket_dir(env)

    wall = time.monotonic() - started
    log_text = log_path.read_text(encoding="utf-8", errors="ignore") if log_path.is_file() else ""
    has_ns_assert = (
        ("assert failed" in log_text.lower())
        or ("sigabrt" in log_text.lower())
        or ("ns_fatal" in log_text.lower())
    )

    perf_csv = energy_dir / "AsgardPerfStream1s.csv"
    energy_cells = [energy_dir / f"energyfilecell{c}.csv" for c in (2, 3, 4)]
    valid_outputs = rc == 0 and not has_ns_assert and perf_csv.is_file() and all(p.is_file() for p in energy_cells)

    perf_summary = _analyze_perf_stream(perf_csv, sim_time_s) if perf_csv.is_file() else {}
    energy_rows = {
        p.name: sum(1 for _ in p.open("r", encoding="utf-8")) - 1
        for p in energy_cells
        if p.is_file()
    }
    ho_summary = _analyze_handovers(energy_dir / "ArticleKpiHandoverTrace.csv")
    status = (
        "OK"
        if (
            valid_outputs
            and perf_summary.get("exact_1s_grid")
            and all(v == sim_time_s for v in energy_rows.values())
        )
        else "FAILED"
    )
    manifest = write_manifest(
        run_dir / "manifest.json",
        arm_id="B0_G0_BENCH",
        seed=seed,
        status=status,
        error_code=rc if status == "OK" or rc != 0 else 99,
        wall_time_sec=wall,
        extra={
            "slot_id": slot.slot_id,
            "sim_time_s": sim_time_s,
            "profile": profile,
            "pedestrians": pedestrians,
            "vehicles": 0,
            "peak_rss_mib": round(proc_peak_rss_mib, 2),
        },
    )

    return {
        "run_dir": str(run_dir),
        "slot_id": slot.slot_id,
        "seed": seed,
        "sim_time_s": sim_time_s,
        "profile": profile,
        "pedestrians": pedestrians,
        "status": manifest["status"],
        "return_code": rc,
        "has_ns_assert": has_ns_assert,
        "wall_time_sec": round(wall, 3),
        "rtf": round(sim_time_s / max(wall, 1e-6), 4),
        "peak_rss_mib": round(proc_peak_rss_mib, 2),
        "perf_sha256": sha256_file(perf_csv) if perf_csv.is_file() else None,
        "energy_sha256": {p.name: sha256_file(p) for p in energy_cells if p.is_file()},
        "energy_row_counts": energy_rows,
        "perf_summary": perf_summary,
        "handover_summary": ho_summary,
    }


def run_wave(
    out_root: Path,
    label: str,
    jobs: List[tuple[AsgardSlot, int, int, int]],
    binary: Path,
) -> Dict[str, Any]:
    active_pids: List[int] = []
    pid_lock = threading.Lock()
    stop_monitor = threading.Event()
    peak_agg_rss = [0.0]

    def _monitor() -> None:
        while not stop_monitor.is_set():
            with pid_lock:
                pids = list(active_pids)
            if pids:
                rss = _read_proc_rss_mib(pids)
                if rss > peak_agg_rss[0]:
                    peak_agg_rss[0] = rss
            time.sleep(0.25)

    mon = threading.Thread(target=_monitor, daemon=True)
    mon.start()
    batch_start = time.monotonic()
    results_by_idx: Dict[int, Dict[str, Any]] = {}
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(jobs)) as pool:
            fut_to_idx = {
                pool.submit(
                    run_single_ns3,
                    out_root / label / f"j{idx}_{slot.slot_id}_seed{seed}_ped{ped}",
                    slot,
                    seed,
                    sim_s,
                    ped,
                    binary,
                    active_pids,
                    pid_lock,
                ): idx
                for idx, (slot, seed, sim_s, ped) in enumerate(jobs)
            }
            for fut in concurrent.futures.as_completed(fut_to_idx):
                idx = fut_to_idx[fut]
                results_by_idx[idx] = fut.result()
    finally:
        stop_monitor.set()
        mon.join(timeout=2.0)

    batch_wall = time.monotonic() - batch_start
    results = [results_by_idx[i] for i in range(len(jobs))]
    return {
        "label": label,
        "concurrency": len(jobs),
        "sim_time_s": jobs[0][2],
        "batch_wall_sec": round(batch_wall, 3),
        "mean_instance_t_run_sec": round(statistics.mean(r["wall_time_sec"] for r in results), 3),
        "max_instance_t_run_sec": round(max(r["wall_time_sec"] for r in results), 3),
        "mean_rtf": round(statistics.mean(r["rtf"] for r in results), 4),
        "peak_aggregate_rss_mib": round(peak_agg_rss[0], 2),
        "all_ok": all(r["status"] == "OK" for r in results),
        "instances": results,
    }


def _project_durations(wave: Dict[str, Any], sim_s: int) -> Dict[str, Any]:
    mean_t = float(wave["mean_instance_t_run_sec"])
    batch_wall = float(wave["batch_wall_sec"])
    conc = int(wave["concurrency"])
    scale_300 = 300.0 / float(sim_s)
    scale_600 = 600.0 / float(sim_s)
    t300_batch_min = (batch_wall * scale_300) / 60.0
    t600_batch_min = (batch_wall * scale_600) / 60.0
    # 7 arms * 70 seeds = 490 runs (conservative full grid); core paper grid (train/val/test without S0/reserve) ~250-400 runs
    amortized_300_h_per_490 = ((batch_wall * scale_300) / conc) * 490.0 / 3600.0
    amortized_600_h_per_490 = ((batch_wall * scale_600) / conc) * 490.0 / 3600.0
    return {
        "concurrency": conc,
        "measured_sim_time_s": sim_s,
        "measured_batch_wall_sec": batch_wall,
        "measured_mean_t_run_sec": mean_t,
        "measured_peak_rss_mib": wave["peak_aggregate_rss_mib"],
        "projected_300s_batch_min": round(t300_batch_min, 1),
        "projected_600s_batch_min": round(t600_batch_min, 1),
        "projected_490runs_300s_hours": round(amortized_300_h_per_490, 1),
        "projected_490runs_600s_hours": round(amortized_600_h_per_490, 1),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=ROOT / "runs" / "g0_benchmark")
    parser.add_argument("--binary", type=Path, default=DEFAULT_BINARY)
    parser.add_argument("--bench-sim-time", type=int, default=30)
    args = parser.parse_args()

    seeds_payload = json.loads(SEEDS_PATH.read_text(encoding="utf-8"))
    reserve_seeds: List[int] = [int(s) for s in seeds_payload["partitions"]["reserve"]]
    assert len(reserve_seeds) >= 6
    slots = load_asgard_slots()
    for slot in slots:
        slot.validate(check_free=True)

    out_root = args.out_dir.resolve()
    if out_root.exists():
        shutil.rmtree(out_root)
    out_root.mkdir(parents=True, exist_ok=True)
    sim_s = int(args.bench_sim_time)

    summary: Dict[str, Any] = {
        "schema": "asgard.g0_benchmark.v2",
        "bench_sim_time_s": sim_s,
        "reserve_seeds_used": reserve_seeds[:4],
        "empirical_60s_anchor": ANCHOR_60S_MEASUREMENT,
    }

    # Wave 1: S=6 parallel (slots 0..2 distinct seeds; slots 3..5 repeat reserve[0] 3x)
    print(f"[G0] Wave 1: S=6 parallel ({sim_s}s) - CRN + 3x determinism + S=6 scaling...", flush=True)
    wave1 = run_wave(
        out_root,
        "wave1_S6",
        [
            (slots[0], reserve_seeds[0], sim_s, 0),
            (slots[1], reserve_seeds[1], sim_s, 0),
            (slots[2], reserve_seeds[2], sim_s, 0),
            (slots[3], reserve_seeds[0], sim_s, 0),
            (slots[4], reserve_seeds[0], sim_s, 0),
            (slots[5], reserve_seeds[0], sim_s, 0),
        ],
        args.binary,
    )
    print(f"[G0] Wave 1 done: wall={wave1['batch_wall_sec']}s rss={wave1['peak_aggregate_rss_mib']} MiB all_ok={wave1['all_ok']}", flush=True)

    # Wave 2: S=1 solo
    print(f"[G0] Wave 2: S=1 solo ({sim_s}s)...", flush=True)
    wave2 = run_wave(out_root, "wave2_S1", [(slots[0], reserve_seeds[0], sim_s, 0)], args.binary)
    print(f"[G0] Wave 2 done: wall={wave2['batch_wall_sec']}s rss={wave2['peak_aggregate_rss_mib']} MiB all_ok={wave2['all_ok']}", flush=True)

    # Wave 3: S=4 parallel
    print(f"[G0] Wave 3: S=4 parallel ({sim_s}s)...", flush=True)
    wave3 = run_wave(
        out_root,
        "wave3_S4",
        [(slots[i], reserve_seeds[i], sim_s, 0) for i in range(4)],
        args.binary,
    )
    print(f"[G0] Wave 3 done: wall={wave3['batch_wall_sec']}s rss={wave3['peak_aggregate_rss_mib']} MiB all_ok={wave3['all_ok']}", flush=True)

    # Wave 4: S=1 pedestrians=8
    print(f"[G0] Wave 4: S=1 --pedestrians=8 ({sim_s}s)...", flush=True)
    wave4 = run_wave(out_root, "wave4_ped8", [(slots[0], reserve_seeds[0], sim_s, 8)], args.binary)
    print(f"[G0] Wave 4 done: wall={wave4['batch_wall_sec']}s rss={wave4['peak_aggregate_rss_mib']} MiB all_ok={wave4['all_ok']}", flush=True)

    # Check A verification (3 distinct reserve seeds vs 3+1 deterministic reps of reserve[0])
    distinct_inst = wave1["instances"][:3]
    det_inst = wave1["instances"][3:6] + wave2["instances"]
    distinct_perf_hashes = [r["perf_sha256"] for r in distinct_inst]
    det_perf_hashes = [r["perf_sha256"] for r in det_inst]
    det_energy_hashes = [json.dumps(r["energy_sha256"], sort_keys=True) for r in det_inst]

    summary["check_a_crn_determinism"] = {
        "distinct_seeds_ok": all(r["status"] == "OK" for r in distinct_inst) and len(set(distinct_perf_hashes)) == 3,
        "distinct_perf_sha256": distinct_perf_hashes,
        "determinism_4x_across_slots_and_solo_ok": (
            all(r["status"] == "OK" for r in det_inst)
            and len(set(det_perf_hashes)) == 1
            and len(set(det_energy_hashes)) == 1
        ),
        "det_perf_sha256": det_perf_hashes,
    }

    summary["check_b_parallel_benchmarks"] = {
        "S1": wave2,
        "S4": wave3,
        "S6": wave1,
        "projections": {
            "S1": _project_durations(wave2, sim_s),
            "S4": _project_durations(wave3, sim_s),
            "S6": _project_durations(wave1, sim_s),
        },
    }

    ped0 = wave2["instances"][0]
    ped8 = wave4["instances"][0]
    overhead_pct = ((ped8["wall_time_sec"] - ped0["wall_time_sec"]) / max(ped0["wall_time_sec"], 1e-6)) * 100.0
    summary["check_c_pedestrians"] = {
        "ped0": ped0,
        "ped8": ped8,
        "wall_overhead_pct": round(overhead_pct, 2),
        "stable_no_assert": bool(ped8["status"] == "OK" and not ped8["has_ns_assert"]),
        "recommended_keep_disabled": bool((not ped8["has_ns_assert"]) is False or overhead_pct > 15.0),
    }

    summary_path = out_root / "g0_benchmark_summary.json"
    summary_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(f"[G0] Saved benchmark summary to {summary_path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
