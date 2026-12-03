"""Gate G0 automated tests: seed disjointness, 6-slot E2 port isolation, and manifest schema."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
SCRIPTS = ROOT / "scripts"
for p in (str(SRC), str(SCRIPTS)):
    if p not in sys.path:
        sys.path.insert(0, p)

from asgard_manifest import AsgardSlot, load_asgard_slots, prepare_isolated_run_env, cleanup_socket_dir, write_manifest
from generate_asgard_seeds import RETIRED_SEEDS, build_seed_manifest


def test_seed_partitions_disjoint_and_deterministic() -> None:
    seeds_path = ROOT / "config" / "asgard_seeds.json"
    assert seeds_path.is_file()
    payload = json.loads(seeds_path.read_text(encoding="utf-8"))
    assert payload["schema"] == "asgard.seed_partitions.v1"

    regenerated = build_seed_manifest()
    assert payload["partition_sha256"] == regenerated["partition_sha256"]
    assert payload["partitions"] == regenerated["partitions"]

    parts = payload["partitions"]
    assert len(parts["train"]) == 20
    assert len(parts["val"]) == 10
    assert len(parts["test"]) == 30
    assert len(parts["reserve"]) == 10

    all_sets = {k: set(v) for k, v in parts.items()}
    total = sum(len(s) for s in all_sets.values())
    union = set().union(*all_sets.values())
    assert total == 70
    assert len(union) == 70
    assert union.isdisjoint(RETIRED_SEEDS)
    assert 43 not in union


def test_six_parallel_slots_port_and_path_isolation(tmp_path: Path) -> None:
    slots = load_asgard_slots()
    assert len(slots) == 6
    seen_ports: set[int] = set()
    for idx, slot in enumerate(slots):
        assert isinstance(slot, AsgardSlot)
        plan = slot.validate(check_free=False)
        local_ports = [int(v) for v in plan["e2_local_bind_ports"].values()]  # type: ignore[union-attr]
        slot_ports = [slot.e2_term_port, slot.e2_xapp_port, *local_ports]
        assert len(slot_ports) == 6
        assert seen_ports.isdisjoint(slot_ports)
        seen_ports.update(slot_ports)

        run_dir = tmp_path / f"run_{idx}"
        env = prepare_isolated_run_env(run_dir, slot)
        try:
            assert Path(env["GREENRAN_FLEXRIC_CONF"]).is_file()
            conf_text = Path(env["GREENRAN_FLEXRIC_CONF"]).read_text(encoding="utf-8")
            assert f"DB_DIR = {run_dir / 'flexric_db'}/" in conf_text
            assert "DB_DIR = /tmp/\n" not in conf_text
            assert len(env["GREENRAN_SOCKET_DIR"]) < 80
            assert env["OMP_NUM_THREADS"] == "1"
            assert env["TORCH_NUM_THREADS"] == "1"
        finally:
            cleanup_socket_dir(env)


def test_manifest_emission_ok_and_failed(tmp_path: Path) -> None:
    ok_path = tmp_path / "ok_manifest.json"
    ok = write_manifest(
        ok_path,
        arm_id="B0",
        seed=12345,
        status="OK",
        error_code=0,
        wall_time_sec=12.345,
    )
    assert ok_path.is_file()
    for key in (
        "git_commit_hash",
        "arm_id",
        "seed",
        "config_hash",
        "checkpoint_hashes",
        "status",
        "error_code",
        "wall_time_sec",
    ):
        assert key in ok
    assert ok["status"] == "OK"
    assert ok["error_code"] == 0

    fail_path = tmp_path / "fail_manifest.json"
    failed = write_manifest(
        fail_path,
        arm_id="A3",
        seed=12345,
        status="FAILED",
        error_code=134,
        wall_time_sec=1.5,
    )
    assert failed["status"] == "FAILED"
    assert failed["error_code"] == 134
