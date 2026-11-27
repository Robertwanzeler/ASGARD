#!/usr/bin/env python3
"""Evaluate CMF decisions, applied power, modeled energy, and real-PDCP SLA."""

from __future__ import annotations

import argparse
import json
import sqlite3
from collections import Counter
from pathlib import Path
from typing import Any

try:
    from evaluate_tasam_network_campaign import read_network_run
    from evaluate_tasam_operational_run import _decision_integrity, _runtime_flags, _stage_counts
except ModuleNotFoundError:  # imported as scripts.evaluate_cmf_operational_run
    from scripts.evaluate_tasam_network_campaign import read_network_run
    from scripts.evaluate_tasam_operational_run import (
        _decision_integrity,
        _runtime_flags,
        _stage_counts,
    )
from src.energy_calibration import integrate_energy_events, load_calibration


def _read_cmf_and_power(run_dir: Path) -> dict[str, Any]:
    db_path = run_dir / "rapp_data_lake.db"
    if not db_path.is_file():
        return {"database_present": False, "decisions": 0, "power": {}}

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        decisions = conn.execute("SELECT * FROM decisions_history ORDER BY id").fetchall()
        columns = set(decisions[0].keys()) if decisions else set()
        cmf_classifications: Counter[str] = Counter()
        cmf_resolutions: Counter[str] = Counter()
        cmf_applied = 0
        for row in decisions:
            if "rapp_cmf_result_json" not in columns:
                continue
            try:
                result = json.loads(str(row["rapp_cmf_result_json"] or "{}"))
            except json.JSONDecodeError:
                result = {}
            classification = str(result.get("classification") or "unknown")
            cmf_classifications[classification] += 1
            cmf_resolutions[str(result.get("resolution") or "unknown")] += 1
            cmf_applied += int(bool(result.get("resolution_applied")))

        energy_rows = conn.execute(
            "SELECT * FROM energy_commands ORDER BY timestamp, id"
        ).fetchall()
        metric_columns = {
            str(row[1])
            for row in conn.execute("PRAGMA table_info(extended_metrics)").fetchall()
        }
        timestamps: list[int] = []
        for table in ("decisions_history", "extended_metrics"):
            table_columns = columns if table == "decisions_history" else metric_columns
            if "timestamp" in table_columns:
                timestamps.extend(
                    max(0, int(float(row[0] or 0) * 1_000_000_000))
                    for row in conn.execute(f"SELECT timestamp FROM {table}")
                )
    except sqlite3.OperationalError as exc:
        return {
            "database_present": True,
            "decisions": 0,
            "error": str(exc),
            "power": {},
        }
    finally:
        conn.close()

    confirmed = sum(
        int(bool(row["actuation_confirmed"]))
        for row in decisions
        if "actuation_confirmed" in columns
    )
    requested_powers = [
        float(row["live_power_percent"])
        for row in decisions
        if "live_power_percent" in columns and row["live_power_percent"] is not None
    ]
    applied_powers = [
        float(row["applied_power_percent"])
        for row in energy_rows
        if "applied_power_percent" in row.keys() and row["applied_power_percent"] is not None
        and (
            "command" not in row.keys()
            or str(row["command"] or "").upper() != "INITIAL_OBSERVED_STATE"
        )
    ]
    energy_state_powers = [
        float(row["power_percent"])
        for row in energy_rows
        if "power_percent" in row.keys() and row["power_percent"] is not None
    ]

    energy_metric = {"valid": False, "reason": "no_energy_state_events"}
    full_power_reference = {"valid": False, "reason": "no_energy_state_events"}
    if energy_rows:
        calibration = load_calibration()
        end_timestamp_ns = max(timestamps) if timestamps else None
        actual_events = [dict(row) for row in energy_rows]
        full_power_events = [
            {**event, "power_percent": 100.0} for event in actual_events
        ]
        energy_metric = integrate_energy_events(
            actual_events, calibration, end_timestamp_ns=end_timestamp_ns
        )
        full_power_reference = integrate_energy_events(
            full_power_events, calibration, end_timestamp_ns=end_timestamp_ns
        )

    actual_j = float(energy_metric.get("energy_j", 0.0) or 0.0)
    reference_j = float(full_power_reference.get("energy_j", 0.0) or 0.0)
    saved_j = reference_j - actual_j
    saved_pct = (100.0 * saved_j / reference_j) if reference_j > 0 else None
    application_confirmed = bool(confirmed or applied_powers)
    if not energy_metric.get("valid") or not full_power_reference.get("valid"):
        assessment = "unverified"
    elif saved_j > 1e-6:
        assessment = "energy_saved" if application_confirmed else "energy_savings_unconfirmed"
    elif saved_j < -1e-6:
        assessment = "energy_increased"
    else:
        assessment = "no_energy_saving"

    return {
        "database_present": True,
        "decisions": len(decisions),
        "cmf_classifications": dict(cmf_classifications),
        "cmf_resolutions": dict(cmf_resolutions),
        "cmf_resolution_applied_decisions": cmf_applied,
        "native_actuation_confirmed_decisions": confirmed,
        "power": {
            "requested_power_percent_by_decision": requested_powers,
            "requested_power_decision_count": len(requested_powers),
            "applied_power_percent_events": applied_powers,
            "applied_power_event_count": len(applied_powers),
            "energy_state_power_percent_events": energy_state_powers,
            "energy_state_event_count": len(energy_rows),
        },
        "energy_analysis": {
            "assessment": assessment,
            "modeled_energy_j": actual_j,
            "full_power_reference_energy_j": reference_j,
            "modeled_energy_saved_j": saved_j,
            "modeled_energy_saved_percent": saved_pct,
            "modeled_average_power_w": energy_metric.get("average_power_w"),
            "application_confirmed": application_confirmed,
            "duration_s": energy_metric.get("duration_s"),
            "energy_state_event_count": energy_metric.get("event_count", 0),
            "calibration_version": energy_metric.get("calibration_version"),
            "calibration_status": energy_metric.get("calibration_status"),
            "absolute_scale_valid": energy_metric.get("absolute_scale_valid", False),
            "physical_wattmeter_available": energy_metric.get(
                "physical_wattmeter_available", False
            ),
            "reference_basis": "same CMF run, same RU/mmWave state durations, power forced to 100%",
        },
    }


def build_report(run_dir: Path) -> dict[str, Any]:
    run_dir = run_dir.resolve()
    network = read_network_run(run_dir)
    integrity = _decision_integrity(run_dir)
    cmf_power = _read_cmf_and_power(run_dir)
    energy = cmf_power.get("energy_analysis", {})
    criteria = {
        "real_pdcp_only": bool(network["valid_real_only"]),
        "no_proxy_rows": int(network["proxy_metric_rows"]) == 0,
        "armd_disabled": integrity.get("armd_enabled", 0) == 0,
        "tasam_not_applied": integrity.get("tasam_actuation_applied", 0) == 0,
        "energy_assessment_available": energy.get("assessment") != "unverified",
    }
    return {
        "schema": "greenran.cmf_operational_run.v1",
        "run_dir": str(run_dir),
        "runtime": _runtime_flags(run_dir),
        "stage_counts": _stage_counts(run_dir),
        "acceptance": {"criteria": criteria, "valid": all(criteria.values())},
        "decision_integrity": integrity,
        "cmf_and_power": cmf_power,
        "network_metrics": {
            "real_pdcp_metric_rows": network.get("real_pdcp_metric_rows"),
            "aligned_real_pdcp_metric_rows": network.get("aligned_real_pdcp_metric_rows"),
            "proxy_metric_rows": network.get("proxy_metric_rows"),
            "valid_real_only": network.get("valid_real_only"),
            "service_sla_score": network.get("service_sla_score"),
            "sla_score": network.get("sla_score"),
            "mean_p95_us": network.get("mean_p95_us"),
            "mean_cvar_us": network.get("mean_cvar_us"),
            "mean_packet_loss": network.get("mean_packet_loss"),
        },
        "interpretation": {
            "energy": (
                "RU/mmWave energy is a calibrated model, not physical wattmeter data; "
                "savings compare this run against the same observed radio-state durations "
                "forced to 100% power. Positive savings without applied-power events or "
                "native actuation confirmations are labeled unconfirmed."
            ),
            "allocation_quality": (
                "Treat savings as demonstrated only when applied-power events or native "
                "actuation confirmations support the modeled reduction and SLA metrics remain acceptable."
            ),
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    report = build_report(args.run_dir)
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    energy = report["cmf_and_power"].get("energy_analysis", {})
    summary = {
        "output": str(output),
        "valid": report["acceptance"]["valid"],
        "energy_assessment": energy.get("assessment"),
        "modeled_energy_saved_percent": energy.get("modeled_energy_saved_percent"),
        "native_actuation_confirmed_decisions": report["cmf_and_power"].get(
            "native_actuation_confirmed_decisions"
        ),
        "criteria": report["acceptance"]["criteria"],
    }
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0 if report["acceptance"]["valid"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
