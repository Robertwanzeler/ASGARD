#!/usr/bin/env python3
"""Compare CMF and ASGARD decisions recorded on the same real-PDCP snapshots."""

from __future__ import annotations

import argparse
import json
import sqlite3
from collections import Counter
from pathlib import Path
from typing import Any


def _json_object(value: Any, *, field: str, decision_id: int) -> dict[str, Any]:
    try:
        parsed = json.loads(str(value or "{}"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"decisão {decision_id}: JSON inválido em {field}") from exc
    if not isinstance(parsed, dict):
        raise ValueError(f"decisão {decision_id}: {field} não é objeto JSON")
    return parsed


def build_report(db_path: Path, expected_decisions: int = 20) -> dict[str, Any]:
    if expected_decisions < 1:
        raise ValueError("expected_decisions must be positive")
    if not db_path.is_file():
        raise ValueError(f"Data Lake ausente: {db_path}")

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT id, metric_snapshot_id, snapshot_sequence_id,
                   collection_event_stage_name, decision, energy_state, reason,
                   rapp_cmf_result_json, selected_assistant,
                   selected_proposal_json, proposal_applied_exactly,
                   economic_safety_isolated
            FROM decisions_history
            ORDER BY id
            """
        ).fetchall()
    except sqlite3.OperationalError as exc:
        raise ValueError(f"Data Lake sem campos pareados necessários: {exc}") from exc
    finally:
        conn.close()

    if len(rows) != expected_decisions:
        raise ValueError(
            f"esperadas {expected_decisions} decisões; observadas {len(rows)}"
        )

    interactions: list[dict[str, Any]] = []
    cmf_statuses: Counter[str] = Counter()
    asgard_winners: Counter[str] = Counter()
    matches = 0
    valid_asgard = 0
    exact_asgard = 0
    snapshot_ids: set[str] = set()

    for row in rows:
        decision_id = int(row["id"])
        snapshot_id = int(row["metric_snapshot_id"] or 0)
        sequence_id = str(row["snapshot_sequence_id"] or "")
        if snapshot_id <= 0 or not sequence_id:
            raise ValueError(f"decisão {decision_id}: snapshot PDCP real não associado")
        if sequence_id in snapshot_ids:
            raise ValueError(f"snapshot repetido: {sequence_id}")
        snapshot_ids.add(sequence_id)

        cmf = _json_object(
            row["rapp_cmf_result_json"],
            field="rapp_cmf_result_json",
            decision_id=decision_id,
        )
        asgard = cmf.get("asgard_counterfactual")
        if not isinstance(asgard, dict):
            raise ValueError(
                f"decisão {decision_id}: proposta contrafactual ASGARD ausente"
            )
        proposal = _json_object(
            row["selected_proposal_json"],
            field="selected_proposal_json",
            decision_id=decision_id,
        )

        cmf_decision = str(row["decision"] or "UNKNOWN").strip().upper()
        asgard_decision = str(asgard.get("decision") or "UNKNOWN").strip().upper()
        classification = str(cmf.get("classification") or "unknown")
        resolution = str(cmf.get("resolution") or "unknown")
        resolution_applied = bool(cmf.get("resolution_applied"))
        conflict_present = classification in {"direct", "indirect"}
        cmf_valid = (
            bool(cmf.get("active"))
            and resolution_applied
            if conflict_present
            else bool(cmf.get("active"))
            and classification == "none"
            and resolution == "baseline_unchanged"
        )
        cmf_status = (
            "resolved"
            if conflict_present and resolution_applied
            else "unresolved"
            if conflict_present
            else "no_conflict"
            if cmf_valid
            else "invalid"
        )
        cmf_statuses[cmf_status] += 1

        winner = str(row["selected_assistant"] or "")
        asgard_valid = bool(
            asgard.get("proposal_valid")
            and winner in {"armd", "ta_sam", "joint"}
            and proposal.get("valid")
        )
        asgard_applied = bool(row["proposal_applied_exactly"])
        safety_isolated = bool(row["economic_safety_isolated"])
        asgard_winners[winner or "none"] += 1
        valid_asgard += int(asgard_valid)
        exact_asgard += int(asgard_applied)

        same_decision = (
            cmf_decision == asgard_decision
            if cmf_valid and asgard_valid
            else None
        )
        matches += int(same_decision is True)
        interactions.append({
            "interaction": len(interactions) + 1,
            "decision_id": decision_id,
            "snapshot_id": snapshot_id,
            "snapshot_sequence_id": sequence_id,
            "scenario_stage": str(row["collection_event_stage_name"] or "unknown"),
            "cmf": {
                "decision": cmf_decision,
                "valid": cmf_valid,
                "status": cmf_status,
                "classification": classification,
                "resolution": resolution,
                "resolution_applied": resolution_applied,
                "reason": str(row["reason"] or ""),
            },
            "asgard": {
                "decision": asgard_decision,
                "action": str(asgard.get("action") or "UNKNOWN"),
                "winner": winner or "none",
                "proposal_valid": asgard_valid,
                "proposal_applied_exactly": asgard_applied,
                "safety_isolated": safety_isolated,
                "reason": str(asgard.get("reason") or ""),
            },
            "decisions_match": same_decision,
        })

    audit_path = db_path.parent / "cmf_conflict_intent_audit.jsonl"
    fixture_entries = 0
    if audit_path.is_file():
        fixture_entries = sum(
            1 for line in audit_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        )

    comparable = sum(
        1 for item in interactions
        if item["cmf"]["valid"] and item["asgard"]["proposal_valid"]
    )
    return {
        "schema": "greenran.cmf_asgard_same_input.v1",
        "run_dir": str(db_path.parent.resolve()),
        "expected_decisions": expected_decisions,
        "observed_decisions": len(interactions),
        "same_snapshot_interactions": len(snapshot_ids) == expected_decisions,
        "controlled_fixture_audit_entries": fixture_entries,
        "summary": {
            "cmf": {
                "valid_decisions": (
                    cmf_statuses["resolved"] + cmf_statuses["no_conflict"]
                ),
                "conflicts_resolved": cmf_statuses["resolved"],
                "conflicts_unresolved": cmf_statuses["unresolved"],
                "no_conflict": cmf_statuses["no_conflict"],
            },
            "asgard": {
                "valid_proposals": valid_asgard,
                "proposals_applied_exactly": exact_asgard,
                "safety_isolated": sum(
                    bool(item["asgard"]["safety_isolated"])
                    for item in interactions
                ),
                "winners": dict(sorted(asgard_winners.items())),
            },
            "decision_comparison": {
                "comparable_interactions": comparable,
                "same_decision": matches,
                "different_decision": comparable - matches,
            },
        },
        "interactions": interactions,
        "interpretation": (
            "Cada par usa o mesmo snapshot PDCP e a mesma rodada de intents. "
            "A decisão ASGARD é a proposta contrafactual capturada antes da "
            "arbitragem final standalone do CMF; confirmação nativa de atuação "
            "é uma medida separada."
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--expected-decisions", type=int, default=20)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = build_report(args.db.resolve(), args.expected_decisions)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({
        "output": str(args.output.resolve()),
        "observed_decisions": report["observed_decisions"],
        "same_snapshot_interactions": report["same_snapshot_interactions"],
        "summary": report["summary"],
    }, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
