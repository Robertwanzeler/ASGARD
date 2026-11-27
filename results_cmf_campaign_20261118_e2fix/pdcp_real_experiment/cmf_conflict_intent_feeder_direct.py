#!/usr/bin/env python3
"""Feed controlled xApp intents for an isolated CMF conflict campaign."""

from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import tempfile
import time
from pathlib import Path
from typing import Any


STOP = False


def _number(payload: dict[str, Any], key: str) -> float:
    try:
        return float(payload.get(key, 0) or 0)
    except (TypeError, ValueError):
        return 0.0


def _camera_state(app1: dict[str, Any]) -> str:
    if (
        _number(app1, "critical_cameras") > 0
        or _number(app1, "throughput_mbps") < 25.0
        or _number(app1, "latency_ms") >= 80.0
    ):
        return "CRITICAL"
    if (
        _number(app1, "throughput_mbps") < 30.0
        or _number(app1, "latency_ms") >= 60.0
    ):
        return "WARNING"
    return "ALLOWED"


def _vehicle_state(vehicle: dict[str, Any]) -> str:
    if (
        _number(vehicle, "high_risk_vehicles") > 0
        or _number(vehicle, "degraded_autonomy_vehicles") > 0
        or _number(vehicle, "ego_latency_ms") >= 20.0
        or _number(vehicle, "ego_packet_loss_percent") >= 1.0
    ):
        return "CRITICAL"
    if (
        _number(vehicle, "medium_risk_vehicles") > 0
        or _number(vehicle, "ego_latency_ms") >= 10.0
        or _number(vehicle, "ego_packet_loss_percent") >= 0.5
    ):
        return "WARNING"
    return "ALLOWED"


def _atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=path.parent, delete=False
        ) as handle:
            temporary_path = Path(handle.name)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, path)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()


def write_intents(state_dir: Path, control: dict[str, Any]) -> dict[str, str]:
    intents_dir = state_dir / "xapp_intents"
    app1 = control.get("app1_camera_override") or {}
    vehicle = control.get("vehicle_override") or {}
    camera_state = _camera_state(app1)
    vehicle_state = _vehicle_state(vehicle)
    stage = str(control.get("collection_event_stage_name") or "unknown")
    energy_intent = (
        "ACTION=POWER_DOWN\n"
        "TARGET_DOMAIN=camera\n"
        "POWER_PERCENT=60\n"
        "SOURCE=controlled_conflict_test_fixture_direct\n"
    )
    slicer_intent = (
        f"STATE={camera_state}\n"
        "TARGET_DOMAIN=camera\n"
        f"STAGE={stage}\n"
        "SOURCE=controlled_conflict_test_fixture\n"
    )
    vehicle_intent = (
        f"STATE={vehicle_state}\n"
        "AVAILABLE=true\n"
        f"STAGE={stage}\n"
        "SOURCE=controlled_conflict_test_fixture\n"
    )
    _atomic_write(intents_dir / "energy_saver.txt", energy_intent)
    _atomic_write(intents_dir / "slicer.txt", slicer_intent)
    _atomic_write(intents_dir / "vehicle_control.txt", vehicle_intent)
    return {
        "stage": stage,
        "camera_state": camera_state,
        "vehicle_state": vehicle_state,
        "energy_action": "POWER_DOWN",
        "energy_target": "camera",
    }


def _handle_stop(_signum: int, _frame: Any) -> None:
    global STOP
    STOP = True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--poll-interval", type=float, default=0.1)
    args = parser.parse_args()
    state_dir = args.state_dir.resolve()
    control_path = state_dir / "article00_scenario_control.json"
    audit_path = state_dir / "cmf_conflict_intent_audit.jsonl"
    previous_signature = None
    consecutive_read_errors = 0

    signal.signal(signal.SIGTERM, _handle_stop)
    signal.signal(signal.SIGINT, _handle_stop)
    while not STOP:
        try:
            control = json.loads(control_path.read_text(encoding="utf-8"))
            if not isinstance(control, dict):
                raise ValueError("scenario control must be a JSON object")
            intents = write_intents(state_dir, control)
            signature = tuple(intents.values())
            consecutive_read_errors = 0
            if signature != previous_signature:
                audit_path.parent.mkdir(parents=True, exist_ok=True)
                with audit_path.open("a", encoding="utf-8") as audit:
                    audit.write(json.dumps(intents, sort_keys=True) + "\n")
                    audit.flush()
                    os.fsync(audit.fileno())
                print(json.dumps(intents, sort_keys=True), flush=True)
                previous_signature = signature
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            consecutive_read_errors += 1
            if consecutive_read_errors == 1:
                print(
                    f"[CMF_CONFLICT_FEEDER] waiting for valid scenario control: {exc}",
                    file=sys.stderr,
                    flush=True,
                )
        time.sleep(max(0.02, args.poll_interval))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
