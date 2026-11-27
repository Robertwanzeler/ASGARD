#!/usr/bin/env python3
"""Compare the six article KPI equivalents from two GreenRAN run directories."""

from __future__ import annotations

import argparse
import csv
import json
import math
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SCENARIO = ROOT / "config" / "greenran_fixed_scenario.json"
RLF_TRACE = "ArticleKpiRlfTrace.csv"
REJECT_TRACE = "ArticleKpiRrcRejectTrace.csv"
HANDOVER_TRACE = "ArticleKpiHandoverTrace.csv"
LOAD_TRACE = "EnbSchedCellLoadSummary.csv"
PDCP_TRACE = "DlPdcpStats.txt"
CELL_MANIFEST = "E2NodeManifest.json"


def _evidence_dir(run_dir: Path) -> Path:
    energy_dir = run_dir / "ns3_energy"
    return energy_dir if energy_dir.is_dir() else run_dir


def _read_events(
    path: Path,
    required_fields: tuple[str, ...] = (),
) -> list[dict[str, str]]:
    if not path.is_file():
        raise FileNotFoundError(f"Required KPI trace is missing: {path}")
    with path.open(newline="", encoding="utf-8") as source:
        reader = csv.DictReader(source)
        if reader.fieldnames is None or any(field not in reader.fieldnames for field in required_fields):
            raise ValueError(
                f"Invalid KPI trace header in {path}: expected columns {required_fields}"
            )
        return list(reader)


def _validated_event_count(
    path: Path,
    fields: tuple[str, ...],
    start_seconds: float = 0.0,
    end_seconds: float | None = None,
) -> int:
    rows = _read_events(path, fields)
    count = 0
    for row in rows:
        if any(field not in row for field in fields):
            raise ValueError(f"Missing event columns in {path}: {row}")
        try:
            timestamp = float(row["TimeSeconds"])
            values = {
                field: (
                    float(row[field])
                    if field in ("LastSinrValue",)
                    else int(row[field])
                )
                for field in fields
                if field != "TimeSeconds"
            }
        except ValueError as exc:
            raise ValueError(f"Invalid event row in {path}: {row}") from exc
        if not math.isfinite(timestamp) or timestamp < 0:
            raise ValueError(f"Out-of-range event value in {path}: {row}")
        if any(not math.isfinite(float(value)) for value in values.values()):
            raise ValueError(f"Non-finite event value in {path}: {row}")
        if any(value < 0 for field, value in values.items() if field != "LastSinrValue"):
            raise ValueError(f"Out-of-range event identifier in {path}: {row}")
        if timestamp >= start_seconds and (end_seconds is None or timestamp <= end_seconds):
            count += 1
    return count


def _read_pdcp(
    path: Path,
    start_seconds: float,
    end_seconds: float | None = None,
) -> tuple[dict[int, dict[str, float]], float, float, int]:
    if not path.is_file():
        raise FileNotFoundError(f"Required PDCP trace is missing: {path}")

    users: dict[int, dict[str, float]] = {}
    starts: list[float] = []
    ends: list[float] = []
    row_count = 0
    with path.open(encoding="utf-8") as source:
        for line_number, line in enumerate(source, start=1):
            fields = line.split()
            if not fields or fields[0].startswith("%"):
                continue
            if len(fields) < 11:
                raise ValueError(f"{path}:{line_number}: expected at least 11 PDCP columns")
            try:
                start = float(fields[0])
                end = float(fields[1])
                imsi = int(fields[3])
                tx_pdus = float(fields[6])
                rx_pdus = float(fields[8])
                rx_bytes = float(fields[9])
                mean_delay_s = float(fields[10])
            except ValueError as exc:
                raise ValueError(f"{path}:{line_number}: invalid PDCP row") from exc
            if not all(math.isfinite(value) for value in (start, end, tx_pdus, rx_pdus, rx_bytes, mean_delay_s)):
                raise ValueError(f"{path}:{line_number}: non-finite PDCP value")
            if end <= start:
                raise ValueError(f"{path}:{line_number}: invalid PDCP interval")
            if start < start_seconds or (end_seconds is not None and end > end_seconds + 1e-9):
                continue

            starts.append(start)
            ends.append(end)
            row_count += 1
            user = users.setdefault(
                imsi,
                {"tx_pdus": 0.0, "rx_pdus": 0.0, "rx_bytes": 0.0, "delay_packet_seconds": 0.0},
            )
            user["tx_pdus"] += tx_pdus
            user["rx_pdus"] += rx_pdus
            user["rx_bytes"] += rx_bytes
            user["delay_packet_seconds"] += mean_delay_s * rx_pdus

    if not row_count:
        raise ValueError(f"No PDCP measurements in [{start_seconds:g}, {end_seconds}]s in {path}")
    return users, min(starts), max(ends), row_count


def _service_users(config: dict[str, Any]) -> dict[str, list[int]]:
    ns3 = config["ns3"]
    apps = config["apps"]
    camera_imsis = [int(value) for value in ns3["camera_imsis"]]
    sensor_start, sensor_end = (int(value) for value in apps["app2"]["sensor_imsi_range"])
    vehicle_start, vehicle_end = (int(value) for value in apps["app3"]["vehicle_imsi_range"])
    groups = {
        "camera": camera_imsis,
        "sensor": list(range(sensor_start, sensor_end + 1)),
        "vehicle": list(range(vehicle_start, vehicle_end + 1)),
    }
    all_users = [imsi for group in groups.values() for imsi in group]
    if len(all_users) != len(set(all_users)) or len(all_users) != int(ns3["total_ues"]):
        raise ValueError("The scenario service IMSI groups must uniquely cover total_ues")
    return groups


def _user_satisfaction(
    users: dict[int, dict[str, float]],
    start: float,
    end: float,
    groups: dict[str, list[int]],
    config: dict[str, Any],
) -> tuple[float, dict[str, Any]]:
    duration = end - start
    if duration <= 0:
        raise ValueError("PDCP measurement window has no duration")

    apps = config["apps"]
    camera = apps["app1"]
    sensor = apps["app2"]
    camera_rate = float(camera["throughput_target_mbps"])
    camera_latency = float(camera["latency_violation_ms"])
    sensor_delivery = float(sensor["delivery_target_percent"])
    sensor_latency = float(sensor["latency_limit_ms"])
    # These are the critical boundaries used for vehicle status in network_quality.py.
    vehicle_latency = 100.0
    vehicle_loss = 5.0

    per_user: dict[str, dict[str, Any]] = {}
    satisfied_count = 0
    expected_count = sum(len(imsis) for imsis in groups.values())
    for service, imsis in groups.items():
        for imsi in imsis:
            row = users.get(imsi)
            if row is None or row["tx_pdus"] <= 0:
                per_user[str(imsi)] = {"service": service, "satisfied": False, "reason": "no_pdcp_traffic"}
                continue
            delivery = 100.0 * row["rx_pdus"] / row["tx_pdus"]
            latency_ms = (
                1000.0 * row["delay_packet_seconds"] / row["rx_pdus"]
                if row["rx_pdus"] > 0
                else None
            )
            throughput_mbps = row["rx_bytes"] * 8.0 / duration / 1_000_000.0
            if service == "camera":
                satisfied = (
                    latency_ms is not None
                    and throughput_mbps >= camera_rate
                    and latency_ms <= camera_latency
                )
            elif service == "sensor":
                satisfied = (
                    latency_ms is not None
                    and delivery >= sensor_delivery
                    and latency_ms <= sensor_latency
                )
            else:
                satisfied = (
                    latency_ms is not None
                    and delivery >= 100.0 - vehicle_loss
                    and latency_ms <= vehicle_latency
                )
            satisfied_count += int(satisfied)
            per_user[str(imsi)] = {
                "service": service,
                "satisfied": satisfied,
                "throughput_mbps": throughput_mbps,
                "delivery_percent": delivery,
                "mean_latency_ms": latency_ms,
            }

    service_summary = {}
    for service, imsis in groups.items():
        service_satisfied = sum(
            bool(per_user[str(imsi)]["satisfied"]) for imsi in imsis
        )
        service_summary[service] = {
            "satisfied_ues": service_satisfied,
            "expected_ues": len(imsis),
            "satisfaction_percent": (
                100.0 * service_satisfied / len(imsis) if imsis else None
            ),
        }

    return 100.0 * satisfied_count / expected_count, {
        "satisfied_ues": satisfied_count,
        "expected_ues": expected_count,
        "measurement_start_s": start,
        "measurement_end_s": end,
        "by_service": service_summary,
        "per_ue": per_user,
        "sla_thresholds": {
            "camera": {"downlink_mbps_min": camera_rate, "mean_latency_ms_max": camera_latency},
            "sensor": {"delivery_percent_min": sensor_delivery, "mean_latency_ms_max": sensor_latency},
            "vehicle": {
                "delivery_percent_min": 100.0 - vehicle_loss,
                "mean_latency_ms_max": vehicle_latency,
            },
        },
    }


def _read_cell_ids(manifest_path: Path) -> list[int]:
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Required cell manifest is missing: {manifest_path}")
    with manifest_path.open(encoding="utf-8") as source:
        manifest = json.load(source)
    try:
        cell_ids = sorted({int(node["cell_id"]) for node in manifest.get("nodes", [])})
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"Invalid cell manifest: {manifest_path}") from exc
    if not cell_ids or any(cell_id <= 0 for cell_id in cell_ids):
        raise ValueError(f"No valid mmWave cells declared in {manifest_path}")
    return cell_ids


def _cell_load(
    path: Path,
    manifest_path: Path,
    start_seconds: float = 0.0,
    end_seconds: float | None = None,
) -> tuple[float, dict[str, float], float, float]:
    rows = _read_events(path)
    if not rows:
        raise ValueError(f"No scheduler cell-load counters in {path}")
    cell_ids = _read_cell_ids(manifest_path)
    cell_id_set = set(cell_ids)

    intervals: dict[tuple[float, float], dict[int, list[int]]] = {}
    for row in rows:
        try:
            window_start = float(row["WindowStartSeconds"])
            window_end = float(row["WindowEndSeconds"])
            cell_id = int(row["CellId"])
            data_symbols = int(row["DataSymbols"])
            available_symbols = int(row["AvailableSymbols"])
        except (KeyError, ValueError) as exc:
            raise ValueError(f"Invalid scheduler load row in {path}: {row}") from exc
        if not math.isfinite(window_start) or not math.isfinite(window_end) or window_end <= window_start:
            raise ValueError(f"Invalid scheduler load interval in {path}: {row}")
        if window_start < start_seconds or (end_seconds is not None and window_end > end_seconds + 1e-9):
            continue
        if cell_id not in cell_id_set:
            raise ValueError(f"Scheduler trace contains undeclared cell {cell_id} in {path}")
        if data_symbols < 0 or available_symbols <= 0:
            raise ValueError(f"Invalid symbol totals for cell {cell_id} in {path}")
        totals = intervals.setdefault((window_start, window_end), {})
        cell_totals = totals.setdefault(cell_id, [0, 0])
        cell_totals[0] += data_symbols
        cell_totals[1] += available_symbols
    if not intervals:
        raise ValueError(f"No scheduler cell-load intervals in [{start_seconds}, {end_seconds}]s in {path}")

    interval_durations = {interval: interval[1] - interval[0] for interval in intervals}
    total_duration = sum(interval_durations.values())
    per_cell = {}
    for cell_id in cell_ids:
        weighted_load = 0.0
        for interval, cell_totals in intervals.items():
            data_symbols, available_symbols = cell_totals.get(cell_id, [0, 0])
            if data_symbols > available_symbols:
                raise ValueError(f"Invalid symbol totals for cell {cell_id} in {path}")
            load = data_symbols / available_symbols if available_symbols else 0.0
            weighted_load += load * interval_durations[interval]
        per_cell[str(cell_id)] = weighted_load / total_duration
    return (
        100.0 * sum(per_cell.values()) / len(cell_ids),
        per_cell,
        min(start for start, _ in intervals),
        max(end for _, end in intervals),
    )


def _ping_pong_count(
    events: list[tuple[float, int, int, int]],
    start_seconds: float,
    end_seconds: float | None,
) -> int:
    events_by_imsi: dict[int, list[tuple[float, int, int]]] = {}
    for timestamp, imsi, source_cell, target_cell in sorted(events):
        events_by_imsi.setdefault(imsi, []).append((timestamp, source_cell, target_cell))

    count = 0
    for user_events in events_by_imsi.values():
        for index in range(1, len(user_events)):
            previous_time, previous_source, previous_target = user_events[index - 1]
            return_time, return_source, return_target = user_events[index]
            if (
                start_seconds <= return_time
                and (end_seconds is None or return_time <= end_seconds)
                and return_source == previous_target
                and return_target == previous_source
                and 0.0 < return_time - previous_time <= 5.0
            ):
                count += 1
    return count


def _association_crosscheck(
    path: Path,
    start_seconds: float,
    end_seconds: float | None,
) -> dict[str, Any]:
    if not path.is_file():
        return {"available": False, "reason": "association trace is missing"}

    required = ("Time", "CellId", "Imsi", "ObservationKind")
    rows = _read_events(path, required)
    membership_rows = []
    snapshot_times = []
    for row in rows:
        try:
            timestamp = float(row["Time"])
            cell_id = int(row["CellId"])
            imsi = int(row["Imsi"]) if row["Imsi"] else None
        except (KeyError, ValueError) as exc:
            raise ValueError(f"Invalid association row in {path}: {row}") from exc
        if not math.isfinite(timestamp) or timestamp < 0 or cell_id <= 0:
            raise ValueError(f"Invalid association row in {path}: {row}")
        if (
            end_seconds is not None
            and timestamp > end_seconds
        ):
            continue
        if row["ObservationKind"] == "cell_snapshot":
            snapshot_times.append(timestamp)
        if (
            row["ObservationKind"] != "rrc_context_membership"
            or imsi is None
        ):
            continue
        membership_rows.append((timestamp, imsi, cell_id))

    cells_by_ue: dict[int, list[tuple[float, int]]] = {}
    for timestamp, imsi, cell_id in sorted(membership_rows):
        cells_by_ue.setdefault(imsi, []).append((timestamp, cell_id))
    changed_ues = set()
    transition_count = 0
    for imsi, observations in cells_by_ue.items():
        unique_observations = []
        for observation in observations:
            if not unique_observations or observation[1] != unique_observations[-1][1]:
                unique_observations.append(observation)
        transitions = sum(
            previous[1] != current[1] and current[0] >= start_seconds
            for previous, current in zip(unique_observations, unique_observations[1:])
        )
        transition_count += transitions
        if transitions:
            changed_ues.add(imsi)

    in_window_snapshots = [
        timestamp for timestamp in snapshot_times if timestamp >= start_seconds
    ]
    return {
        "available": True,
        "association_membership_rows": len(membership_rows),
        "association_membership_rows_in_measurement_window": sum(
            timestamp >= start_seconds for timestamp, _, _ in membership_rows
        ),
        "ues_with_membership_observed_by_window_end": len(cells_by_ue),
        "ue_cell_transition_count": transition_count,
        "ues_with_cell_transitions": len(changed_ues),
        "cell_snapshot_rows": len(in_window_snapshots),
        "cell_snapshot_window_s": (
            {
                "start": min(in_window_snapshots),
                "end": max(in_window_snapshots),
            }
            if in_window_snapshots
            else None
        ),
        "interpretation": (
            "Association trace reports no UE serving-cell changes in this window."
            if transition_count == 0
            else "Association trace records UE serving-cell changes; compare with RRC handover events."
        ),
    }


def evaluate_run(
    run_dir: Path,
    config: dict[str, Any],
    start_seconds: float = 0.0,
    end_seconds: float | None = None,
) -> dict[str, Any]:
    evidence = _evidence_dir(run_dir)
    cell_ids = set(_read_cell_ids(evidence / CELL_MANIFEST))
    users, start, end, pdcp_rows = _read_pdcp(evidence / PDCP_TRACE, start_seconds, end_seconds)
    groups = _service_users(config)
    satisfaction, satisfaction_details = _user_satisfaction(users, start, end, groups, config)
    load_percent, cell_load, load_start, load_end = _cell_load(
        evidence / LOAD_TRACE,
        evidence / CELL_MANIFEST,
        math.floor(start_seconds),
        end_seconds,
    )

    handover_path = evidence / HANDOVER_TRACE
    handovers = _read_events(
        handover_path,
        ("TimeSeconds", "Imsi", "SourceCellId", "TargetCellId"),
    )
    handover_events: list[tuple[float, int, int, int]] = []
    handover_context: list[tuple[float, int, int, int]] = []
    for row in handovers:
        try:
            event = (
                float(row["TimeSeconds"]),
                int(row["Imsi"]),
                int(row["SourceCellId"]),
                int(row["TargetCellId"]),
            )
        except (KeyError, ValueError) as exc:
            raise ValueError(f"Invalid handover row in {evidence / HANDOVER_TRACE}: {row}") from exc
        if (
            not math.isfinite(event[0])
            or event[0] < 0
            or any(value <= 0 for value in event[1:])
        ):
            raise ValueError(f"Invalid handover event in {handover_path}: {row}")
        if event[2] not in cell_ids or event[3] not in cell_ids:
            raise ValueError(f"Handover event references an undeclared cell in {handover_path}: {row}")
        if (
            event[0] <= (end_seconds if end_seconds is not None else math.inf)
            and event[0] >= start_seconds - 5.0
        ):
            handover_context.append(event)
        if start_seconds <= event[0] and (end_seconds is None or event[0] <= end_seconds):
            handover_events.append(event)

    ping_pong_count = _ping_pong_count(handover_context, start_seconds, end_seconds)

    rlf_count = _validated_event_count(
        evidence / RLF_TRACE,
        ("TimeSeconds", "Imsi", "CellId", "LastSinrValue"),
        start_seconds,
        end_seconds,
    )
    reject_count = _validated_event_count(
        evidence / REJECT_TRACE,
        ("TimeSeconds", "Imsi", "CellId", "Rnti"),
        start_seconds,
        end_seconds,
    )
    event_trace_rows = {
        "rrc_connection_rejections": len(
            _read_events(
                evidence / REJECT_TRACE,
                ("TimeSeconds", "Imsi", "CellId", "Rnti"),
            )
        ),
        "radio_link_failures": len(
            _read_events(
                evidence / RLF_TRACE,
                ("TimeSeconds", "Imsi", "CellId", "LastSinrValue"),
            )
        ),
        "successful_handovers": len(handovers),
    }
    return {
        "run_dir": str(run_dir.resolve()),
        "evidence_dir": str(evidence.resolve()),
        "measurement_window_s": {"start": start, "end": end},
        "scheduler_window_s": {"start": load_start, "end": load_end},
        "pdcp_rows": pdcp_rows,
        "metrics": {
            "average_bs_load_percent": load_percent,
            "user_satisfaction_percent": satisfaction,
            "rrc_connection_rejections": reject_count,
            "radio_link_failures": rlf_count,
            "successful_handovers": len(handover_events),
            "ping_pong_handovers": ping_pong_count,
        },
        "details": {
            "bs_load_by_cell_fraction": cell_load,
            "bs_load_window_s": {"start": load_start, "end": load_end},
            "user_satisfaction": satisfaction_details,
            "event_trace_rows": {
                "rrc_connection_rejections": reject_count,
                "radio_link_failures": rlf_count,
                "successful_handovers": len(handover_events),
            },
            "event_trace_evidence": {
                "rrc_connection_rejections": {
                    "trace_data_rows": event_trace_rows["rrc_connection_rejections"],
                    "events_in_measurement_window": reject_count,
                    "interpretation": (
                        "No explicit RRC connection rejects observed in this fixed-cohort run."
                        if reject_count == 0
                        else "Explicit RRC connection rejects observed."
                    ),
                },
                "radio_link_failures": {
                    "trace_data_rows": event_trace_rows["radio_link_failures"],
                    "events_in_measurement_window": rlf_count,
                    "interpretation": (
                        "No RLF callbacks observed in this measurement window; this is not a long-run failure-rate estimate."
                        if rlf_count == 0
                        else "RLF callbacks observed."
                    ),
                },
                "successful_handovers": {
                    "trace_data_rows": event_trace_rows["successful_handovers"],
                    "events_in_measurement_window": len(handover_events),
                    "interpretation": (
                        "No successful RRC handover events observed."
                        if not handover_events
                        else "Successful RRC handover events observed."
                    ),
                },
                "ping_pong_handovers": {
                    "interpretation": (
                        "Not assessable as a reduction metric because no handover events were observed."
                        if not handover_events
                        else "Count is based on successful returns within five simulated seconds."
                    ),
                },
                "association_crosscheck": _association_crosscheck(
                    evidence / "TasamAssociationTrace.csv",
                    start_seconds,
                    end_seconds,
                ),
            },
        },
    }


def build_comparison(
    baseline: dict[str, Any],
    cmf: dict[str, Any],
    warmup_seconds: float = 0.0,
) -> dict[str, Any]:
    baseline_window = baseline["measurement_window_s"]
    cmf_window = cmf["measurement_window_s"]
    for run in (baseline, cmf):
        scheduler_window = run["scheduler_window_s"]
        if any(
            abs(scheduler_window[key] - run["measurement_window_s"][key]) > 1e-9
            for key in ("start", "end")
        ):
            raise ValueError("Scheduler and PDCP KPI measurement windows are not aligned")
    if any(
        abs(baseline_window[key] - cmf_window[key]) > 1e-9
        for key in ("start", "end")
    ):
        raise ValueError("Baseline and CMF KPI measurement windows are not aligned")

    definitions = {
        "average_bs_load_percent": "Mean across all manifest mmWave cells of allocated data symbols / available scheduler symbols.",
        "user_satisfaction_percent": "Share of fixed-scenario UEs meeting their configured per-service PDCP SLA over the measurement window.",
        "rrc_connection_rejections": "Count of explicit RRC CONNECTION REJECT admissions; not a dynamic call-arrival blocking probability.",
        "radio_link_failures": "Count of UE RRC radio-link-failure callbacks.",
        "successful_handovers": "Count of successful eNB RRC HandoverEndOk events.",
        "ping_pong_handovers": "Successful handover returns to the preceding cell within 5 simulated seconds.",
    }
    units = {
        "average_bs_load_percent": "%",
        "user_satisfaction_percent": "%",
        "rrc_connection_rejections": "events",
        "radio_link_failures": "events",
        "successful_handovers": "events",
        "ping_pong_handovers": "events",
    }
    comparison: dict[str, Any] = {}
    for key, definition in definitions.items():
        baseline_value = baseline["metrics"][key]
        cmf_value = cmf["metrics"][key]
        comparison[key] = {
            "baseline": baseline_value,
            "cmf": cmf_value,
            "delta_cmf_minus_baseline": cmf_value - baseline_value,
            "units": units[key],
            "delta_units": "percentage points" if units[key] == "%" else units[key],
            "definition": definition,
        }
    return {
        "schema": "greenran.article_kpi_comparison.v1",
        "campaign": {
            "comparison": "paired GreenRAN baseline vs CMF priority_service",
            "warmup_seconds": warmup_seconds,
            "comparison_window_s": baseline_window,
            "paper_equivalence": False,
            "limitations": [
                "GreenRAN operational equivalents, not the paper's original 19-BS/380-UE/1000-s experiment.",
                "The full trace interval is used; the article's 150-s warm-up cannot be applied to this shorter GreenRAN scenario.",
                "RRC rejections count explicit connection rejects, not a dynamic-call blocking probability.",
                "Vehicle SLA boundaries use the GreenRAN critical thresholds (100-ms mean latency and 5% loss).",
            ],
        },
        "baseline": baseline,
        "cmf": cmf,
        "comparison": comparison,
    }


def _plot(comparison: dict[str, Any], output_path: Path) -> None:
    import matplotlib.pyplot as plt

    metrics = comparison["comparison"]
    order = [
        "average_bs_load_percent",
        "user_satisfaction_percent",
        "rrc_connection_rejections",
        "radio_link_failures",
        "successful_handovers",
        "ping_pong_handovers",
    ]
    titles = [
        "Average BS load",
        "UE service satisfaction",
        "RRC connection rejects",
        "Radio link failures",
        "Successful handovers",
        "Ping-pong handovers",
    ]
    figure, axes = plt.subplots(2, 3, figsize=(14, 8))
    for axis, key, title in zip(axes.flat, order, titles):
        item = metrics[key]
        values = [item["baseline"], item["cmf"]]
        bars = axis.bar(["Baseline", "CMF"], values, color=["#65758b", "#238a72"])
        axis.set_title(title)
        axis.set_ylabel(item["units"])
        axis.grid(axis="y", alpha=0.25)
        axis.set_axisbelow(True)
        upper = max(values) if values else 0.0
        margin = max(upper * 0.15, 0.25)
        axis.set_ylim(0, upper + 2 * margin)
        for bar, value in zip(bars, values):
            axis.annotate(
                f"{value:.2f}" if isinstance(value, float) else str(value),
                (bar.get_x() + bar.get_width() / 2, bar.get_height()),
                xytext=(0, 4),
                textcoords="offset points",
                ha="center",
                va="bottom",
            )
        axis.text(
            0.5,
            0.95,
            f"CMF − baseline: {item['delta_cmf_minus_baseline']:+.2f} "
            f"{'p.p.' if item['units'] == '%' else item['units']}",
            transform=axis.transAxes,
            ha="center",
            va="top",
            fontsize=9,
        )
    figure.suptitle("Baseline × CMF — six GreenRAN equivalents of article KPIs")
    figure.text(
        0.5,
        0.01,
        "Event zeros mean no events observed; ping-pong is not assessable without handovers. "
        "RRC rejects are not a dynamic-call blocking probability.",
        ha="center",
        fontsize=9,
    )
    figure.tight_layout(rect=(0, 0.04, 1, 0.95))
    output_path.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(output_path, dpi=180)
    plt.close(figure)


def _plot_diagnostics(comparison: dict[str, Any], output_path: Path) -> None:
    import matplotlib.pyplot as plt

    baseline = comparison["baseline"]["details"]
    cmf = comparison["cmf"]["details"]
    services = ("camera", "sensor", "vehicle")
    cells = sorted(
        baseline["bs_load_by_cell_fraction"],
        key=int,
    )
    figure, axes = plt.subplots(1, 2, figsize=(12, 5))

    service_values = [
        [
            baseline["user_satisfaction"]["by_service"][service]["satisfaction_percent"],
            cmf["user_satisfaction"]["by_service"][service]["satisfaction_percent"],
        ]
        for service in services
    ]
    x = list(range(len(services)))
    width = 0.36
    baseline_bars = axes[0].bar(
        [position - width / 2 for position in x],
        [values[0] for values in service_values],
        width,
        label="Baseline",
        color="#65758b",
    )
    cmf_bars = axes[0].bar(
        [position + width / 2 for position in x],
        [values[1] for values in service_values],
        width,
        label="CMF",
        color="#238a72",
    )
    axes[0].set_title("UE satisfaction by service")
    axes[0].set_ylabel("% meeting configured SLA")
    axes[0].set_xticks(x, services)
    axes[0].set_ylim(0, 110)
    axes[0].grid(axis="y", alpha=0.25)
    axes[0].set_axisbelow(True)
    axes[0].legend()
    for bars in (baseline_bars, cmf_bars):
        axes[0].bar_label(bars, fmt="%.1f%%", padding=2, fontsize=8)

    baseline_load = [
        100.0 * baseline["bs_load_by_cell_fraction"][cell] for cell in cells
    ]
    cmf_load = [
        100.0 * cmf["bs_load_by_cell_fraction"][cell] for cell in cells
    ]
    cell_x = list(range(len(cells)))
    baseline_bars = axes[1].bar(
        [position - width / 2 for position in cell_x],
        baseline_load,
        width,
        label="Baseline",
        color="#65758b",
    )
    cmf_bars = axes[1].bar(
        [position + width / 2 for position in cell_x],
        cmf_load,
        width,
        label="CMF",
        color="#238a72",
    )
    axes[1].set_title("Scheduler load by cell")
    axes[1].set_ylabel("Allocated data symbols / available symbols (%)")
    axes[1].set_xticks(cell_x, cells)
    axes[1].set_xlabel("Cell ID")
    axes[1].set_ylim(0, max(max(baseline_load + cmf_load) * 1.2, 0.25))
    axes[1].grid(axis="y", alpha=0.25)
    axes[1].set_axisbelow(True)
    axes[1].legend()
    for bars in (baseline_bars, cmf_bars):
        axes[1].bar_label(bars, fmt="%.2f%%", padding=2, fontsize=8)

    figure.suptitle("Baseline × CMF — service and cell diagnostics")
    figure.text(
        0.5,
        0.01,
        "Descriptive results for the common measurement window; one seed.",
        ha="center",
        fontsize=9,
    )
    figure.tight_layout(rect=(0, 0.05, 1, 0.92))
    output_path.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(output_path, dpi=180)
    plt.close(figure)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-dir", type=Path, required=True)
    parser.add_argument("--cmf-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--scenario-config", type=Path, default=DEFAULT_SCENARIO)
    parser.add_argument(
        "--warmup-seconds",
        type=float,
        default=0.0,
        help="Discard all samples before this simulated time.",
    )
    parser.add_argument(
        "--measurement-end-seconds",
        type=float,
        default=None,
        help="Require and compare through this simulated time.",
    )
    args = parser.parse_args()
    if not math.isfinite(args.warmup_seconds) or args.warmup_seconds < 0:
        parser.error("--warmup-seconds must be a finite non-negative value")
    if args.measurement_end_seconds is not None and (
        not math.isfinite(args.measurement_end_seconds)
        or args.measurement_end_seconds <= args.warmup_seconds
    ):
        parser.error("--measurement-end-seconds must be greater than warm-up")

    with args.scenario_config.open(encoding="utf-8") as source:
        config = json.load(source)
    baseline_full = evaluate_run(args.baseline_dir, config)
    cmf_full = evaluate_run(args.cmf_dir, config)
    available_start = math.ceil(
        max(
            baseline_full["measurement_window_s"]["start"],
            cmf_full["measurement_window_s"]["start"],
            baseline_full["scheduler_window_s"]["start"],
            cmf_full["scheduler_window_s"]["start"],
        )
        - 1e-9
    )
    available_end = math.floor(
        min(
            baseline_full["measurement_window_s"]["end"],
            cmf_full["measurement_window_s"]["end"],
            baseline_full["scheduler_window_s"]["end"],
            cmf_full["scheduler_window_s"]["end"],
        )
        + 1e-9
    )
    common_start = max(available_start, math.ceil(args.warmup_seconds - 1e-9))
    common_end = min(
        available_end,
        math.floor(args.measurement_end_seconds + 1e-9)
        if args.measurement_end_seconds is not None
        else available_end,
    )
    if common_start > args.warmup_seconds or (
        args.measurement_end_seconds is not None
        and common_end < args.measurement_end_seconds
    ):
        raise ValueError(
            "The requested KPI window is not fully covered by both runs and scheduler traces: "
            f"[{args.warmup_seconds:g}, "
            f"{args.measurement_end_seconds if args.measurement_end_seconds is not None else 'available'}]s"
        )
    if common_end <= common_start:
        raise ValueError("Baseline and CMF runs have no common complete KPI interval")
    baseline = evaluate_run(args.baseline_dir, config, common_start, common_end)
    cmf = evaluate_run(args.cmf_dir, config, common_start, common_end)
    comparison = build_comparison(baseline, cmf, args.warmup_seconds)

    args.output_dir.mkdir(parents=True, exist_ok=True)
    json_path = args.output_dir / "article_kpi_comparison.json"
    json_path.write_text(json.dumps(comparison, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    _plot(comparison, args.output_dir / "article_kpi_comparison.png")
    _plot_diagnostics(comparison, args.output_dir / "article_kpi_diagnostics.png")
    print(json.dumps(comparison["comparison"], indent=2))
    print(f"JSON: {json_path}")
    print(f"Chart: {args.output_dir / 'article_kpi_comparison.png'}")


if __name__ == "__main__":
    main()
