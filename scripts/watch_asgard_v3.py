#!/usr/bin/env python3
"""Live read-only monitor for ASGARD Gate G3 v3 pipeline (rounds, selection, pilot)."""

from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _last_t_sim_ms(perf_csv: Path) -> int:
    if not perf_csv.is_file():
        return 0
    lines = [l for l in perf_csv.read_text(encoding="utf-8", errors="ignore").splitlines() if l.strip()]
    if len(lines) <= 1:
        return 0
    try:
        return int(lines[-1].split(",")[0])
    except Exception:
        return 0


def _scan_stage(name: str, folder: Path, expected: int, sim_ms: int = 120000) -> None:
    if not folder.exists():
        print(f"  {name:<26} [aguardando inicio]")
        return
    done = 0
    running = []
    for sub in sorted(folder.iterdir()):
        if not sub.is_dir():
            continue
        m = sub / "manifest.json"
        if m.is_file():
            try:
                if json.loads(m.read_text()).get("status") == "OK":
                    done += 1
                    continue
            except Exception:
                pass
        perf = sub / "ns3_energy" / "AsgardPerfStream1s.csv"
        if perf.is_file():
            t = _last_t_sim_ms(perf)
            running.append(f"{sub.name}:{t // 1000}/{sim_ms // 1000}s")
    run_str = ", ".join(running) if running else "-"
    print(f"  {name:<26} concluidos={done:>2}/{expected:<2} | em execucao: {run_str}")


def main() -> int:
    print(f"=== ASGARD Gate G3 v3 — Monitor ao Vivo ({datetime.now().strftime('%H:%M:%S')}) ===")
    _scan_stage("1. Round 1 (train)", ROOT / "runs" / "g3_rounds_v3" / "round1", 20)
    _scan_stage("2. Round 2 (train)", ROOT / "runs" / "g3_rounds_v3" / "round2", 20)
    _scan_stage("3. Selecao (val[0..1])", ROOT / "runs" / "g3_selection_v3", 6)
    _scan_stage("4. Piloto (val[:5] 7x5+2)", ROOT / "runs" / "g3_pilot_v3", 37)

    log = ROOT / "runs" / "g3_v3_pipeline.log"
    if log.is_file():
        print("\n--- Ultimas linhas de runs/g3_v3_pipeline.log ---")
        lines = log.read_text(encoding="utf-8", errors="ignore").splitlines()
        for l in lines[-8:]:
            print(" ", l)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
