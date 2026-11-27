import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from rapp_conflict_manager import RAppConflictManager
from rapp_cmf_cd_agent import CMFCDAgent


def test_direct_conflict_detects_disagreement_on_same_resource_intent():
    manager = RAppConflictManager("cooperative")

    result = manager.analyze(
        {"resource_allocation": {"r_ran": 0.6}},
        {"resource_allocation": {"r_ran": 0.4}},
    )

    assert result["classification"] == "direct"
    assert result["conflicts"] == [{
        "type": "direct",
        "parameter": "radio_capacity.r_ran",
        "armd_value": 0.6,
        "tasam_value": 0.4,
    }]
    assert result["resolution"] == "cooperative_hierarchy"
    assert result["resolution_applied"] is False


def test_indirect_conflict_detects_power_and_resource_envelope_intents():
    manager = RAppConflictManager("shadow")

    result = manager.analyze(
        {"energy_advice": {"power_percent": 70}},
        {"resource_allocation": {"r_ran": 0.6}},
    )

    assert result["classification"] == "indirect"
    assert result["conflicts"][0]["parameter"] == "radio_capacity.shared_envelope"
    assert result["resolution"] == "judge_unchanged"


def test_equal_intents_are_not_a_conflict():
    manager = RAppConflictManager("cooperative")

    result = manager.analyze(
        {"action": "maintain", "resource_allocation": {"r_ran": 0.6}},
        {"action": "MAINTAIN", "resource_allocation": {"r_ran": 0.6}},
    )

    assert result["classification"] == "none"
    assert result["conflicts"] == []


def test_disabled_mode_does_not_inspect_or_resolve_proposals():
    result = RAppConflictManager().analyze(
        {"action": "reduce"},
        {"action": "maintain"},
    )

    assert result["active"] is False
    assert result["classification"] == "none"
    assert result["resolution"] == "unchanged"


def test_invalid_mode_is_rejected():
    with pytest.raises(ValueError, match="invalid CMF mode"):
        RAppConflictManager("automatic")


def _standalone_manager(tmp_path, strategy="priority_service"):
    cd_agent = CMFCDAgent(ledger_db_path=tmp_path / f"{strategy}.db")
    return RAppConflictManager(
        "standalone",
        strategy=strategy,
        cd_agent=cd_agent,
    )


def _slicer_intent(state, action="ALLOCATE_PRB", prb="100%", timestamp=1):
    return {
        "XAPP": "slicer",
        "STATE": state,
        "ACTION": action,
        "PRB_ALLOCATION": prb,
        "TIMESTAMP": timestamp,
    }


def test_standalone_cmf_classifies_critical_camera_state_as_indirect(tmp_path):
    decision = {
        "energy_saver": "ALLOWED",
        "action": "POWER_DOWN",
        "reason": "baseline",
    }

    manager = _standalone_manager(tmp_path)
    result = manager.resolve_baseline_intents(
        _slicer_intent("CRITICAL"),
        {"ACTION": "POWER_DOWN"},
        None,
        decision,
    )

    assert result["active"] is True
    assert result["classification"] == "indirect"
    assert result["conflicts"][0]["target_domain"] == "shared_radio"
    assert result["conflicts"][0]["affected_services"] == ["camera"]
    assert result["resolution"] == "critical_service_priority"
    assert result["resolution_applied"] is True
    assert decision["energy_saver"] == "BLOCKED"
    assert decision["action"] == "FULL_POWER_GUARD"
    assert decision["effective_policy_source"] == "cmf_standalone"
    manager.cd_agent.close()


def test_standalone_cmf_requires_an_energy_reduction_intent(tmp_path):
    manager = _standalone_manager(tmp_path)
    result = manager.resolve_baseline_intents(
        _slicer_intent("CRITICAL"),
        None,
        None,
        {"energy_saver": "ALLOWED", "action": "POWER_DOWN"},
    )

    assert result["classification"] == "none"
    assert result["resolution"] == "baseline_unchanged"
    manager.cd_agent.close()


def test_standalone_cmf_classifies_matching_service_target_as_direct(tmp_path):
    decision = {"energy_saver": "ALLOWED", "action": "POWER_DOWN"}

    manager = _standalone_manager(tmp_path)
    result = manager.resolve_baseline_intents(
        None,
        {"ACTION": "POWER_DOWN", "TARGET_DOMAIN": "vehicle"},
        {
            "XAPP": "vehicle_control",
            "ACTION": "FULL_POWER",
            "STATE": "CRITICAL",
            "TIMESTAMP": 1,
        },
        decision,
    )

    assert result["classification"] == "direct"
    assert decision["energy_saver"] == "BLOCKED"
    manager.cd_agent.close()


def test_standalone_cmf_uses_service_state_for_indirect_classification(tmp_path):
    manager = _standalone_manager(tmp_path)
    warning_decision = {"energy_saver": "ALLOWED", "action": "POWER_DOWN"}

    result = manager.resolve_baseline_intents(
        {"STATE": "WARNING"},
        {"ACTION": "POWER_DOWN"},
        {"XAPP": "vehicle_control", "ACTION": "MONITOR", "STATE": "NORMAL"},
        warning_decision,
    )

    assert result["classification"] == "indirect"
    assert result["resolution"] == "warning_service_guard"
    assert result["resolution_applied"] is True
    assert warning_decision["energy_saver"] == "CONDITIONAL"
    manager.cd_agent.close()


def test_standalone_cmf_prioritizes_critical_service_after_indirect_conflict(tmp_path):
    decision = {"energy_saver": "BLOCKED", "action": "FULL_POWER"}

    manager = _standalone_manager(tmp_path)
    result = manager.resolve_baseline_intents(
        _slicer_intent("CRITICAL", action="RELEASE_RESOURCES", prb="25%"),
        {"ACTION": "POWER_DOWN"},
        None,
        decision,
    )

    assert result["classification"] == "indirect"
    assert result["resolution_applied"] is True
    assert result["resolution"] == "critical_service_priority"
    assert decision["energy_saver"] == "BLOCKED"
    assert decision["action"] == "FULL_POWER_GUARD"
    manager.cd_agent.close()


def test_standalone_cmf_guards_warning_during_baseline_eco_reduction(tmp_path):
    cd_agent = CMFCDAgent(ledger_db_path=tmp_path / "warning.db")
    manager = RAppConflictManager("standalone", cd_agent=cd_agent)
    decision = {"energy_saver": "ALLOWED", "action": "POWER_DOWN_ECO"}

    result = manager.resolve_baseline_intents(
        _slicer_intent("WARNING", timestamp=2),
        {"ACTION": "POWER_DOWN"},
        None,
        decision,
    )

    assert result["classification"] == "indirect"
    assert result["resolution"] == "warning_service_guard"
    assert result["resolution_applied"] is True
    assert decision["energy_saver"] == "CONDITIONAL"
    assert decision["action"] == "CONDITIONAL_REDUCE"
    assert decision["reason"].startswith("CMF indirect service-state conflict;")
    cd_agent.close()


def test_standalone_cmf_classifies_sensor_target_as_direct(tmp_path):
    decision = {
        "energy_saver": "ALLOWED",
        "action": "POWER_DOWN",
        "priority_violation": "APP2_MTC_CRITICAL",
        "app2_metrics": {"available": True},
    }

    manager = _standalone_manager(tmp_path)
    result = manager.resolve_baseline_intents(
        None, {"ACTION": "POWER_DOWN", "TARGET_DOMAIN": "sensor"}, None, decision
    )

    assert result["classification"] == "direct"
    assert decision["energy_saver"] == "BLOCKED"
    manager.cd_agent.close()


def test_standalone_cmf_classifies_warning_sensor_as_indirect(tmp_path):
    decision = {
        "energy_saver": "ALLOWED",
        "action": "POWER_DOWN",
        "priority_violation": "APP2_MTC_WARNING",
        "app2_metrics": {"available": True},
    }

    manager = _standalone_manager(tmp_path)
    result = manager.resolve_baseline_intents(
        None, {"ACTION": "POWER_DOWN"}, None, decision
    )

    assert result["classification"] == "indirect"
    assert result["resolution"] == "warning_service_guard"
    assert decision["energy_saver"] == "CONDITIONAL"
    manager.cd_agent.close()
