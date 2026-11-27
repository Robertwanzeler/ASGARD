#!/usr/bin/env python3
"""Resumo das classificações de conflito, SLA e P95 nos três braços.

Fonte: runs/<arm>/cmf_evaluation.json
Saida: runs/report_figures/fig_cmf_results_summary.png
"""

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

ROOT = Path(__file__).resolve().parents[1]

ARMS = [
    ("runs/cmf_article_disabled_seed46", "disabled", "#4a7c59"),
    ("runs/cmf_article_priority_energy_seed46", "priority_energy", "#c8901a"),
    ("runs/cmf_article_priority_service_seed46", "priority_service", "#385a8d"),
]


def main() -> None:
    direct = []
    indirect = []
    sla = []
    p95 = []
    labels = []
    for run_dir, label, _ in ARMS:
        data = json.loads((ROOT / run_dir / "cmf_evaluation.json").read_text())
        cmf = data["cmf_and_power"]
        classifications = cmf["cmf_classifications"]
        net = data["network_metrics"]
        labels.append(label)
        direct.append(int(classifications.get("direct", 0)))
        indirect.append(int(classifications.get("indirect", 0)))
        sla.append(float(net["sla_score"]) * 100.0)
        p95.append(float(net["mean_p95_us"]))

    fig, axes = plt.subplots(1, 3, figsize=(12.6, 4.2))
    colors = [c for _, _, c in ARMS]

    conflict_ax = axes[0]
    direct_bars = conflict_ax.bar(
        range(len(labels)),
        direct,
        color=colors,
        width=0.55,
        edgecolor="black",
        linewidth=0.6,
        label="Diretos",
    )
    indirect_bars = conflict_ax.bar(
        range(len(labels)),
        indirect,
        bottom=direct,
        color=colors,
        width=0.55,
        edgecolor="black",
        linewidth=0.6,
        alpha=0.55,
        hatch="//",
        label="Indiretos",
    )
    for bars, values, bottoms in (
        (direct_bars, direct, [0] * len(labels)),
        (indirect_bars, indirect, direct),
    ):
        for bar, value, bottom in zip(bars, values, bottoms):
            if value:
                conflict_ax.text(
                    bar.get_x() + bar.get_width() / 2,
                    bottom + value / 2,
                    str(value),
                    ha="center",
                    va="center",
                    fontsize=9,
                )
    conflict_ax.set_xticks(range(len(labels)))
    conflict_ax.set_xticklabels(labels, fontsize=9)
    conflict_ax.set_ylabel("Classificações do cenário")
    conflict_ax.legend(frameon=False, fontsize=8)
    conflict_ax.grid(axis="y", alpha=0.3)
    conflict_ax.set_axisbelow(True)
    conflict_ax.set_ylim(0, max(a + b for a, b in zip(direct, indirect)) * 1.22)

    for ax, values, ylabel, fmt in (
        (axes[1], p95, "P95 de latência PDCP (µs)", "{:.0f}"),
        (axes[2], sla, "SLA composto (%)", "{:.2f}%"),
    ):
        bars = ax.bar(
            range(len(labels)), values, color=colors, width=0.55,
            edgecolor="black", linewidth=0.6,
        )
        for bar, val in zip(bars, values):
            ax.text(
                bar.get_x() + bar.get_width() / 2,
                bar.get_height() + (max(values) / max(25.0, max(values)) or 1) * 0.02,
                fmt.format(val),
                ha="center", va="bottom", fontsize=9,
            )
        ax.set_xticks(range(len(labels)))
        ax.set_xticklabels(labels, fontsize=9)
        ax.set_ylabel(ylabel)
        ax.grid(axis="y", alpha=0.3)
        ax.set_axisbelow(True)
        ax.set_ylim(0, max(values) * 1.22)

    fig.suptitle(
        "Classificações do cenário e qualidade de serviço — seed 46, 600 s",
        fontsize=11.5,
        fontweight="bold",
    )
    fig.tight_layout(rect=(0, 0, 1, 0.94))

    out_dir = ROOT / "runs" / "report_figures"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / "fig_cmf_results_summary.png"
    fig.savefig(out, dpi=300)
    print(f"figure: {out}")


if __name__ == "__main__":
    main()
