import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from cmf_conflict_intent_feeder import write_intents


def test_feeder_emits_conflicting_power_down_and_critical_camera_intent(tmp_path):
    intents = write_intents(
        tmp_path,
        {
            "collection_event_stage_name": "camera_overload",
            "app1_camera_override": {
                "critical_cameras": 1,
                "throughput_mbps": 18.0,
                "latency_ms": 86.0,
            },
            "vehicle_override": {"medium_risk_vehicles": 0, "ego_latency_ms": 8.0},
        },
    )

    assert intents == {
        "stage": "camera_overload",
        "camera_state": "CRITICAL",
        "vehicle_state": "ALLOWED",
        "energy_action": "POWER_DOWN",
        "energy_target": "camera",
    }
    energy = (tmp_path / "xapp_intents" / "energy_saver.txt").read_text()
    slicer = (tmp_path / "xapp_intents" / "slicer.txt").read_text()
    assert "ACTION=POWER_DOWN" in energy
    assert "SOURCE=controlled_conflict_test_fixture" in energy
    assert "STATE=CRITICAL" in slicer
    assert "TARGET_DOMAIN=camera" in slicer


def test_feeder_warns_on_camera_warning_and_vehicle_critical(tmp_path):
    result = write_intents(
        tmp_path,
        {
            "collection_event_stage_name": "mixed_overload",
            "app1_camera_override": {
                "critical_cameras": 0,
                "throughput_mbps": 27.4,
                "latency_ms": 72.0,
            },
            "vehicle_override": {
                "high_risk_vehicles": 1,
                "ego_latency_ms": 122.0,
                "ego_packet_loss_percent": 6.4,
            },
        },
    )

    assert result["camera_state"] == "WARNING"
    assert result["vehicle_state"] == "CRITICAL"


def test_feeder_updates_intents_on_stage_changes(tmp_path):
    control = {
        "collection_event_stage_name": "baseline_healthy",
        "app1_camera_override": {
            "critical_cameras": 0,
            "throughput_mbps": 32.0,
            "latency_ms": 18.0,
        },
        "vehicle_override": {"medium_risk_vehicles": 0, "ego_latency_ms": 8.0},
    }
    write_intents(tmp_path, control)
    control["collection_event_stage_name"] = "camera_overload"
    control["app1_camera_override"] = {
        "critical_cameras": 1,
        "throughput_mbps": 18.0,
        "latency_ms": 86.0,
    }
    write_intents(tmp_path, control)

    slicer = (tmp_path / "xapp_intents" / "slicer.txt").read_text()
    audit = tmp_path / "xapp_intents" / "vehicle_control.txt"
    assert "STAGE=camera_overload" in slicer
    assert "STATE=CRITICAL" in slicer
    assert audit.exists()
