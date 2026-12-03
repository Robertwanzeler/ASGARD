#!/usr/bin/env python3
"""Run a single isolated ASGARD arm (B0, B1, B3) on ns-3.42 with manifest & truth labeling."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from asgard_gateway import AsgardControlGateway
from asgard_manifest import (
    AsgardSlot,
    cleanup_socket_dir,
    load_asgard_slots,
    prepare_isolated_run_env,
    sha256_file,
    write_manifest,
)
from asgard_truth_labeler import compute_detection_metrics, label_ground_truth

DEFAULT_BINARY = (
    ROOT
    / "ns-O-RAN-flexric/mmwave-LENA-oran/build-v10-release/scratch"
    / "ns3.42-Energy_saving_with_cell_utilization_scenario-optimized"
)


def _profile_for_sim_time(sim_time_s: int) -> str:
    if sim_time_s >= 500:
        return "asgard_3phase_600s"
    if sim_time_s >= 250:
        return "asgard_3phase_300s"
    if sim_time_s >= 100:
        return "asgard_3phase_120s"
    return "asgard_3phase_bench_30s"


def execute_asgard_arm(
    *,
    arm_id: str,
    seed: int,
    slot: AsgardSlot,
    run_dir: Path,
    sim_time_s: int = 300,
    cmf_policy: str = "sla_first",
    param_groups_mode: str = "incomplete",
    paired_b0_perf_csv: Optional[Path] = None,
    control_delay_ms: int = 0,
    models_dir: Optional[Path] = None,
    tasam_ckpt: Optional[Path] = None,
    tasam_explore: bool = False,
    tasam_round_seed: int = 0,
    binary: Path = DEFAULT_BINARY,
) -> Dict[str, Any]:
    run_dir = run_dir.resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    slot.validate(check_free=True)
    env = prepare_isolated_run_env(run_dir, slot)
    work_dir = Path(env["ASGARD_WORK_DIR"])
    energy_dir = Path(env["GREENRAN_NS3_ENERGY_OUTPUT_DIR"])
    ctrl_dir = run_dir / "control"
    sock_path = Path(env["GREENRAN_SOCKET_DIR"]) / "asgard_ctrl.sock"
    profile = _profile_for_sim_time(sim_time_s)
    resolved_models_dir = (models_dir or (ROOT / "models")).resolve()

    gateway = AsgardControlGateway(
        arm_id=arm_id,
        socket_path=sock_path,
        output_dir=ctrl_dir,
        seed=seed,
        cmf_policy=cmf_policy,
        param_groups_mode=param_groups_mode,
        paired_b0_perf_csv=paired_b0_perf_csv,
        models_dir=resolved_models_dir,
        tasam_ckpt=tasam_ckpt,
        tasam_explore_sigma=(1.0 if tasam_explore else None),
        tasam_round_seed=tasam_round_seed,
        modeled_delay_ms=float(control_delay_ms),
    )
    gateway.start()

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
        "--pedestrians=0",
        f"--ranPressureProfile={profile}",
        "--energySamplePeriodMs=1000",
        "--enableTraces=true",
        "--nativeAggregatedEvidence=true",
        "--enableEnergyCsvDump=1",
        f"--energyOutputDir={energy_dir}",
        f"--asgardControlSocket={sock_path}",
        f"--controlDelayMs={control_delay_ms}",
    ]

    started = time.monotonic()
    rc = -1
    log_path = run_dir / "ns3.log"
    try:
        with log_path.open("w", encoding="utf-8") as log_f:
            proc = subprocess.run(
                cmd,
                cwd=work_dir,
                env=env,
                stdout=log_f,
                stderr=subprocess.STDOUT,
                check=False,
            )
            rc = int(proc.returncode)
    finally:
        gateway.stop()
        cleanup_socket_dir(env)

    wall = time.monotonic() - started
    perf_csv = energy_dir / "AsgardPerfStream1s.csv"
    truth_csv = ctrl_dir / "ground_truth_conflicts.csv"
    truth_summary: Dict[str, Any] = {}
    cmf_metrics: Dict[str, Any] = {}

    if rc == 0 and gateway.error is None and perf_csv.is_file() and arm_id.upper() not in {"B0", "G2_INTERVENTION"}:
        truth_summary = label_ground_truth(
            proposed_jsonl=gateway.proposed_path,
            perf_csv=perf_csv,
            out_csv=truth_csv,
            baseline_perf_csv=paired_b0_perf_csv,
        )
        if arm_id.upper() in {"B3", "A4", "A1", "A2", "A3"}:
            cmf_metrics = compute_detection_metrics(truth_csv, gateway.events_path)

    checkpoints_used: Optional[Dict[str, Path]] = None
    if arm_id.upper() in {"A4", "A1", "A2", "A3"}:
        checkpoints_used = {
            "armd_graphsage": resolved_models_dir / "armd_graphsage.pt",
            "shadow_predictor": resolved_models_dir / "shadow_predictor.pt",
            "g2_calibration": resolved_models_dir / "g2_calibration.json",
        }
        if tasam_ckpt is not None:
            checkpoints_used["tasam"] = Path(tasam_ckpt)

    status = "OK" if (rc == 0 and gateway.error is None and perf_csv.is_file()) else "FAILED"
    manifest = write_manifest(
        run_dir / "manifest.json",
        arm_id=arm_id.upper(),
        seed=seed,
        checkpoints=checkpoints_used,
        status=status,
        error_code=rc if rc != 0 else (99 if gateway.error is not None else 0),
        wall_time_sec=wall,
        extra={
            "slot_id": slot.slot_id,
            "sim_time_s": sim_time_s,
            "profile": profile,
            "cmf_policy": cmf_policy if arm_id.upper() in {"B3", "A4", "A1", "A2", "A3"} else None,
            "param_groups_mode": param_groups_mode if arm_id.upper() in {"B3", "A4", "A1", "A2", "A3"} else None,
            "control_delay_ms": control_delay_ms,
        },
    )

    return {
        "arm_id": arm_id.upper(),
        "seed": seed,
        "slot_id": slot.slot_id,
        "run_dir": str(run_dir),
        "status": manifest["status"],
        "wall_time_sec": round(wall, 3),
        "perf_csv": str(perf_csv),
        "perf_sha256": sha256_file(perf_csv) if perf_csv.is_file() else None,
        "ledger_sha256": sha256_file(gateway.ledger_path) if gateway.ledger_path.is_file() else None,
        "events_sha256": sha256_file(gateway.events_path) if gateway.events_path.is_file() else None,
        "gate_sha256": sha256_file(gateway.gate_events_path) if gateway.gate_events_path.is_file() else None,
        "tasam_sha256": sha256_file(gateway.tasam_path) if gateway.tasam_path.is_file() else None,
        "truth_sha256": sha256_file(truth_csv) if truth_csv.is_file() else None,
        "truth_summary": truth_summary,
        "cmf_metrics": cmf_metrics,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arm", required=True, choices=["B0", "B1", "B3", "G2_INTERVENTION", "A1", "A2", "A3", "A4"])
    parser.add_argument("--tasam-ckpt", type=Path, default=None)
    parser.add_argument("--tasam-explore", action="store_true")
    parser.add_argument("--tasam-round-seed", type=int, default=0)
    parser.add_argument("--seed", required=True, type=int)
    parser.add_argument("--slot-index", type=int, default=0)
    parser.add_argument("--sim-time", type=int, default=300)
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--cmf-policy", default="sla_first", choices=["sla_first", "energy_first"])
    parser.add_argument("--param-groups", default="incomplete", choices=["complete", "incomplete"])
    parser.add_argument("--paired-b0-perf", type=Path, default=None)
    parser.add_argument("--control-delay-ms", type=int, default=0)
    parser.add_argument("--models-dir", type=Path, default=None)
    args = parser.parse_args()

    slots = load_asgard_slots()
    result = execute_asgard_arm(
        arm_id=args.arm,
        seed=args.seed,
        slot=slots[args.slot_index],
        run_dir=args.run_dir,
        sim_time_s=args.sim_time,
        cmf_policy=args.cmf_policy,
        param_groups_mode=args.param_groups,
        paired_b0_perf_csv=args.paired_b0_perf,
        control_delay_ms=args.control_delay_ms,
        models_dir=args.models_dir,
        tasam_ckpt=args.tasam_ckpt,
        tasam_explore=args.tasam_explore,
        tasam_round_seed=args.tasam_round_seed,
    )
    print(json.dumps(result, indent=2))
    return 0 if result["status"] == "OK" else 2


if __name__ == "__main__":
    raise SystemExit(main())
