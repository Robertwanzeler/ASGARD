#!/usr/bin/env python3
"""Draw the GreenRAN CMF simulation architecture in a two-panel RIC layout."""

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch

ROOT = Path(__file__).resolve().parents[1]


def box(ax, x, y, width, height, text, color, fontsize=9, linewidth=0.9):
    patch = FancyBboxPatch(
        (x, y),
        width,
        height,
        boxstyle="round,pad=0.009,rounding_size=0.012",
        facecolor=color,
        edgecolor="#404040",
        linewidth=linewidth,
        zorder=2,
    )
    ax.add_patch(patch)
    ax.text(
        x + width / 2,
        y + height / 2,
        text,
        ha="center",
        va="center",
        fontsize=fontsize,
        linespacing=1.2,
        zorder=3,
    )


def arrow(ax, start, end, color="#333333", dashed=False, width=1.2):
    ax.add_patch(
        FancyArrowPatch(
            start,
            end,
            arrowstyle="-|>",
            mutation_scale=12,
            linewidth=width,
            color=color,
            linestyle="--" if dashed else "-",
            zorder=4,
        )
    )


def routed_arrow(ax, points, color="#333333", width=1.2):
    for start, end in zip(points[:-2], points[1:-1]):
        ax.plot(
            [start[0], end[0]],
            [start[1], end[1]],
            color=color,
            linewidth=width,
            zorder=4,
        )
    arrow(ax, points[-2], points[-1], color=color, width=width)


def main():
    fig, ax = plt.subplots(figsize=(15, 8))
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")
    fig.patch.set_facecolor("white")

    ax.text(
        0.5,
        0.97,
        "Arquitetura da simulação GreenRAN com CMF",
        ha="center",
        va="top",
        fontsize=17,
        fontweight="bold",
    )
    ax.text(
        0.5,
        0.91,
        "Implementação observada no projeto — não representa implantação O-RAN completa",
        ha="center",
        fontsize=10,
        color="#6b2626",
    )

    # Panel (a): Near-RT RIC testbed and simulated RAN.
    ax.add_patch(
        FancyBboxPatch(
            (0.025, 0.13),
            0.445,
            0.73,
            boxstyle="round,pad=0.008",
            facecolor="#fff3c4",
            edgecolor="#c5a849",
            linewidth=1.3,
            zorder=0,
        )
    )
    ax.text(
        0.247,
        0.83,
        "(a) Near-RT RIC e rede simulada",
        ha="center",
        fontsize=12,
        fontweight="bold",
    )
    box(
        ax,
        0.055,
        0.68,
        0.385,
        0.105,
        "FlexRIC / Near-RT RIC\nxApps do testbed: SLICER · vehicle_control",
        "#f8d96f",
        9,
    )
    box(
        ax,
        0.055,
        0.51,
        0.385,
        0.105,
        "Intents lidas pelo rApp\narquivos locais / socket\nfeeder sintético só na campanha histórica",
        "#f8d96f",
        9,
    )
    box(
        ax,
        0.055,
        0.34,
        0.185,
        0.105,
        "E2 / FlexRIC\nKPIs PDCP reais",
        "#f8d96f",
        8.5,
    )
    box(
        ax,
        0.255,
        0.34,
        0.185,
        0.105,
        "Atuador E2 dedicado\nexecutor de comandos\n(TA-SAM advisor off)",
        "#f8d96f",
        8,
    )
    box(
        ax,
        0.055,
        0.17,
        0.385,
        0.105,
        "ns-3 mmWave LENA · 3 DU\nagentes E2 · UEs: câmera · sensor · veículos",
        "#dfc1d0",
        9,
    )
    arrow(ax, (0.247, 0.675), (0.247, 0.62))
    arrow(ax, (0.145, 0.28), (0.145, 0.335), color="#4d6e9a")
    arrow(ax, (0.35, 0.335), (0.35, 0.28), color="#9b4545")

    # Panel (b): the logical Non-RT application layer in this project.
    ax.add_patch(
        FancyBboxPatch(
            (0.53, 0.13),
            0.445,
            0.73,
            boxstyle="round,pad=0.008",
            facecolor="#dcecf7",
            edgecolor="#81aaca",
            linewidth=1.3,
            zorder=0,
        )
    )
    ax.text(
        0.752,
        0.83,
        "(b) rApp na camada lógica Non-RT",
        ha="center",
        fontsize=12,
        fontweight="bold",
    )
    ax.add_patch(
        FancyBboxPatch(
            (0.56, 0.25),
            0.385,
            0.53,
            boxstyle="round,pad=0.008",
            facecolor="#e8e0f2",
            edgecolor="#9578b4",
            linewidth=1.1,
            zorder=1,
        )
    )
    ax.text(
        0.752,
        0.745,
        "Processo rApp do GreenRAN\n(não é uma plataforma Non-RT RIC independente)",
        ha="center",
        fontsize=9.5,
        fontweight="bold",
        zorder=3,
    )
    box(
        ax,
        0.59,
        0.59,
        0.325,
        0.105,
        "RAppOrchestrator\nlê intents + snapshot PDCP",
        "#a78acb",
        9,
    )
    box(
        ax,
        0.59,
        0.405,
        0.325,
        0.13,
        "CMF local · RAppConflictManager\nPOWER_DOWN + serviço degradado\nalvo igual: direct · outro: indirect",
        "#b9a2d8",
        8.5,
    )
    box(
        ax,
        0.59,
        0.285,
        0.155,
        0.075,
        "Resolução selecionável\npriority_service\npriority_energy · disabled",
        "#d4c8e5",
        7.5,
    )
    box(
        ax,
        0.76,
        0.285,
        0.155,
        0.075,
        "Data Lake\nSQLite\nrapp_cmf_result_json",
        "#d4c8e5",
        8,
    )
    box(
        ax,
        0.59,
        0.16,
        0.325,
        0.065,
        "PMon observa PDCP; não gera os rótulos direct/indirect",
        "#f1f1f1",
        7.5,
    )
    arrow(ax, (0.752, 0.585), (0.752, 0.54))
    arrow(ax, (0.68, 0.40), (0.68, 0.365))
    arrow(ax, (0.82, 0.40), (0.82, 0.365))

    # Project-specific paths across the two RIC layers.
    arrow(ax, (0.44, 0.565), (0.585, 0.635), color="#705a92")
    ax.text(
        0.505,
        0.615,
        "intents",
        ha="center",
        fontsize=8,
        color="#705a92",
        bbox={"facecolor": "white", "edgecolor": "none", "pad": 1},
    )
    routed_arrow(
        ax,
        [
            (0.24, 0.445),
            (0.24, 0.475),
            (0.48, 0.475),
            (0.55, 0.59),
            (0.585, 0.625),
        ],
        color="#4d6e9a",
    )
    ax.text(
        0.51,
        0.535,
        "PDCP/E2",
        ha="center",
        fontsize=8,
        color="#4d6e9a",
        bbox={"facecolor": "white", "edgecolor": "none", "pad": 1},
    )
    arrow(ax, (0.585, 0.43), (0.445, 0.385), color="#9b4545")
    ax.text(
        0.51,
        0.36,
        "veredito / ação",
        ha="center",
        fontsize=8,
        color="#9b4545",
        bbox={"facecolor": "white", "edgecolor": "none", "pad": 1},
    )

    ax.text(
        0.5,
        0.015,
        "As ligações mostradas são as do testbed GreenRAN; A1/O1/O2 padronizadas não estão representadas como interfaces implantadas.",
        ha="center",
        fontsize=8,
        color="#555555",
    )
    output = ROOT / "runs" / "report_figures" / "fig_cmf_greenran_architecture.png"
    output.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output, dpi=240, bbox_inches="tight")
    print(output)


if __name__ == "__main__":
    main()
