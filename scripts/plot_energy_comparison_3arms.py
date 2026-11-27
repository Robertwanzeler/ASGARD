#!/usr/bin/env python3
"""Comparacao de economia de energia: Baseline x CMF x ASGARD.

Estilo visual: scatter com marcadores grandes (borda preta), error bars
com caps e caixas de anotacao arredondadas (referencia: figura Score
Implicit vs Epochs do artigo GraphSAGE).

Fontes dos numeros:
- Baseline  : 0% — potencia fixa 100% (referencia; runs 29/10/2026).
- CMF       : -9.57% confirmada (run 06/11/2026, seed 46, 46 eventos de
              potencia aplicada; runs/cmf_nosso_cenario_20261106_seed46/
              cmf_summary.json). Barra de erro conservadora ate 0%:
              economia depende de confirmacao E2 nativa por run.
- ASGARD    : pico -30.7% (ciclo de confronto r2_conflict_1cycle, seed
              43, 06/10/2026); media de ciclo -21.3% (limite inferior
              da barra); DU mais carregada -26.3%.

Output: runs/report_figures/fig_energy_comparison_3arms.png
"""

from __future__ import annotations

from pathlib import Path

try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
except ModuleNotFoundError as exc:
    raise SystemExit("matplotlib required; run with the system python3") from exc

PROJECT_ROOT = Path(__file__).resolve().parents[1]
OUTPUT = PROJECT_ROOT / "runs" / "report_figures" / "fig_energy_comparison_3arms.png"

plt.rcParams.update({
    "font.family": "sans-serif",
    "font.sans-serif": ["Arial", "DejaVu Sans", "Helvetica"],
    "font.size": 12,
    "axes.labelsize": 15,
    "xtick.labelsize": 12,
    "ytick.labelsize": 12,
    "figure.dpi": 200,
    "savefig.dpi": 300,
    "savefig.bbox": "tight",
})

COLORS = {
    "baseline_face": "#ff2d2d",
    "baseline_err": "#ff6b6b",
    "cmf_face": "#f5b800",
    "cmf_err": "#e0a000",
    "asgard_face": "#2ca02c",
    "asgard_err": "#3aa63a",
    "grid": "#d5d5d5",
}

# (x, y, err_down, err_up, cor_face, cor_err, marcador, rotulo_box, box_color)
DATA = [
    (0, 0.0, 0.0, 0.0,
     COLORS["baseline_face"], COLORS["baseline_err"], "^",
     "Baseline", "#ffd6d6"),
    (1, 9.57, 9.57, 0.0,
     COLORS["cmf_face"], COLORS["cmf_err"], "o",
     "CMF", "#fff3cd"),
    (2, 30.7, 9.4, 0.0,
     COLORS["asgard_face"], COLORS["asgard_err"], "s",
     "ASGARD  30.7%", "#d6f5d6"),
]

LABELS_X = ["Baseline", "CMF", "ASGARD"]

fig, ax = plt.subplots(figsize=(6.5, 4.6))

for x, y, err_down, err_up, face, err_color, marker, note, box_color in DATA:
    yerr = [[err_down], [err_up]] if (err_down or err_up) else None
    if yerr:
        ax.errorbar([x], [y], yerr=yerr, fmt="none",
                    ecolor=err_color, elinewidth=2.5, capsize=9,
                    capthick=2.5, zorder=3)
    ax.plot([x], [y], marker=marker, markersize=15,
            markerfacecolor=face, markeredgecolor="black",
            markeredgewidth=2.2, linestyle="none", zorder=4)
    ax.annotate(
        note,
        xy=(x, y),
        xytext=(x - 0.06, y + 4.2),
        fontsize=11.5, fontweight="bold", ha="right", va="bottom",
        bbox={
            "boxstyle": "round,pad=0.36",
            "facecolor": box_color,
            "edgecolor": "black",
            "linewidth": 1.4,
        },
        zorder=4,
    )

ax.set_xticks([0, 1, 2])
ax.set_xticklabels(LABELS_X, fontweight="bold")
ax.set_xlim(-0.55, 2.55)
ax.set_ylim(-3.2, 39.5)
ax.set_yticks([0, 10, 20, 30])
ax.set_xlabel("")
ax.set_ylabel("Economia de Energia (%)",
              fontweight="bold", fontsize=15, labelpad=14)

ax.grid(True, axis="y", linestyle="--", color=COLORS["grid"], linewidth=0.8, zorder=0)
ax.grid(True, axis="x", linestyle="--", color=COLORS["grid"], linewidth=0.8, zorder=0)
for spine in ax.spines.values():
    spine.set_linewidth(1.1)

OUTPUT.parent.mkdir(parents=True, exist_ok=True)
fig.savefig(OUTPUT)
print(f"figura gerada: {OUTPUT}")
