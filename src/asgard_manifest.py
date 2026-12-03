"""Execution manifest emission and isolated slot management for ASGARD."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from greenran_e2_ports import build_e2_port_plan


ROOT = Path(__file__).resolve().parents[1]
SCENARIO_CONFIG_PATH = ROOT / "config" / "asgard_scenario.json"
MANIFEST_SCHEMA = "asgard.run_manifest.v1"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def current_git_commit_hash(repo_root: Path = ROOT) -> str:
    try:
        res = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return "unknown"


def active_sctp_ports() -> set[int]:
    try:
        res = subprocess.run(
            ["ss", "-H", "-n", "-lA", "sctp"],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return set()
    ports: set[int] = set()
    for token in res.stdout.split():
        if ":" not in token:
            continue
        tail = token.rsplit(":", 1)[-1]
        if tail.isdigit():
            ports.add(int(tail))
    return ports


@dataclass(frozen=True)
class AsgardSlot:
    slot_id: str
    e2_term_port: int
    e2_xapp_port: int
    e2_local_port: int
    app_port_offset: int

    def validate(self, check_free: bool = True) -> dict[str, object]:
        plan = build_e2_port_plan(
            self.e2_term_port,
            self.e2_xapp_port,
            self.e2_local_port,
            cell_ids=(1, 2, 3, 4),
        )
        if check_free:
            busy = active_sctp_ports()
            needed = [self.e2_term_port, self.e2_xapp_port] + [
                int(p) for p in plan["e2_local_bind_ports"].values()  # type: ignore[union-attr]
            ]
            conflicts = [p for p in needed if p in busy]
            if conflicts:
                raise RuntimeError(f"SCTP ports already in use for {self.slot_id}: {conflicts}")
        return plan


def load_asgard_slots(path: Path = SCENARIO_CONFIG_PATH) -> List[AsgardSlot]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    slots = [
        AsgardSlot(
            slot_id=str(item["slot_id"]),
            e2_term_port=int(item["e2_term_port"]),
            e2_xapp_port=int(item["e2_xapp_port"]),
            e2_local_port=int(item["e2_local_port"]),
            app_port_offset=int(item["app_port_offset"]),
        )
        for item in payload.get("parallel_slots", [])
    ]
    # Cross-slot global collision validation across all term/xapp/local+cell_id ports
    all_ports: Dict[int, str] = {}
    for slot in slots:
        plan = slot.validate(check_free=False)
        slot_ports = {
            slot.e2_term_port: f"{slot.slot_id}:e2_term",
            slot.e2_xapp_port: f"{slot.slot_id}:e2_xapp",
        }
        for cell, port in plan["e2_local_bind_ports"].items():  # type: ignore[union-attr]
            slot_ports[int(port)] = f"{slot.slot_id}:e2_local_cell_{cell}"
        for port, label in slot_ports.items():
            if port in all_ports:
                raise RuntimeError(f"Cross-slot E2 port collision {port}: {all_ports[port]} vs {label}")
            all_ports[port] = label
    return slots


def prepare_isolated_run_env(run_dir: Path, slot: AsgardSlot) -> Dict[str, str]:
    """Create isolated directories, per-slot flexric.conf, and single-thread CPU env."""
    work_dir = run_dir / "ns3_work"
    energy_dir = run_dir / "ns3_energy"
    state_dir = run_dir / "state"
    db_dir = run_dir / "flexric_db"
    # Keep Unix domain socket paths short (<108 chars kernel limit) and unique
    sock_dir = Path(f"/tmp/asg_{slot.slot_id}_{os.getpid()}_{abs(hash(str(run_dir))) % 100000}")
    for d in (work_dir, energy_dir, state_dir, state_dir / "xapp_intents", state_dir / "xapp_metrics", db_dir, sock_dir):
        d.mkdir(parents=True, exist_ok=True)

    flexric_conf = run_dir / "flexric.conf"
    flexric_conf.write_text(
        f"[NEAR-RIC]\nNEAR_RIC_IP = 127.0.0.1\n\n[XAPP]\nDB_DIR = {db_dir}/\n",
        encoding="utf-8",
    )

    env = dict(os.environ)
    env.update(
        {
            "ASGARD_SLOT_ID": slot.slot_id,
            "ASGARD_WORK_DIR": str(work_dir),
            "GREENRAN_STATE_DIR": str(state_dir),
            "GREENRAN_SOCKET_DIR": str(sock_dir),
            "GREENRAN_NS3_ENERGY_OUTPUT_DIR": str(energy_dir),
            "GREENRAN_FLEXRIC_CONF": str(flexric_conf),
            "GREENRAN_E2_TERM_PORT": str(slot.e2_term_port),
            "GREENRAN_E2_XAPP_PORT": str(slot.e2_xapp_port),
            "GREENRAN_E2_LOCAL_PORT": str(slot.e2_local_port),
            "OMP_NUM_THREADS": "1",
            "MKL_NUM_THREADS": "1",
            "OPENBLAS_NUM_THREADS": "1",
            "NUMEXPR_NUM_THREADS": "1",
            "TORCH_NUM_THREADS": "1",
        }
    )
    return env


def cleanup_socket_dir(env: Dict[str, str]) -> None:
    sock_dir = env.get("GREENRAN_SOCKET_DIR")
    if sock_dir and sock_dir.startswith("/tmp/asg_"):
        shutil.rmtree(sock_dir, ignore_errors=True)


def write_manifest(
    output_path: Path,
    *,
    arm_id: str,
    seed: int,
    config_path: Path = SCENARIO_CONFIG_PATH,
    checkpoints: Optional[Dict[str, Path]] = None,
    status: str,
    error_code: int,
    wall_time_sec: float,
    extra: Optional[Dict[str, Any]] = None,
) -> dict[str, Any]:
    """Write traceable run manifest.json (never silently omit failures)."""
    status_norm = str(status).strip().upper()
    if status_norm not in {"OK", "FAILED"}:
        raise ValueError(f"Invalid manifest status: {status}")

    ckpt_hashes: Dict[str, Optional[str]] = {}
    for name, path in (checkpoints or {}).items():
        ckpt_hashes[name] = sha256_file(path) if path and path.is_file() else None

    payload: Dict[str, Any] = {
        "schema": MANIFEST_SCHEMA,
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "git_commit_hash": current_git_commit_hash(),
        "arm_id": str(arm_id),
        "seed": int(seed),
        "config_hash": sha256_file(config_path) if config_path.is_file() else None,
        "checkpoint_hashes": ckpt_hashes,
        "status": status_norm,
        "error_code": int(error_code),
        "wall_time_sec": round(float(wall_time_sec), 4),
    }
    if extra:
        payload.update(extra)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return payload
