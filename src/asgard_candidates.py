"""Shared candidate-action construction for arbitrated arms (A1/A2/A3) and TA-SAM surrogate env."""

from __future__ import annotations

from typing import Dict, List, Optional, Sequence, Tuple

from asgard_cmf import E2ControlMessage

CAND_LABELS: Tuple[str, ...] = (
    "keep_current",
    "last_safe",
    "cmf_resolved",
    "only_sla_guard",
    "only_slicer",
    "only_energy_saver",
    "merged_all_proposals",
)
N_SLOTS = len(CAND_LABELS)
ACTION_KEYS: Tuple[str, ...] = (
    "tx_power_pct",
    "cell_sleep",
    "prb_alloc_pct",
    "dl_symbols_bp",
    "prb_priority_bp",
)


def apply_message_to_action(act: Dict[str, int], msg: E2ControlMessage) -> None:
    p = msg.targetParameter
    v = int(round(float(msg.targetValue)))
    if p == "TxPower":
        act["tx_power_pct"] = max(25, min(100, 5 * round(v / 5)))
    elif p == "CellSleep":
        act["cell_sleep"] = 1 if v != 0 else 0
        if act["cell_sleep"] == 1:
            act["tx_power_pct"] = 0
        elif act["tx_power_pct"] == 0:
            act["tx_power_pct"] = 100
    elif p == "PRBAllocation":
        act["prb_alloc_pct"] = max(10, min(100, v))
    elif p == "DLSymbols":
        act["dl_symbols_bp"] = max(1000, min(10000, v))
    elif p == "PRBPriority":
        act["prb_priority_bp"] = max(1000, min(10000, v))


def _key(act: Dict[str, int]) -> Tuple[int, ...]:
    return tuple(int(act[k]) for k in ACTION_KEYS)


def build_candidate_slots(
    *,
    cid: str,
    base_act: Dict[str, int],
    last_safe: Dict[str, int],
    guard_msgs: Sequence[E2ControlMessage],
    slicer_msgs: Sequence[E2ControlMessage],
    energy_msgs: Sequence[E2ControlMessage],
    resolved_msgs: Sequence[E2ControlMessage],
) -> List[Tuple[str, Dict[str, int], bool, bool]]:
    """Return N_SLOTS tuples (label, action, valid, is_cmf_resolved).

    `cmf_resolved` is prioritized before generic xApp combinations, and `is_cmf_resolved`
    is computed before deduplication so even if `cmf_resolved` coincides with `keep_current`
    or `last_safe`, the kept slot still carries `is_cmf_resolved=True`.
    """
    cmf_act = dict(base_act)
    for m in resolved_msgs:
        if m.targetCell == cid and m.status in {"applied", "modified"}:
            apply_message_to_action(cmf_act, m)
    cmf_key = _key(cmf_act)

    slots: List[Tuple[str, Dict[str, int], bool, bool]] = []
    seen = set()

    def push(label: str, act: Dict[str, int], present: bool) -> None:
        k = _key(act)
        valid = bool(present) and k not in seen
        if valid:
            seen.add(k)
        slots.append((label, dict(act), valid, k == cmf_key))

    push("keep_current", base_act, True)
    push("last_safe", last_safe, True)
    push("cmf_resolved", cmf_act, True)
    for label, grp in (
        ("only_sla_guard", guard_msgs),
        ("only_slicer", slicer_msgs),
        ("only_energy_saver", energy_msgs),
    ):
        act = dict(base_act)
        touched = False
        for m in grp:
            if m.targetCell == cid:
                apply_message_to_action(act, m)
                touched = True
        push(label, act, touched)

    merged = dict(base_act)
    for m in list(slicer_msgs) + list(energy_msgs) + list(guard_msgs):
        if m.targetCell == cid:
            apply_message_to_action(merged, m)
    push("merged_all_proposals", merged, True)
    return slots
