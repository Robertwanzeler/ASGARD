import json
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from evaluate_cmf_asgard_same_input import build_report


def _database(path: Path, *, count: int = 2) -> None:
    conn = sqlite3.connect(path)
    conn.execute(
        """
        CREATE TABLE decisions_history (
            id INTEGER PRIMARY KEY,
            metric_snapshot_id INTEGER,
            snapshot_sequence_id TEXT,
            collection_event_stage_name TEXT,
            decision TEXT,
            energy_state TEXT,
            reason TEXT,
            rapp_cmf_result_json TEXT,
            selected_assistant TEXT,
            selected_proposal_json TEXT,
            proposal_applied_exactly INTEGER,
            economic_safety_isolated INTEGER
        )
        """
    )
    for index in range(1, count + 1):
        cmf_result = {
            "active": True,
            "classification": "direct",
            "resolution": "critical_service_priority",
            "resolution_applied": True,
            "asgard_counterfactual": {
                "decision": "BLOCKED",
                "action": "FULL_POWER_GUARD",
                "selected_assistant": "armd",
                "proposal_valid": True,
                "proposal_applied_exactly": True,
                "safety_isolated": False,
                "reason": "critical camera service",
            },
        }
        conn.execute(
            """INSERT INTO decisions_history VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                index,
                index,
                f"pdcp:{index}",
                "camera_overload",
                "BLOCKED",
                "POWER_DOWN",
                "CMF critical service guard",
                json.dumps(cmf_result),
                "armd",
                json.dumps({"valid": True, "verdict": "BLOCKED"}),
                1,
                0,
            ),
        )
    conn.commit()
    conn.close()


def test_report_compares_each_policy_on_the_same_snapshot(tmp_path):
    db_path = tmp_path / "rapp_data_lake.db"
    _database(db_path)

    report = build_report(db_path, expected_decisions=2)

    assert report["same_snapshot_interactions"] is True
    assert report["summary"]["cmf"]["conflicts_resolved"] == 2
    assert report["summary"]["asgard"]["valid_proposals"] == 2
    assert report["summary"]["decision_comparison"] == {
        "comparable_interactions": 2,
        "same_decision": 2,
        "different_decision": 0,
    }


def test_report_rejects_a_missing_interaction(tmp_path):
    db_path = tmp_path / "rapp_data_lake.db"
    _database(db_path, count=1)

    with pytest.raises(ValueError, match="esperadas 2 decisões; observadas 1"):
        build_report(db_path, expected_decisions=2)


def test_report_rejects_duplicate_snapshot_ids(tmp_path):
    db_path = tmp_path / "rapp_data_lake.db"
    _database(db_path)
    conn = sqlite3.connect(db_path)
    conn.execute(
        "UPDATE decisions_history SET snapshot_sequence_id = 'pdcp:1' WHERE id = 2"
    )
    conn.commit()
    conn.close()

    with pytest.raises(ValueError, match="snapshot repetido"):
        build_report(db_path, expected_decisions=2)
