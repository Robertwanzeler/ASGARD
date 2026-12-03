"""Gate G1 Golden Unit Tests: CMF DCD 5, ICD 7, ImCD 9, Resolution & Ground-Truth Labeler."""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from asgard_cmf import E2ControlMessage, FaithfulCMF
from asgard_truth_labeler import compute_detection_metrics, label_ground_truth
from asgard_xapps import CellTelemetry, XAppEnergySaver, XAppSLAGuard


def test_golden_dcd5_direct_conflict_and_ledger() -> None:
    cmf = FaithfulCMF(groups_mode="complete", resolution_policy="sla_first")
    m1 = E2ControlMessage(
        source="xApp-SLAGuard",
        command="Modify",
        targetParameter="TxPower",
        targetValue=100,
        targetCell="2",
        t_sim_ms=1000,
        controlTimespan=5000,
    )
    m2 = E2ControlMessage(
        source="xApp-EnergySaver",
        command="Modify",
        targetParameter="TxPower",
        targetValue=80,
        targetCell="2",
        t_sim_ms=2000,
        controlTimespan=5000,
    )
    res1, ev1 = cmf.process_message_batch([m1], now_t_sim_ms=1000)
    assert res1[0].status == "applied"
    assert ev1 == []
    assert len(cmf.ledger.recently_changed_parameters) == 1

    res2, ev2 = cmf.process_message_batch([m2], now_t_sim_ms=2000)
    assert res2[0].status == "blocked"  # SLAGuard > EnergySaver in SLA-first
    assert len(ev2) == 1
    notify = ev2[0]
    assert notify["source"] == "DCD"
    assert notify["command"] == "Notify"
    assert notify["conflictType"] == "direct"
    assert notify["t_sim_ms"] == 2000
    assert len(notify["decisions"]) == 2
    assert {d["source"] for d in notify["decisions"]} == {"xApp-SLAGuard", "xApp-EnergySaver"}


def test_golden_icd7_indirect_conflict_and_parameter_groups() -> None:
    cmf = FaithfulCMF(groups_mode="complete", resolution_policy="sla_first")
    m_slicer = E2ControlMessage(
        source="xApp-Slicer",
        command="Modify",
        targetParameter="PRBAllocation",
        targetValue=80,
        targetCell="3",
        t_sim_ms=3000,
        controlTimespan=5000,
    )
    m_energy = E2ControlMessage(
        source="xApp-EnergySaver",
        command="Modify",
        targetParameter="TxPower",
        targetValue=70,
        targetCell="3",
        t_sim_ms=4000,
        controlTimespan=5000,
    )
    res1, ev1 = cmf.process_message_batch([m_slicer], now_t_sim_ms=3000)
    assert res1[0].status == "applied"
    assert ev1 == []
    assert ("3", "PowerAndQoS") in cmf.ledger.recently_changed_parameter_groups

    res2, ev2 = cmf.process_message_batch([m_energy], now_t_sim_ms=4000)
    assert res2[0].status == "blocked"
    assert len(ev2) == 1
    notify = ev2[0]
    assert notify["source"] == "ICD"
    assert notify["command"] == "Notify"
    assert notify["conflictType"] == "indirect"
    assert notify["groupName"] == "PowerAndQoS"
    assert notify["t_sim_ms"] == 4000
    assert len(notify["decisions"]) == 2


def test_golden_imcd9_incomplete_groups_and_recurrence_m2() -> None:
    # Deliberately use incomplete groups: Slicer (PRBAllocation) + EnergySaver (TxPower) are NOT linked in ParameterGroups
    cmf = FaithfulCMF(groups_mode="incomplete", resolution_policy="sla_first", imcd_recurrence_m=2)
    m_slicer = E2ControlMessage(
        source="xApp-Slicer",
        command="Modify",
        targetParameter="PRBAllocation",
        targetValue=40,
        targetCell="4",
        t_sim_ms=5000,
        controlTimespan=10000,
    )
    m_energy = E2ControlMessage(
        source="xApp-EnergySaver",
        command="Modify",
        targetParameter="TxPower",
        targetValue=60,
        targetCell="4",
        t_sim_ms=6000,
        controlTimespan=10000,
    )
    res, ev = cmf.process_message_batch([m_slicer, m_energy], now_t_sim_ms=6000)
    # ICD misses it due to incomplete ParameterGroups -> both applied
    assert all(r.status == "applied" for r in res)
    assert ev == []

    # Occurrence #1 at t=7000ms: recorded in RANKPIDegradationOccurrences, NOT yet notified (M=2)
    occ1 = cmf.observe_perf_stream(
        7000,
        "4",
        {"CameraThroughput": 18.0, "CameraP95Latency": 30.0, "SensorDelivery": 1.0},
        {"CameraThroughput": 29.0, "CameraP95Latency": 15.0, "SensorDelivery": 1.0},
    )
    assert occ1 == []
    assert len(cmf.ledger.ran_kpi_degradation_occurrences) == 1
    assert cmf.ledger.ran_kpi_degradation_occurrences[0]["KPI"] == "CameraThroughput"

    # Occurrence #2 at t=8000ms: hits M=2 -> emits exact ImCD 9 Notify payload
    occ2 = cmf.observe_perf_stream(
        8000,
        "4",
        {"CameraThroughput": 17.5, "CameraP95Latency": 32.0, "SensorDelivery": 1.0},
        {"CameraThroughput": 29.0, "CameraP95Latency": 15.0, "SensorDelivery": 1.0},
    )
    assert len(occ2) == 1
    notify = occ2[0]
    assert notify["source"] == "ImCD"
    assert notify["command"] == "Notify"
    assert notify["conflictType"] == "implicit"
    assert notify["degradKPI"] == "CameraThroughput"
    assert notify["t_sim_ms"] == 8000
    assert len(notify["degradOccurrences"]) == 2


def test_b3_energy_first_policy_inverts_priority() -> None:
    cmf = FaithfulCMF(groups_mode="complete", resolution_policy="energy_first")
    m_guard = E2ControlMessage("xApp-SLAGuard", "Modify", "TxPower", 100, "2", 1000, 5000)
    m_energy = E2ControlMessage("xApp-EnergySaver", "Modify", "TxPower", 70, "2", 1000, 5000)
    resolved, events = cmf.process_message_batch([m_guard, m_energy], now_t_sim_ms=1000)
    by_src = {m.source: m.status for m in resolved}
    assert by_src["xApp-EnergySaver"] == "applied"
    assert by_src["xApp-SLAGuard"] == "blocked"
    assert len(events) == 1 and events[0]["conflictType"] == "direct"


def test_offline_truth_labeler_all_three_types(tmp_path: Path) -> None:
    proposed = tmp_path / "proposed_messages.jsonl"
    perf = tmp_path / "AsgardPerfStream1s.csv"
    events = tmp_path / "cmf_events.jsonl"
    truth_out = tmp_path / "ground_truth_conflicts.csv"

    msgs = [
        # t=1000: Slicer trims PRBAllocation on cell 2 -> t=2000 PRB shifts -> EnergySaver drops TxPower (implicit) + creates indirect vs active Slicer
        {"source": "xApp-Slicer", "command": "Modify", "targetParameter": "PRBAllocation", "targetValue": 30, "targetCell": "2", "t_sim_ms": 1000, "controlTimespan": 5000, "status": "proposed"},
        {"source": "xApp-EnergySaver", "command": "Modify", "targetParameter": "TxPower", "targetValue": 70, "targetCell": "2", "t_sim_ms": 2000, "controlTimespan": 5000, "status": "proposed"},
        # t=3000: SLAGuard forces TxPower=100 while EnergySaver TxPower=70 is active -> direct truth
        {"source": "xApp-SLAGuard", "command": "Modify", "targetParameter": "TxPower", "targetValue": 100, "targetCell": "2", "t_sim_ms": 3000, "controlTimespan": 5000, "status": "proposed"},
    ]
    proposed.write_text("\n".join(json.dumps(m) for m in msgs) + "\n", encoding="utf-8")

    with perf.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow([
            "t_sim_ms", "phase", "cam1_thr_mbps", "cam2_thr_mbps", "cam3_thr_mbps", "cam_thr_min_mbps",
            "cam1_p95_ms", "cam2_p95_ms", "cam3_p95_ms", "cam_p95_max_ms", "cam_sla_met",
            "sensor_tx_pkts", "sensor_rx_pkts", "sensor_delivery_ratio",
            "window_energy_j", "cum_energy_j", "window_power_w",
            "du2_power_pct", "du3_power_pct", "du4_power_pct", "ho_window_count", "rlf_window_count",
            "du2_prb_util", "du3_prb_util", "du4_prb_util", "du2_dl_symbols_bp", "du3_dl_symbols_bp", "du4_dl_symbols_bp",
        ])
        w.writerow([1000, "A", 30.0, 30.0, 30.0, 30.0, 14.0, 14.0, 14.0, 14.0, 1, 300, 300, 1.0, 3300, 3300, 3300, 100, 100, 100, 0, 0, 0.14, 0.14, 0.14, 10000, 10000, 10000])
        w.writerow([2000, "A", 23.0, 30.0, 30.0, 23.0, 15.0, 14.0, 14.0, 15.0, 0, 300, 300, 1.0, 3100, 6400, 3100, 70, 100, 100, 0, 0, 0.18, 0.14, 0.14, 10000, 10000, 10000])
        w.writerow([3000, "A", 22.0, 30.0, 30.0, 22.0, 18.0, 14.0, 14.0, 18.0, 0, 300, 300, 1.0, 3400, 9800, 3400, 100, 100, 100, 0, 0, 0.16, 0.14, 0.14, 10000, 10000, 10000])

    summary = label_ground_truth(proposed_jsonl=proposed, perf_csv=perf, out_csv=truth_out)
    assert summary["truth_counts"]["direct"] >= 1
    assert summary["truth_counts"]["indirect"] >= 1
    assert summary["truth_counts"]["implicit"] >= 1

    events.write_text(
        json.dumps({"conflictType": "direct", "targetCell": "2", "t_sim_ms": 3000}) + "\n",
        encoding="utf-8",
    )
    metrics = compute_detection_metrics(truth_out, events)
    assert metrics["direct"]["f1"] == 1.0


def test_energy_saver_sleep_streak_and_direct_conflict_with_sla_guard() -> None:
    energy = XAppEnergySaver(theta_sleep=0.17, k_windows=2, max_sleep_windows=2)
    guard = XAppSLAGuard()

    def _tel(t_ms: int, *, cell_sleep: int, tx_power_pct: int, prb_util: float, cam_thr: float) -> dict[str, CellTelemetry]:
        return {
            "2": CellTelemetry(
                cell_id="2",
                t_sim_ms=t_ms,
                prb_util=prb_util,
                tx_power_pct=tx_power_pct,
                cell_sleep=cell_sleep,
                dl_symbols_bp=10000,
                prb_alloc_pct=100,
                prb_priority_bp=5000,
                cam_thr_mbps=cam_thr,
                cam_p95_ms=15.0,
                sensor_delivery_ratio=1.0,
            )
        }

    # Two consecutive low-PRB windows at TxPower=25 and degraded cam_thr: EnergySaver still sleeps
    # strictly from PRB utilization (does not inspect cam_thr_mbps).
    assert energy.step(_tel(1000, cell_sleep=0, tx_power_pct=25, prb_util=0.14, cam_thr=0.0)) == []
    m_sleep = energy.step(_tel(2000, cell_sleep=0, tx_power_pct=25, prb_util=0.14, cam_thr=0.0))
    assert [(m.targetParameter, m.targetValue) for m in m_sleep] == [("CellSleep", 1)]

    # While cell_sleep=1 and streak=2 <= max_sleep_windows=2, EnergySaver keeps sleeping even if cam_thr=0.
    m_keep = energy.step(_tel(3000, cell_sleep=1, tx_power_pct=0, prb_util=0.14, cam_thr=0.0))
    assert [(m.targetParameter, m.targetValue) for m in m_keep] == [("CellSleep", 1)]

    # Meanwhile SLAGuard detects camera SLA violation and proposes CellSleep=0 + TxPower=100 -> direct conflict on CellSleep.
    m_guard = guard.step(_tel(3000, cell_sleep=1, tx_power_pct=0, prb_util=0.14, cam_thr=0.0))
    guard_params = {(m.targetParameter, m.targetValue) for m in m_guard}
    assert ("CellSleep", 0) in guard_params
    assert ("TxPower", 100) in guard_params

    # Next sleeping window exceeds max_sleep_windows=2 -> EnergySaver wakes with CellSleep=0, TxPower=60.
    m_wake = energy.step(_tel(4000, cell_sleep=1, tx_power_pct=0, prb_util=0.14, cam_thr=30.0))
    assert [(m.targetParameter, m.targetValue) for m in m_wake] == [("CellSleep", 0), ("TxPower", 60)]
