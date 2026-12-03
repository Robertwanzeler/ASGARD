#!/usr/bin/env python3
"""G3 real rounds: A3 (explore) rollouts on `train` seeds only -> PPO update -> next checkpoint."""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import queue
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT / "src", ROOT / "scripts"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from asgard_manifest import load_asgard_slots
from run_asgard_arm import execute_asgard_arm

MODELS = ROOT / "models" / "tasam"


def _done(run_dir: Path, sim_time: int) -> bool:
    m = run_dir / "manifest.json"
    if not (m.is_file() and (run_dir / "control" / "tasam_rollout.jsonl").is_file()):
        return False
    j = json.loads(m.read_text())
    return j.get("status") == "OK" and int(j.get("sim_time_s", -1)) == sim_time


def collect_round(round_idx: int, ckpt: Path, sim_time: int, out_root: Path) -> List[Path]:
    parts = json.loads((ROOT / "config" / "asgard_seeds.json").read_text())["partitions"]
    seeds = [int(s) for s in parts["train"]]  # TRAIN ONLY
    slots = load_asgard_slots()
    free: "queue.Queue[int]" = queue.Queue()
    for i in range(min(6, len(slots))):
        free.put(i)
    dirs = [out_root / f"round{round_idx}" / f"A3_seed{s}" for s in seeds]

    def job(seed: int, rdir: Path) -> Dict[str, Any]:
        if _done(rdir, sim_time):
            return {"seed": seed, "status": "OK", "cached": True}
        i = free.get()
        try:
            return execute_asgard_arm(
                arm_id="A3",
                seed=seed,
                slot=slots[i],
                run_dir=rdir,
                sim_time_s=sim_time,
                tasam_ckpt=ckpt,
                tasam_explore=True,
                tasam_round_seed=round_idx,
            )
        finally:
            free.put(i)

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        futs = {pool.submit(job, s, d): s for s, d in zip(seeds, dirs)}
        for f in concurrent.futures.as_completed(futs):
            r = f.result()
            print(f"[G3-round{round_idx}] seed={futs[f]} status={r['status']}", flush=True)
            if r["status"] != "OK":
                raise RuntimeError(f"round {round_idx} seed {futs[f]} failed: {r}")
    return dirs


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rounds", type=int, default=2)
    ap.add_argument("--sim-time", type=int, default=120)
    ap.add_argument("--start-ckpt", type=Path, default=MODELS / "tasam_c0_offline.pt")
    ap.add_argument("--out-root", type=Path, default=ROOT / "runs" / "g3_rounds")
    args = ap.parse_args()

    ckpt = args.start_ckpt
    for r in range(1, args.rounds + 1):
        dirs = collect_round(r, ckpt, args.sim_time, args.out_root)
        out = MODELS / f"tasam_round{r}.pt"
        subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "train_tasam.py"), "round",
             "--ckpt-in", str(ckpt), "--ckpt-out", str(out), "--round-dirs", *map(str, dirs)],
            check=True,
        )
        ckpt = out
    print(f"[G3-rounds] final checkpoint: {ckpt}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
