#!/usr/bin/env python3
"""Figura das resoluções observadas nos 3 braços da campanha CMF.

Entrada: runs/<arm>/cmf_evaluation.json (gerado por evaluate_cmf_operational_run.py)
Saida:   runs/report_figures/fig_cmf_article_strategies.png
"""

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

ROOT = Path(__file__).resolve().parents[1]

ARMS = [
    ("priority_energy", "runs/cmf_article_priority_energy_seed46", "priority_energy"),
    ("disabled", "runs/cmf_article_disabled_seed46", "disabled"),
    ("priority_service", "runs/cmf_article_priority_service_seed46", "priority_service"),
]

RESOLUTION_GROUPS = (
    ("sem resolução", "disabled_no_resolution", "#999999"),
    ("allowed", "priority_energy_allowed", "#c8901a"),
    ("modified", "warning_service_guard", "#6a8caf"),
    ("blocked", "critical_service_priority", "#385a8d"),
)


def main() -> None:
    labels = []
    counts = {name: [] for name, _, _ in RESOLUTION_GROUPS}
    for _, run_dir, label in ARMS:
        eval_path = ROOT / run_dir / "cmf_evaluation.json"
        data = json.loads(eval_path.read_text())
        cmf = data["cmf_and_power"]
        resolutions = cmf["cmf_resolutions"]
        labels.append(label)
        for name, resolution, _ in RESOLUTION_GROUPS:
            counts[name].append(int(resolutions.get(resolution, 0)))

    fig, ax = plt.subplots(figsize=(8.0, 4.8))
    bottoms = [0] * len(labels)
    for name, _, color in RESOLUTION_GROUPS:
        values = counts[name]
        bars = ax.bar(
            range(len(labels)),
            values,
            bottom=bottoms,
            label=name,
            color=color,
            width=0.55,
            edgecolor="black",
            linewidth=0.6,
        )
        for index, (bar, value) in enumerate(zip(bars, values)):
            if value:
                ax.text(
                    bar.get_x() + bar.get_width() / 2,
                    bottoms[index] + value / 2,
                    str(value),
                    ha="center",
                    va="center",
                    fontsize=10,
                    color="white" if name in {"allowed", "blocked"} else "black",
                )
                bottoms[index] += value

    ax.set_xticks(range(len(labels)))
    ax.set_xticklabels(labels, fontsize=10)
    ax.set_ylabel("Número de decisões")
    ax.set_title(
        "Resoluções observadas por estratégia CMF\n"
        "seed 46, 600 s; contagens por veredito, sem métrica de energia"
    )
    ax.legend(title="Resolução", frameon=False)
    ax.grid(axis="y", alpha=0.3)
    ax.set_axisbelow(True)
    ax.set_ylim(0, max(bottoms) * 1.16)
    fig.tight_layout()

    out_dir = ROOT / "runs" / "report_figures"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / "fig_cmf_article_strategies.png"
    fig.savefig(out, dpi=300)
    print(f"figure: {out}")


if __name__ == "__main__":
    main()
