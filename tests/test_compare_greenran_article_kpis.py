import json
from pathlib import Path

import pytest

from scripts.compare_greenran_article_kpis import (
    _association_crosscheck,
    _ping_pong_count,
    build_comparison,
    evaluate_run,
)


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def test_evaluate_run_computes_six_kpi_equivalents(tmp_path):
    evidence = tmp_path / "run" / "ns3_energy"
    _write(
        evidence / "DlPdcpStats.txt",
        "% start end CellId IMSI RNTI LCID nTxPDUs TxBytes nRxPDUs RxBytes delay stdDev min max\n"
        "0 1 2 1 1 3 10 4000000 10 4000000 0.01 0 0 0\n"
        "0 1 2 2 2 3 10 10000 10 10000 0.2 0 0 0\n"
        "0 1 2 3 3 3 10 10000 8 8000 0.05 0 0 0\n",
    )
    _write(
        evidence / "EnbSchedCellLoadSummary.csv",
        "WindowStartSeconds,WindowEndSeconds,CellId,ComponentCarrierId,DataSymbols,AvailableSymbols\n"
        "0,1,2,0,50,100\n",
    )
    _write(
        evidence / "E2NodeManifest.json",
        json.dumps({"nodes": [{"cell_id": 2}, {"cell_id": 3}, {"cell_id": 4}]}),
    )
    _write(
        evidence / "ArticleKpiRlfTrace.csv",
        "TimeSeconds,Imsi,CellId,LastSinrValue\n0.5,2,2,-3.0\n",
    )
    _write(
        evidence / "ArticleKpiRrcRejectTrace.csv",
        "TimeSeconds,Imsi,CellId,Rnti\n0.1,2,2,8\n0.2,3,2,9\n",
    )
    _write(
        evidence / "ArticleKpiHandoverTrace.csv",
        "TimeSeconds,Imsi,SourceCellId,TargetCellId,Rnti\n"
        "1,3,2,3,3\n4,3,3,2,3\n10,3,2,4,3\n",
    )
    config = {
        "ns3": {"total_ues": 3, "camera_imsis": [1]},
        "apps": {
            "app1": {"throughput_target_mbps": 25, "latency_violation_ms": 80},
            "app2": {
                "sensor_imsi_range": [2, 2],
                "delivery_target_percent": 95,
                "latency_limit_ms": 500,
            },
            "app3": {"vehicle_imsi_range": [3, 3]},
        },
    }

    result = evaluate_run(tmp_path / "run", config)

    assert result["metrics"]["average_bs_load_percent"] == pytest.approx(100 / 6)
    assert result["metrics"]["user_satisfaction_percent"] == pytest.approx(200 / 3)
    assert result["metrics"]["rrc_connection_rejections"] == 2
    assert result["metrics"]["radio_link_failures"] == 1
    assert result["metrics"]["successful_handovers"] == 3
    assert result["metrics"]["ping_pong_handovers"] == 1
    assert result["details"]["user_satisfaction"]["by_service"] == {
        "camera": {
            "satisfied_ues": 1,
            "expected_ues": 1,
            "satisfaction_percent": 100.0,
        },
        "sensor": {
            "satisfied_ues": 1,
            "expected_ues": 1,
            "satisfaction_percent": 100.0,
        },
        "vehicle": {
            "satisfied_ues": 0,
            "expected_ues": 1,
            "satisfaction_percent": 0.0,
        },
    }


def test_evaluate_run_requires_complete_event_sources(tmp_path):
    evidence = tmp_path / "run" / "ns3_energy"
    _write(
        evidence / "DlPdcpStats.txt",
        "% start end CellId IMSI RNTI LCID nTxPDUs TxBytes nRxPDUs RxBytes delay\n"
        "0 1 2 1 1 3 1 1000 1 1000 0.01\n",
    )
    _write(
        evidence / "EnbSchedCellLoadSummary.csv",
        "WindowStartSeconds,WindowEndSeconds,CellId,ComponentCarrierId,DataSymbols,AvailableSymbols\n"
        "0,1,2,0,1,14\n",
    )
    _write(evidence / "E2NodeManifest.json", json.dumps({"nodes": [{"cell_id": 2}]}))
    config = {
        "ns3": {"total_ues": 1, "camera_imsis": [1]},
        "apps": {
            "app1": {"throughput_target_mbps": 1, "latency_violation_ms": 80},
            "app2": {"sensor_imsi_range": [2, 1], "delivery_target_percent": 95, "latency_limit_ms": 500},
            "app3": {"vehicle_imsi_range": [3, 2]},
        },
    }

    with pytest.raises(FileNotFoundError, match="ArticleKpiHandoverTrace.csv"):
        evaluate_run(tmp_path / "run", config)


def test_evaluate_run_rejects_event_traces_with_incomplete_headers(tmp_path):
    evidence = tmp_path / "run" / "ns3_energy"
    _write(
        evidence / "DlPdcpStats.txt",
        "% start end CellId IMSI RNTI LCID nTxPDUs TxBytes nRxPDUs RxBytes delay\n"
        "0 1 2 1 1 3 1 1000 1 1000 0.01\n",
    )
    _write(
        evidence / "EnbSchedCellLoadSummary.csv",
        "WindowStartSeconds,WindowEndSeconds,CellId,ComponentCarrierId,DataSymbols,AvailableSymbols\n"
        "0,1,2,0,1,14\n",
    )
    _write(evidence / "E2NodeManifest.json", json.dumps({"nodes": [{"cell_id": 2}]}))
    _write(evidence / "ArticleKpiRlfTrace.csv", "TimeSeconds,Imsi,CellId,LastSinrValue\n")
    _write(evidence / "ArticleKpiRrcRejectTrace.csv", "TimeSeconds,Imsi,CellId,Rnti\n")
    _write(evidence / "ArticleKpiHandoverTrace.csv", "TimeSeconds,Imsi\n")
    config = {
        "ns3": {"total_ues": 1, "camera_imsis": [1]},
        "apps": {
            "app1": {"throughput_target_mbps": 1, "latency_violation_ms": 80},
            "app2": {"sensor_imsi_range": [2, 1], "delivery_target_percent": 95, "latency_limit_ms": 500},
            "app3": {"vehicle_imsi_range": [3, 2]},
        },
    }

    with pytest.raises(ValueError, match="Invalid KPI trace header"):
        evaluate_run(tmp_path / "run", config)


def test_build_comparison_rejects_unaligned_scheduler_window():
    run = {
        "measurement_window_s": {"start": 1.0, "end": 2.0},
        "scheduler_window_s": {"start": 0.0, "end": 2.0},
    }

    with pytest.raises(ValueError, match="Scheduler and PDCP KPI measurement windows"):
        build_comparison(run, run)


def test_build_comparison_records_configured_warmup():
    run = {
        "measurement_window_s": {"start": 10.0, "end": 60.0},
        "scheduler_window_s": {"start": 10.0, "end": 60.0},
        "metrics": {
            "average_bs_load_percent": 10.0,
            "user_satisfaction_percent": 100.0,
            "rrc_connection_rejections": 0,
            "radio_link_failures": 0,
            "successful_handovers": 0,
            "ping_pong_handovers": 0,
        },
    }

    comparison = build_comparison(run, run, warmup_seconds=10.0)

    assert comparison["campaign"]["warmup_seconds"] == 10.0
    assert comparison["campaign"]["comparison_window_s"] == {"start": 10.0, "end": 60.0}


def test_ping_pong_uses_pre_window_handover_as_context():
    events = [(0.8, 7, 2, 3), (1.2, 7, 3, 2)]

    assert _ping_pong_count(events, 1.0, 2.0) == 1


def test_association_crosscheck_uses_pre_window_membership_as_context(tmp_path):
    path = tmp_path / "TasamAssociationTrace.csv"
    _write(
        path,
        "Time,CellId,Rnti,Imsi,ObservationKind\n"
        "0.1,2,1,7,rrc_context_membership\n"
        "0.1,2,,,cell_snapshot\n"
        "1.0,2,,,cell_snapshot\n"
        "2.0,2,,,cell_snapshot\n",
    )

    evidence = _association_crosscheck(path, 1.0, 2.0)

    assert evidence["available"] is True
    assert evidence["association_membership_rows"] == 1
    assert evidence["association_membership_rows_in_measurement_window"] == 0
    assert evidence["ue_cell_transition_count"] == 0
    assert evidence["cell_snapshot_window_s"] == {"start": 1.0, "end": 2.0}
