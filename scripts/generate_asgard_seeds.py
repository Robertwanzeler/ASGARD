#!/usr/bin/env python3
"""Deterministic, disjoint seed partition generator for ASGARD (SBRC).

Partitions:
  - train:   20 seeds (ARMD interventions, Shadow Predictor, TA-SAM training ONLY)
  - val:     10 seeds (hyperparameters, thresholds tau/margin/M/lambda, single checkpoint selection)
  - test:    30 seeds (frozen evaluation; opened once after checkpoint freeze)
  - reserve: 10 seeds (S0 zero-conflict overhead control, benchmarks, robustness/fallback)

Legacy seeds {1, 42, 43, 45, 46, 47} are permanently retired.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Dict, List

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = ROOT / "config" / "asgard_seeds.json"
SALT = "ASGARD-SBRC-2026-SEED-PARTITIONS-V1"
RETIRED_SEEDS = frozenset({1, 42, 43, 45, 46, 47})
COUNTS = {
    "train": 20,
    "val": 10,
    "test": 30,
    "reserve": 10,
}


def generate_partitions(
    salt: str = SALT,
    counts: Dict[str, int] | None = None,
    retired: frozenset[int] = RETIRED_SEEDS,
) -> Dict[str, List[int]]:
    counts = dict(COUNTS if counts is None else counts)
    total_needed = sum(counts.values())
    used = set(retired)
    pool: List[int] = []
    counter = 0

    while len(pool) < total_needed:
        digest = hashlib.sha256(f"{salt}:{counter}".encode("utf-8")).digest()
        counter += 1
        candidate = 100 + (int.from_bytes(digest[:4], "big") % 900000)
        if candidate in used:
            continue
        used.add(candidate)
        pool.append(candidate)

    partitions: Dict[str, List[int]] = {}
    offset = 0
    for split, count in counts.items():
        partitions[split] = pool[offset : offset + count]
        offset += count
    return partitions


def build_seed_manifest(salt: str = SALT) -> dict:
    partitions = generate_partitions(salt=salt)
    canonical = json.dumps(partitions, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return {
        "schema": "asgard.seed_partitions.v1",
        "salt": salt,
        "retired_seeds": sorted(RETIRED_SEEDS),
        "counts": {k: len(v) for k, v in partitions.items()},
        "partitions": partitions,
        "partition_sha256": hashlib.sha256(canonical).hexdigest(),
    }


def main() -> int:
    manifest = build_seed_manifest()
    DEFAULT_OUT.parent.mkdir(parents=True, exist_ok=True)
    DEFAULT_OUT.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {DEFAULT_OUT} (sha256={manifest['partition_sha256']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
