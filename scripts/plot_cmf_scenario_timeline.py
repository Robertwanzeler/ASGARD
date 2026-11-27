#!/usr/bin/env python3
"""Fig 1: timeline do cenario por braco (stages do confronto ao longo dos 600 s).

Fonte: decisions_history.collection_event_stage_name (curriculum do
collection_event_alternator) + vereditos CMF (rapp_cmf_result_json).
Saida: runs/report_figures/fig_cmf_scenario_timeline.png
"""

import json
import sqlite3
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.patches import Patch

ROOT = Path(__file__).resolve().parents[1]

ARMS = [
    ("priority_energy", "runs/cmf_article_priority_energy_seed46"),
    ("disabled", "runs/cmf_article_disabled_seed46"),
    ("priority_service", "runs/cmf_article_priority_service_seed46"),
]

STAGE_COLORS = {
    "baseline_healthy": "#8dd3c7",
    "camera_overload": "#fb8072",
    "camera_overload_repeat": "#f4a582",
    "background_overload": "#80b1d3",
    "mixed_overload": "#fdb462",
    "recovery_window": "#b3de69",
    "final_recovery": "#d9d9d9",
}


def load_arm(run_dir: Path):
    db = run_dir / "rapp_data_lake.db"
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT timestamp, collection_event_stage_name, rapp_cmf_result_json "
        "FROM decisions_history ORDER BY id"
    ).fetchall()
    stages = []
    blocks = []
    t0 = rows[0]["timestamp"] if rows else 0
    for row in rows:
        t = row["timestamp"] - t0
        stage = row["collection_event_stage_name"]
        stages.append((t, stage))
        try:
            cmf = json.loads(str(row["rapp_cmf_result_json"] or "{}"))
        except json.JSONDecodeError:
            cmf = {}
        if cmf.get("verdict") in {"blocked", "modified"}:
            blocks.append((t, cmf["verdict"]))
    conn.close()
    return stages, blocks


def main() -> None:
    fig, ax = plt.subplots(figsize=(11.0, 3.6))
    arm_configs = {
        "priority_energy": dict(color="#c8901a", label="priority_energy"),
        "disabled": dict(color="#4a7c59", label="disabled"),
        "priority_service": dict(color="#385a8d", label="priority_service"),
    }
    for idx, (arm, run_dir) in enumerate(ARMS):
        stages, blocks = load_arm(ROOT / run_dir)
        y = idx
        # faixa base do braco (linea de decisoes)
        t_seq = [t for t, _ in stages]
        ax.plot(
            t_seq,
            [y] * len(t_seq),
            linestyle="-",
            linewidth=1.2,
            color=arm_configs[arm]["color"],
            alpha=0.65,
        )
        # pontos coloridos pelo stage corrente
        for t, stage in stages:
            ax.scatter(
                t,
                y,
                s=64,
                color=STAGE_COLORS.get(stage, "#666666"),
                edgecolor="black",
                linewidth=0.4,
                zorder=3,
            )
        # vereditos do CR que bloquearam/atenuaram a economia
        for t, verdict in blocks:
            ax.scatter(
                t,
                y + 0.28,
                marker="v" if verdict == "blocked" else "^",
                s=46,
                color="#7a1111" if verdict == "blocked" else "#0b4d84",
                zorder=4,
            )
    ax.set_yticks(range(len(ARMS)))
    ax.set_yticklabels([arm_configs[a]["label"] for a, _ in ARMS], fontsize=10)
    ax.set_xlabel("Tempo wall desde a 1a decisao (s)")
    ax.invert_yaxis()
    ax.grid(axis="x", alpha=0.25)
    ax.set_axisbelow(True)
    stage_handles = [
        Patch(facecolor=facecolor, edgecolor="black", linewidth=0.4, label=stage)
        for stage, facecolor in STAGE_COLORS.items()
    ]
    verdict_handles = [
        Line2D([], [], linestyle="none", marker="v", color="#7a1111", label="blocked (CR)"),
        Line2D([], [], linestyle="none", marker="^", color="#0b4d84", label="modified (CR)"),
    ]
    ax.legend(
        handles=stage_handles + verdict_handles,
        fontsize=8,
        ncol=4,
        loc="upper center",
        bbox_to_anchor=(0.5, -0.22),
        frameon=False,
    )
    ax.set_title(
        "Curriculum do cenario por braco (stages do alternador x decisoes), seed 46, 600 s"
    )
    fig.tight_layout()

    out_dir = ROOT / "runs" / "report_figures"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / "fig_cmf_scenario_timeline.png"
    fig.savefig(out, dpi=300, bbox_inches="tight")
    print(f"figure: {out}")


if __name__ == "__main__":
    main()
