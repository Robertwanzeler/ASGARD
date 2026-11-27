from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock

from src import rapp_xapp_manager
from src.rapp_xapp_manager import XAppManager


def test_cleanup_preserves_campaign_supervised_tasam_actuator(
    tmp_path: Path, monkeypatch
):
    actuator_pid = tmp_path / "xapp_tasam_actuator.pid"
    energy_pid = tmp_path / "xapp_energy_saver.pid"
    actuator_pid.write_text("4101")
    energy_pid.write_text("4102")
    monkeypatch.setattr(
        rapp_xapp_manager,
        "XAPP_PID_PATHS",
        {
            "tasam_actuator": str(actuator_pid),
            "energy_saver": str(energy_pid),
        },
    )
    monkeypatch.setenv("GREENRAN_CLEAN_SCOPE", "instance")
    monkeypatch.setenv("GREENRAN_TASAM_REQUIRE_E2_READY_BEFORE_RAPP", "1")
    killed = []
    monkeypatch.setattr(
        rapp_xapp_manager.os,
        "kill",
        lambda pid, sig: killed.append((pid, sig)),
    )
    manager = object.__new__(XAppManager)
    manager._stop_tasam_actuator_child = Mock()

    manager.cleanup_zombies()

    assert killed == [(4102, rapp_xapp_manager.signal.SIGKILL)]
    assert actuator_pid.read_text() == "4101"
    assert not energy_pid.exists()
    manager._stop_tasam_actuator_child.assert_not_called()
