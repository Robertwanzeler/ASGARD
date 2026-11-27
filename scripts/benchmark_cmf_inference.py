#!/usr/bin/env python3
"""Benchmark de latência do classificador e da resolução CMF.

Mede uma passagem por decisão: PMon e resolve_baseline_intents, que aplica a
classificação local por alvo/estado de serviço e a resolução CR.

Executa a implementação atual em modo standalone, alternando casos direct e
indirect controlados. Isto mede a lógica Python em processo, não uma simulação
de rede nem inferência de um modelo de IA.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from rapp_cmf_cd_agent import CMFCDAgent
from rapp_conflict_manager import RAppConflictManager

STAGES = (
    "pmon_note",
    "resolution_path",
    "full_cycle_e2e",
)


def _stats(samples_ms: list) -> dict:
    if not samples_ms:
        return {}
    ordered = sorted(samples_ms)
    pct = lambda p: ordered[min(len(ordered) - 1, int(p * len(ordered)))]
    return {
        "count": len(ordered),
        "mean_ms": statistics.mean(ordered),
        "min_ms": ordered[0],
        "p50_ms": pct(0.50),
        "p95_ms": pct(0.95),
        "p99_ms": pct(0.99),
        "max_ms": ordered[-1],
        "stdev_ms": statistics.stdev(ordered) if len(ordered) > 1 else 0.0,
    }


def _healthy():
    return {
        "pdcp_packet_loss_rate": 0.001,
        "throughput_mbps": 50.0,
        "pdcp_avg_latency_us": 800,
    }


def _degraded():
    return {
        "pdcp_packet_loss_rate": 0.02,
        "throughput_mbps": 5.0,
        "pdcp_avg_latency_us": 8000,
    }


def run_cycles(cd_agent, manager, n_cycles, degrade_every=5):
    """Run controlled direct/indirect decisions and time each stage."""
    s = {stage: [] for stage in STAGES}
    classifications = {"direct": 0, "indirect": 0, "none": 0}
    for i in range(n_cycles):
        direct = i % 2 == 0
        metric_degraded = (i % degrade_every) == 0
        metrics = _degraded() if metric_degraded else _healthy()
        decision = {
            "energy_saver": "CONDITIONAL",
            "action": "POWER_DOWN",
            "app2_metrics": {"available": True} if not direct else None,
            "priority_violation": (
                "APP2_MTC_CRITICAL" if not direct else ""
            ),
        }
        slicer_intent = {"STATE": "CRITICAL"} if direct else {"STATE": "NORMAL"}
        energy_intent = {"ACTION": "POWER_DOWN", "TARGET_DOMAIN": "camera"}
        cycle_started = time.perf_counter()

        t0 = time.perf_counter()
        cd_agent.note_network_observation("radio_capacity", metrics)
        s["pmon_note"].append((time.perf_counter() - t0) * 1000.0)

        t0 = time.perf_counter()
        result = manager.resolve_baseline_intents(
            slicer_intent,
            energy_intent,
            None,
            decision,
        )
        s["resolution_path"].append((time.perf_counter() - t0) * 1000.0)
        classifications[result["classification"]] += 1
        s["full_cycle_e2e"].append((time.perf_counter() - cycle_started) * 1000.0)
    return s, classifications


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cycles", type=int, default=2000)
    parser.add_argument("--out-root", default=str(ROOT / "runs"))
    parser.add_argument("--tag", default="20261110_local_rule")
    args = parser.parse_args()

    with tempfile.TemporaryDirectory(prefix="cmf_latency_") as temporary_dir:
        tmp = Path(temporary_dir)
        ledger = tmp / "ledger.db"
        os.environ["GREENRAN_STATE_DIR"] = str(tmp)
        os.environ["GREENRAN_CMF_LEDGER_DB"] = str(ledger)
        cd_agent = CMFCDAgent(ledger_db_path=str(ledger))
        try:
            manager = RAppConflictManager(
                "standalone",
                strategy="priority_service",
                cd_agent=cd_agent,
            )
            for _ in range(50):
                cd_agent.note_network_observation("radio_capacity", _healthy())
            run_cycles(cd_agent, manager, 50)
            samples_all, classification_counts = run_cycles(
                cd_agent, manager, args.cycles
            )
        finally:
            cd_agent.close()

    stats = {stage: _stats(samples) for stage, samples in samples_all.items()}
    e2e = stats["full_cycle_e2e"]
    result = {
        "schema": "greenran.cmf_latency_benchmark.v1",
        "mode": "current_local_rule_controlled_inputs",
        "cycles": args.cycles,
        "strategy": "priority_service",
        "classification_counts": classification_counts,
        "network_simulation": False,
        "model_inference": False,
        "python": sys.version.split()[0],
        "stages": stats,
        "decision_e2e": {
            "definition": (
                "PMon + current resolve_baseline_intents (local classification + CR)"
            ),
            "mean_ms": e2e["mean_ms"],
            "p50_ms": e2e["p50_ms"],
            "p95_ms": e2e["p95_ms"],
            "p99_ms": e2e["p99_ms"],
            "max_ms": e2e["max_ms"],
        },
        "run_tag": args.tag,
    }
    out_dir = Path(args.out_root) / f"cmf_latency_benchmark_{args.tag}"
    out_dir.mkdir(parents=True, exist_ok=True)
    name = "benchmark"
    (out_dir / f"{name}.json").write_text(json.dumps(result, indent=2))
    lines = [
        f"CMF latency benchmark — mode=current local rule cycles={args.cycles}",
        f"classifications: {classification_counts}",
    ]
    for stage, st in stats.items():
        if not st:
            continue
        lines.append(
            f"{stage:20s} mean={st['mean_ms']:8.3f}  p50={st['p50_ms']:8.3f}  "
            f"p95={st['p95_ms']:8.3f}  p99={st['p99_ms']:8.3f}  max={st['max_ms']:8.3f} ms"
        )
    (out_dir / f"{name}.txt").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    print(f"artifacts: {out_dir}/{{benchmark*.json,benchmark*.txt}}")


if __name__ == "__main__":
    main()
