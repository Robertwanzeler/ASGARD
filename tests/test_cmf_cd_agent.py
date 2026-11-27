import sys
import os
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from rapp_cmf_cd_agent import CMFCDAgent
from rapp_conflict_manager import RAppConflictManager, VALID_CMF_STRATEGIES


@pytest.fixture()
def cd_agent(tmp_path, monkeypatch):
    monkeypatch.setenv("GREENRAN_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("GREENRAN_CMF_LEDGER_DB", str(tmp_path / "ledger.db"))
    return CMFCDAgent(ledger_db_path=tmp_path / "ledger.db")


def _healthy_metrics():
    return {
        "pdcp_packet_loss_rate": 0.001,
        "throughput_mbps": 50.0,
        "pdcp_avg_latency_us": 800,
    }


def _degraded_metrics():
    return {
        "pdcp_packet_loss_rate": 0.02,
        "throughput_mbps": 5.0,
        "pdcp_avg_latency_us": 8000,
    }


def test_agent_uses_own_ledger_and_exports_streams(cd_agent, tmp_path):
    cd_agent.observe_control_message(
        source="rapp.energy_intents",
        control_target="sensor",
        parameters={"energy_action": "POWER_DOWN"},
        verdict="blocked",
        cycle=1,
    )
    assert os.path.isfile(str(cd_agent.ledger_db_path))
    assert (tmp_path / "cmf_observed_events.jsonl").is_file()


def test_dcd_detects_direct_conflict_on_same_parameter(cd_agent, tmp_path):
    cd_agent.observe_control_message(
        source="energy_saving.rapp",
        control_target="shared_radio",
        parameters={"power_percent": 100},
        verdict="allowed",
        cycle=1,
    )
    conflicts = cd_agent.detect_direct(
        "rapp.energy_policy", "shared_radio", {"power_percent": 50}
    )
    assert len(conflicts) == 1
    assert conflicts[0]["type"] == "direct"
    assert (tmp_path / "cmf_observed_events.jsonl").is_file()


def test_direct_classification_does_not_compare_parameter_values(cd_agent):
    cd_agent.observe_control_message(
        source="xapp.vehicle_control",
        control_target="shared_radio",
        parameters={"power_percent": 100},
        cycle=1,
    )
    conflicts = cd_agent.detect_direct(
        "rapp.energy_policy", "shared_radio", {"power_percent": 100}
    )
    assert len(conflicts) == 1
    assert conflicts[0]["type"] == "direct"


def test_icd_detects_conflict_via_parameter_group(cd_agent):
    cd_agent.observe_control_message(
        source="rapp.energy_intents",
        control_target="camera",
        parameters={
            "energy_action": "POWER_DOWN",
            "_effect": "increase_capacity",
        },
        verdict="allowed",
        cycle=1,
    )
    conflicts = cd_agent.detect_indirect(
        "rapp.energy_policy",
        {"power_percent": 50, "_effect": "decrease_capacity"},
    )
    assert len(conflicts) == 1
    assert conflicts[0]["type"] == "indirect"
    assert conflicts[0]["parameter_group"] == "radio_capacity"
    assert conflicts[0]["ledger_source"] == "rapp.energy_intents"


def test_icd_detects_other_parameters_in_same_group(cd_agent):
    cd_agent.observe_control_message(
        source="rapp.energy_intents",
        control_target="camera",
        parameters={
            "energy_action": "POWER_DOWN",
        },
        cycle=1,
    )
    conflicts = cd_agent.detect_indirect(
        "rapp.energy_policy",
        {"power_percent": 50},
    )
    assert len(conflicts) == 1
    assert conflicts[0]["type"] == "indirect"
    assert conflicts[0]["parameter_group"] == "radio_capacity"


def test_pmon_flags_degradation_after_median_baseline(cd_agent):
    for _ in range(40):
        cd_agent.note_network_observation("radio_capacity", _healthy_metrics())
    degradations = cd_agent.note_network_observation(
        "radio_capacity", _degraded_metrics()
    )
    metrics = {item["metric"] for item in degradations}
    assert "pdcp_packet_loss_rate" in metrics
    assert "throughput_mbps" in metrics
    assert "pdcp_avg_latency_us" in metrics


def test_imcd_breaches_threshold_and_reports_single_cycle(cd_agent):
    for _ in range(40):
        cd_agent.note_network_observation("radio_capacity", _healthy_metrics())
    cd_agent.observe_control_message(
        source="rapp.energy_intents",
        control_target="sensor",
        parameters={"energy_action": "POWER_DOWN"},
        verdict="blocked",
        cycle=41,
    )
    for _ in range(2):
        cd_agent.note_network_observation("radio_capacity", _degraded_metrics())
    assert cd_agent.drain_implicit_conflicts() == []
    cd_agent.note_network_observation("radio_capacity", _degraded_metrics())
    drained = cd_agent.drain_implicit_conflicts()
    assert len(drained) == 1
    assert drained[0]["type"] == "implicit"
    assert drained[0]["count"] == 3
    assert cd_agent.drain_implicit_conflicts() == []


def test_pmon_counter_counts_cycle_not_each_kpi(cd_agent):
    for _ in range(40):
        cd_agent.note_network_observation("radio_capacity", _healthy_metrics())
    cd_agent.observe_control_message(
        source="rapp.energy_intents",
        control_target="sensor",
        parameters={"energy_action": "POWER_DOWN"},
        verdict="blocked",
        cycle=41,
    )
    cd_agent.note_network_observation("radio_capacity", _degraded_metrics())
    assert cd_agent.drain_implicit_conflicts() == []
    cd_agent.note_network_observation("radio_capacity", _degraded_metrics())
    assert cd_agent.drain_implicit_conflicts() == []


def test_strategy_matrix_on_direct_conflict(tmp_path):
    base_decision = {
        "energy_saver": "CONDITIONAL",
        "cycle": 1,
        "app2_metrics": {"available": True},
        "priority_violation": "APP2_MTC_CRITICAL",
    }
    energy = {"ACTION": "POWER_DOWN", "TARGET_DOMAIN": "sensor"}
    expected = {
        "priority_service": (
            "direct",
            "critical_service_priority",
            "blocked",
            "BLOCKED",
        ),
        "priority_energy": (
            "direct",
            "priority_energy_allowed",
            "allowed",
            "CONDITIONAL",
        ),
    }
    for strategy, (classification, resolution, verdict, saver) in expected.items():
        cd_agent = CMFCDAgent(ledger_db_path=tmp_path / f"{strategy}.db")
        manager = RAppConflictManager(
            "standalone",
            strategy=strategy,
            cd_agent=cd_agent,
        )
        decision = dict(base_decision)
        result = manager.resolve_baseline_intents(
            {"STATE": "NORMAL"},
            energy,
            {
                "XAPP": "vehicle_control",
                "ACTION": "FULL_POWER",
                "STATE": "CRITICAL",
                "TIMESTAMP": strategy,
            },
            decision,
        )
        assert manager.strategy == strategy
        assert result["classification"] == classification
        assert result["resolution"] == resolution
        assert result["verdict"] == verdict
        assert decision["energy_saver"] == saver
        cd_agent.close()


def test_invalid_strategy_rejected():
    with pytest.raises(ValueError):
        RAppConflictManager("standalone", strategy="bogus", use_cd_agent=False)
    assert VALID_CMF_STRATEGIES == {
        "disabled",
        "priority_service",
        "priority_energy",
    }


def test_disabled_strategy_detects_but_never_modifies_decision(tmp_path):
    decision = {
        "energy_saver": "CONDITIONAL",
        "cycle": 1,
        "app2_metrics": {"available": True},
        "priority_violation": "APP2_MTC_CRITICAL",
    }
    energy = {"ACTION": "POWER_DOWN", "TARGET_DOMAIN": "sensor"}
    manager = RAppConflictManager(
        "standalone",
        strategy="disabled",
        cd_agent=CMFCDAgent(ledger_db_path=tmp_path / "disabled-strategy-ledger.db"),
    )
    result = manager.resolve_baseline_intents(
        {"STATE": "NORMAL"},
        energy,
        {"XAPP": "vehicle_control", "ACTION": "FULL_POWER", "TIMESTAMP": 1},
        decision,
    )
    assert result["classification"] == "direct"
    assert result["resolution"] == "disabled_no_resolution"
    assert result["verdict"] == "allowed"
    assert decision["energy_saver"] == "CONDITIONAL"
    assert decision.get("action") != "FULL_POWER_GUARD"
    manager.cd_agent.close()


def test_default_strategy_preserves_priority_service_contract():
    manager = RAppConflictManager("standalone", use_cd_agent=False)
    assert manager.strategy == "priority_service"


def test_standalone_manager_consumes_pmon_env_overrides(tmp_path, monkeypatch):
    monkeypatch.setenv("GREENRAN_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("GREENRAN_CMF_LEDGER_DB", str(tmp_path / "ledger.db"))
    monkeypatch.setenv("GREENRAN_CMF_IMCD_THRESHOLD", "7")
    monkeypatch.setenv("GREENRAN_CMF_PMON_WINDOW", "120")
    monkeypatch.setenv("GREENRAN_CMF_PMON_DEGRADATION_PCT", "40")
    manager = RAppConflictManager("standalone")
    assert manager.cd_agent is not None
    assert manager.cd_agent.imcd_threshold == 7
    assert manager.cd_agent.effective_window_s == 120.0
    assert manager.cd_agent.pmon_degradation_pct == 40.0
