#!/usr/bin/env python3
"""Diagrama do cenário e do caminho CMF atualmente implementado.

Saida: runs/report_figures/fig_cmf_architecture.png
"""

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch

ROOT = Path(__file__).resolve().parents[1]
EDGE = "black"


def box(ax, x, y, w, h, text, facecolor, fontsize=9, bold=False):
    ax.add_patch(
        FancyBboxPatch(
            (x, y),
            w,
            h,
            boxstyle="round,pad=0.012,rounding_size=0.02",
            facecolor=facecolor,
            edgecolor=EDGE,
            linewidth=0.8,
            zorder=2,
        )
    )
    ax.text(
        x + w / 2,
        y + h / 2,
        text,
        ha="center",
        va="center",
        fontsize=fontsize,
        fontweight="bold" if bold else "normal",
        linespacing=1.25,
        zorder=3,
    )


def polyline_arrow(ax, points, color="#333333", dashed=False, lw=1.1):
    """Segmentos de cota com seta apenas no ultimo trecho."""
    style = "--" if dashed else "-"
    for a, b in zip(points[:-1], points[1:-1]):
        ax.plot(
            [a[0], b[0]],
            [a[1], b[1]],
            color=color,
            linestyle=style,
            linewidth=lw,
            zorder=4,
        )
    ax.add_patch(
        FancyArrowPatch(
            points[-2],
            points[-1],
            arrowstyle="-|>",
            mutation_scale=11,
            linewidth=lw,
            color=color,
            linestyle=style,
            zorder=4,
        )
    )


def label(ax, x, y, text, color="#333333", fs=7.5, ha="center", va="center"):
    ax.text(x, y, text, fontsize=fs, color=color, ha=ha, va=va, zorder=6)


def main() -> None:
    fig, ax = plt.subplots(figsize=(15.0, 8.0))
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")

    ax.text(
        0.5, 0.975, "CMF no GreenRAN — cenário, camada e fluxo de decisão",
        fontsize=15, fontweight="bold", ha="center",
    )
    ax.text(
        0.5, 0.938,
        "Implementação operacional local no rApp; não é DCD/ICD entre xApps independentes",
        fontsize=10, ha="center", color="#6b2626",
    )

    # Inputs and network evidence.
    ax.text(0.13, 0.885, "ENTRADAS DO CENÁRIO", fontsize=10, fontweight="bold", ha="center")
    box(ax, 0.025, 0.755, 0.22, 0.105, "xApps / serviços\nSLICER: estado da câmera\nveicular e sensor: estados", "#d6e6f2", 8.5)
    box(ax, 0.025, 0.605, 0.22, 0.105, "Intent de energia\nACTION=POWER_DOWN\nTARGET_DOMAIN", "#f2e4c6", 8.5)
    box(ax, 0.025, 0.435, 0.22, 0.12, "Feeder sintético\ninjetou intents controladas\nna campanha histórica", "#f8dddd", 8.5)
    ax.text(0.135, 0.405, "apenas para exercitar o cenário", fontsize=7.5, ha="center", color="#6b2626")
    box(ax, 0.025, 0.145, 0.22, 0.16, "RAN simulado\nns-3 mmWave LENA · 3 DU\ntráfego de câmera, sensor\n e veículos autônomos", "#dfe8d8", 8.5)
    box(ax, 0.025, 0.025, 0.22, 0.09, "FlexRIC / E2\nKPIs PDCP reais", "#dfe8d8", 8.5)

    # The RApp application-layer decision cycle.
    ax.add_patch(
        FancyBboxPatch(
            (0.30, 0.14), 0.43, 0.72,
            boxstyle="round,pad=0.01,rounding_size=0.03",
            facecolor="#faf7ee",
            edgecolor=EDGE,
            linewidth=1.4,
            zorder=1,
        )
    )
    ax.text(
        0.515, 0.83, "CAMADA DE APLICAÇÃO · CICLO DO rApp",
        fontsize=11, fontweight="bold", ha="center", zorder=3,
    )
    box(ax, 0.325, 0.69, 0.18, 0.09, "1 · Ler intents\nSLICER / energia / veículo", "#f2e4c6", 8.2)
    box(ax, 0.525, 0.69, 0.18, 0.09, "2 · Decisão baseline\n+ snapshot PDCP/E2", "#f2e4c6", 8.2)
    box(ax, 0.325, 0.49, 0.38, 0.135,
        "3 · Classificador local\nPOWER_DOWN + serviço CRITICAL/WARNING\nalvo igual → direct · outro serviço → indirect",
        "#e7ded4", 8.5)
    box(ax, 0.325, 0.32, 0.38, 0.115,
        "4 · Resolução (GREENRAN_CMF_STRATEGY)\npriority_service: bloqueia/condiciona\npriority_energy: permite · disabled: não arbitra",
        "#cfe2ef", 8.0)
    box(ax, 0.325, 0.19, 0.38, 0.075,
        "5 · Anexar resultado à decisão e persistir no Data Lake",
        "#e5e5e0", 7.8)
    box(ax, 0.325, 0.055, 0.38, 0.085,
        "PMon auxiliar: observa KPIs PDCP; não gera estes rótulos direct/indirect",
        "#f1f1f1", 7.4)

    # Outputs and feedback.
    ax.text(0.86, 0.885, "SAÍDA / EVIDÊNCIA", fontsize=10, fontweight="bold", ha="center")
    box(ax, 0.765, 0.725, 0.21, 0.12, "CR → atuação E2\nalteração da ação/potência\nconforme estratégia", "#f6cfb2", 8.3)
    box(ax, 0.765, 0.51, 0.21, 0.125, "Qualidade acompanhada\ncâmera · veículos · sensor\nPDCP: perda, latência, throughput", "#dfe8d8", 8.0)
    box(ax, 0.765, 0.29, 0.21, 0.12, "Resultados observados\nserviços em risco e possível\nimpacto em recurso compartilhado", "#f6cfb2", 7.8)
    box(ax, 0.765, 0.08, 0.21, 0.12, "Auditoria\nData Lake SQLite\nrapp_cmf_result_json", "#e5e5e0", 8.0)

    # Data/control paths.
    polyline_arrow(ax, [(0.245, 0.80), (0.285, 0.80), (0.285, 0.735), (0.320, 0.735)])
    polyline_arrow(ax, [(0.245, 0.655), (0.285, 0.655), (0.285, 0.735), (0.320, 0.735)])
    polyline_arrow(ax, [(0.245, 0.495), (0.280, 0.495), (0.280, 0.655), (0.320, 0.655)], color="#777777", dashed=True)
    label(ax, 0.264, 0.53, "só na campanha\nhistórica", fs=7, color="#6b2626")
    polyline_arrow(ax, [(0.505, 0.735), (0.520, 0.735)])
    polyline_arrow(ax, [(0.615, 0.685), (0.615, 0.635), (0.515, 0.635)])
    polyline_arrow(ax, [(0.515, 0.485), (0.515, 0.445)])
    polyline_arrow(ax, [(0.705, 0.375), (0.745, 0.375), (0.745, 0.785), (0.760, 0.785)])
    polyline_arrow(ax, [(0.870, 0.72), (0.870, 0.64)])
    polyline_arrow(ax, [(0.870, 0.505), (0.870, 0.405)])
    polyline_arrow(ax, [(0.705, 0.225), (0.745, 0.225), (0.745, 0.14), (0.760, 0.14)])
    polyline_arrow(ax, [(0.245, 0.225), (0.285, 0.225), (0.285, 0.095), (0.320, 0.095)], color="#0b4d84")
    polyline_arrow(ax, [(0.245, 0.075), (0.285, 0.075), (0.320, 0.095)], color="#0b4d84")

    fig.tight_layout()

    out_dir = ROOT / "runs" / "report_figures"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / "fig_cmf_architecture.png"
    fig.savefig(out, dpi=300, bbox_inches="tight")
    print(f"figure: {out}")


if __name__ == "__main__":
    main()
