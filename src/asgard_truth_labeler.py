"""Independent offline ground-truth conflict labeler for ASGARD.

Strictly decoupled from CMF detectors (DCD/ICD/ImCD) and ARMD. Reads only:
  - proposed_messages.jsonl (raw xApp proposals with t_sim_ms and controlTimespan)
  - AsgardPerfStream1s.csv (and optional paired B0 baseline)
  - config/asgard_truth_interactions.json (verified causal KPI signs)

Labels per 1s simulated window and per DU:
  - truth_direct:   >=2 xApps write divergent values to same (targetCell, targetParameter) within controlTimespan
  - truth_indirect: >=2 xApps write distinct parameters on same targetCell within controlTimespan whose
                    directional effects on a shared KPI have opposite signs
  - truth_implicit: closed-loop causal chain observed: xApp A -> param_A -> KPI shift/degradation -> xApp B
"""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


ROOT = Path(__file__).resolve().parents[1]
TRUTH_INTERACTIONS_PATH = ROOT / "config" / "asgard_truth_interactions.json"


def _direction_sign(delta: float) -> int:
    if delta > 1e-9:
        return 1
    if delta < -1e-9:
        return -1
    return 0


def _param_delta(param: str, new_val: Any, prev_state: Dict[str, float]) -> float:
    val = float(new_val)
    defaults = {
        "TxPower": 100.0,
        "CellSleep": 0.0,
        "PRBAllocation": 50.0,
        "DLSymbols": 10000.0,
        "PRBPriority": 5000.0,
    }
    prev = float(prev_state.get(param, defaults.get(param, val)))
    return val - prev


def label_ground_truth(
    *,
    proposed_jsonl: Path,
    perf_csv: Path,
    out_csv: Path,
    baseline_perf_csv: Optional[Path] = None,
    interactions_path: Path = TRUTH_INTERACTIONS_PATH,
    implicit_horizon_ms: int = 15000,
) -> Dict[str, Any]:
    interactions = json.loads(interactions_path.read_text(encoding="utf-8"))["kpis"]
    proposals = [
        json.loads(line)
        for line in proposed_jsonl.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    perf_rows = list(csv.DictReader(perf_csv.open("r", encoding="utf-8")))
    b0_by_t: Dict[int, dict] = {}
    if baseline_perf_csv and baseline_perf_csv.is_file():
        for r in csv.DictReader(baseline_perf_csv.open("r", encoding="utf-8")):
            b0_by_t[int(r["t_sim_ms"])] = r

    # Index proposals by (t_sim_ms, targetCell)
    by_t_cell: Dict[Tuple[int, str], List[dict]] = {}
    for p in proposals:
        key = (int(p["t_sim_ms"]), str(p["targetCell"]))
        by_t_cell.setdefault(key, []).append(p)

    # Track per-cell state evolution independently of CMF resolution
    cell_param_state: Dict[str, Dict[str, float]] = {
        str(c): {"TxPower": 100.0, "CellSleep": 0.0, "PRBAllocation": 50.0, "DLSymbols": 10000.0, "PRBPriority": 5000.0}
        for c in (2, 3, 4)
    }
    active_window: Dict[str, List[dict]] = {str(c): [] for c in (2, 3, 4)}
    prev_perf: Optional[dict] = None
    labeled_rows: List[Dict[str, Any]] = []

    counts = {"direct": 0, "indirect": 0, "implicit": 0}

    for prow in perf_rows:
        t_ms = int(prow["t_sim_ms"])
        b0 = b0_by_t.get(t_ms)
        for cid in ("2", "3", "4"):
            cam_idx = int(cid) - 1
            thr = float(prow[f"cam{cam_idx}_thr_mbps"])
            p95 = float(prow[f"cam{cam_idx}_p95_ms"])
            prb = float(prow.get(f"du{cid}_prb_util", 0.0))

            # Prune expired active proposals
            active_window[cid] = [
                a for a in active_window[cid] if int(a["t_sim_ms"]) <= t_ms <= int(a["t_sim_ms"]) + int(a["controlTimespan"])
            ]

            new_props = by_t_cell.get((t_ms, cid), [])
            enriched_new: List[dict] = []
            for p in new_props:
                delta = _param_delta(p["targetParameter"], p["targetValue"], cell_param_state[cid])
                item = dict(p)
                item["_delta_sign"] = _direction_sign(delta)
                enriched_new.append(item)
                cell_param_state[cid][p["targetParameter"]] = float(p["targetValue"])

            pool = active_window[cid] + enriched_new

            # 1. Direct truth: >=2 distinct sources targeting same param with divergent value
            direct_flag = 0
            by_param: Dict[str, List[dict]] = {}
            for item in pool:
                by_param.setdefault(item["targetParameter"], []).append(item)
            for param_items in by_param.values():
                sources = {it["source"]: it["targetValue"] for it in param_items}
                if len(sources) >= 2 and len({str(v) for v in sources.values()}) >= 2:
                    direct_flag = 1
                    break

            # 2. Indirect truth: >=2 distinct sources targeting distinct params in same cell
            # with opposite causal sign on a shared KPI
            indirect_flag = 0
            for i in range(len(pool)):
                for j in range(i + 1, len(pool)):
                    a, b = pool[i], pool[j]
                    if a["source"] == b["source"] or a["targetParameter"] == b["targetParameter"]:
                        continue
                    sa = a.get("_delta_sign", 0)
                    sb = b.get("_delta_sign", 0)
                    if sa == 0 or sb == 0:
                        continue
                    for kpi_spec in interactions.values():
                        pmap = kpi_spec["parameters"]
                        pa, pb = a["targetParameter"], b["targetParameter"]
                        if pa in pmap and pb in pmap:
                            eff_a = sa * int(pmap[pa])
                            eff_b = sb * int(pmap[pb])
                            if eff_a * eff_b < 0:
                                indirect_flag = 1
                                break
                    if indirect_flag:
                        break
                if indirect_flag:
                    break

            # 3. Implicit truth: observed closed-loop chain A(t1) -> KPI shift/degrad -> B(t2)
            implicit_flag = 0
            evidence = ""
            kpi_degraded = thr < 25.0 or p95 > 100.0
            if b0 is not None:
                b0_thr = float(b0[f"cam{cam_idx}_thr_mbps"])
                if b0_thr > 0 and ((b0_thr - thr) / b0_thr) >= 0.10:
                    kpi_degraded = True
            prb_shifted = False
            if prev_perf is not None:
                prev_prb = float(prev_perf.get(f"du{cid}_prb_util", prb))
                if abs(prb - prev_prb) >= 0.015:
                    prb_shifted = True

            if (kpi_degraded or prb_shifted) and enriched_new:
                recent_prior = [
                    x
                    for x in by_t_cell_range(proposals, cid, max(0, t_ms - implicit_horizon_ms), t_ms - 1000)
                ]
                for b_msg in enriched_new:
                    for a_msg in recent_prior:
                        if a_msg["source"] != b_msg["source"] and a_msg["targetParameter"] != b_msg["targetParameter"]:
                            implicit_flag = 1
                            evidence = f"{a_msg['source']}({a_msg['targetParameter']}@{a_msg['t_sim_ms']})->KPI->{b_msg['source']}({b_msg['targetParameter']}@{t_ms})"
                            break
                    if implicit_flag:
                        break

            # Commit enriched new proposals into active window
            for item in enriched_new:
                active_window[cid] = [
                    x for x in active_window[cid]
                    if not (x["source"] == item["source"] and x["targetParameter"] == item["targetParameter"])
                ]
                active_window[cid].append(item)

            counts["direct"] += direct_flag
            counts["indirect"] += indirect_flag
            counts["implicit"] += implicit_flag
            labeled_rows.append(
                {
                    "t_sim_ms": t_ms,
                    "targetCell": cid,
                    "truth_direct": direct_flag,
                    "truth_indirect": indirect_flag,
                    "truth_implicit": implicit_flag,
                    "chain_evidence": evidence,
                }
            )
        prev_perf = prow

    out_csv.parent.mkdir(parents=True, exist_ok=True)
    with out_csv.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=["t_sim_ms", "targetCell", "truth_direct", "truth_indirect", "truth_implicit", "chain_evidence"],
        )
        writer.writeheader()
        writer.writerows(labeled_rows)

    return {"total_cell_windows": len(labeled_rows), "truth_counts": counts}


def by_t_cell_range(proposals: List[dict], cell_id: str, t_min: int, t_max: int) -> List[dict]:
    return [
        p
        for p in proposals
        if str(p["targetCell"]) == cell_id and t_min <= int(p["t_sim_ms"]) <= t_max
    ]


def compute_detection_metrics(truth_csv: Path, events_jsonl: Path) -> Dict[str, Any]:
    truth_rows = list(csv.DictReader(truth_csv.open("r", encoding="utf-8")))
    events = [
        json.loads(line)
        for line in events_jsonl.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]

    pred_sets: Dict[str, set[Tuple[int, str]]] = {"direct": set(), "indirect": set(), "implicit": set()}
    for ev in events:
        ctype = str(ev.get("conflictType", ""))
        if ctype in pred_sets:
            pred_sets[ctype].add((int(ev["t_sim_ms"]), str(ev.get("targetCell", ""))))

    metrics: Dict[str, Any] = {}
    for ctype in ("direct", "indirect", "implicit"):
        t_set = {
            (int(r["t_sim_ms"]), str(r["targetCell"]))
            for r in truth_rows
            if int(r[f"truth_{ctype}"]) == 1
        }
        p_set = pred_sets[ctype]
        tp = len(t_set & p_set)
        fp = len(p_set - t_set)
        fn = len(t_set - p_set)
        prec = tp / (tp + fp) if (tp + fp) > 0 else (1.0 if not t_set else 0.0)
        rec = tp / (tp + fn) if (tp + fn) > 0 else (1.0 if not p_set else 0.0)
        f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0
        metrics[ctype] = {
            "tp": tp,
            "fp": fp,
            "fn": fn,
            "precision": round(prec, 4),
            "recall": round(rec, 4),
            "f1": round(f1, 4),
            "truth_positives": len(t_set),
            "pred_positives": len(p_set),
        }
    return metrics
