#!/usr/bin/env python3
"""Gera os gráficos científicos GreenRAN (CMF × ref100 × ASGARD).

Identidade visual extraída de comparison_indirect_threshold_0_9.pdf:
  - fundo branco, grade fina e discreta;
  - linhas verdes, área verde translúcida;
  - marcadores grandes e distintos;
  - rótulos próximos aos pontos (GreenRAN/CMF, ref100, ASGARD);
  - títulos, eixos e unidades legíveis; appearance de publicação.

FONTES (somente leitura):
  - CMF/ref100: results_cmf_campaign_20261118_e2fix/kpis_consolidados_e2fix.csv
                (campanha 19/11/2026, seeds 43/46/47, janela 18-120 s)
  - ASGARD: /home/robert/Downloads/RELATORIO_TECNICO_SIMULACAO_GREENRAN_2026-09-11.md
            e runs/tasam_v2x_native_power_seed43_20261006_r2_conflict_1cycle/
            posthoc_audit_report.md (campanha 06/10/2026, seed 43, janela 10-120 s)

ATENÇÃO: ASGARD NÃO É PAREDO com CMF/ref100. Janela, perfil e número de
seeds diferem. Os gráficos usam painéis/legendas separadas e aviso explícito.
Nenhum valor, barra de erro ou comparabilidade foi inventada.
"""
import csv
import statistics
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import FuncFormatter

OUT = Path(__file__).resolve().parent
CSV = OUT.parent / "kpis_consolidados_e2fix.csv"

# ----------------------------- identidade visual -----------------------------
GREEN = "#2E8B2E"        # verde principal (curva CMF/GreenRAN)
GREEN_LT = "#C6E8C6"     # área translúcida
GREEN_DK = "#1B5E1B"
REF = "#7CB87C"          # verde claro (referência)
ASG = "#E69F00"          # laranja para ASGARD (distinto, fora da paleta verde)
GRID = "#D8D8D8"
INK = "#111111"

plt.rcParams.update({
    "figure.facecolor": "white",
    "axes.facecolor": "white",
    "axes.edgecolor": "#888888",
    "axes.grid": True,
    "grid.color": GRID,
    "grid.linestyle": "--",
    "grid.linewidth": 0.6,
    "grid.alpha": 0.7,
    "axes.axisbelow": True,
    "font.family": "DejaVu Sans",
    "font.size": 11,
    "axes.titlesize": 14,
    "axes.titleweight": "bold",
    "axes.labelsize": 12,
    "axes.labelweight": "bold",
    "xtick.labelsize": 11,
    "ytick.labelsize": 11,
    "legend.fontsize": 10,
    "legend.frameon": True,
    "legend.edgecolor": "#999999",
    "savefig.facecolor": "white",
    "savefig.dpi": 300,
})

# ------------------------------- dados --------------------------------------
rows = list(csv.DictReader(open(CSV)))
seeds = [43, 46, 47]

def get(label, key):
    for r in rows:
        if r["label"] == label:
            v = r[key]
            return float(v) if v not in ("", None) else None
    raise KeyError((label, key))

cmf = {k: [get(f"cmf_seed{s}", k) for s in seeds] for k in [
    "economia_vs_ref100_pct", "energia_kj", "potencia_aplicada_media_pct",
    "latencia_media_ms", "latencia_mediana_ms", "latencia_p95_ms",
    "latencia_p99_ms", "latencia_max_ms", "perda_agregada_pct",
    "perda_por_ue_media_pct", "perda_por_ue_max_pct"]}
ref = {k: [get(f"ref100_seed{s}", k) for s in seeds] for k in cmf}

# ASGARD — valores publicados no relatório (06/10/2026, seed 43 única)
#econ ASGARD = 21.3% medio (pico 30.7%); energia 301.7 kJ vs baseline 383.6 kJ;
#potencia media ~64%. Latencia/perda veicular max: 4.16 ms / 2.31%.
ASG_VAL = {
    "economia_vs_ref100_pct": 21.3,
    "energia_kj": 301.7,
    "potencia_aplicada_media_pct": 64.0,
    "latencia_max_ms": 4.16,     # veicular max (OUTRA escala/servico)
    "perda_agregada_pct": 2.31,  # veicular max (OUTRA escala/servico)
}

DISCLAIMER = (
    "ASGARD: campanha 06/10/2026, seed 43, janela 10–120 s (não pareada).\n"
    "CMF/ref100: campanha 19/11/2026, seeds 43/46/47, janela 18–120 s."
)

def fmt_label(ax, x, y, text, color, boxstyle="round,pad=0.25", dy=0.0, fontsize=9):
    ax.annotate(text, (x, y), textcoords="offset points", xytext=(8, 8 + dy),
                fontsize=fontsize, fontweight="bold", color=INK,
                bbox=dict(boxstyle=boxstyle, fc="white", ec=color, lw=1.4, alpha=0.95),
                zorder=8)

def base(ax, title, ylabel, xlabel="Seed da campanha", xticks=True):
    ax.set_title(title, pad=10)
    ax.set_ylabel(ylabel)
    ax.set_xlabel(xlabel)
    if xticks:
        ax.set_xticks(range(3))
        ax.set_xticklabels([f"seed {s}" for s in seeds])

def save(fig, name, note=True):
    if note:
        fig.text(0.5, 0.012, DISCLAIMER, ha="center", va="bottom", fontsize=8,
                 color="#555555", style="italic")
        fig.subplots_adjust(bottom=0.17, top=0.88)
    fig.savefig(OUT / name, dpi=300, bbox_inches="tight")
    plt.close(fig)
    print("salvo:", OUT / name)

# --------------------------- 1. Economia -------------------------------------
fig, ax = plt.subplots(figsize=(9, 5.5))
x = list(range(3))
y = cmf["economia_vs_ref100_pct"]
ax.plot(x, y, "-", color=GREEN, lw=2.8, label="CMF (GreenRAN)", zorder=5)
ax.fill_between(x, 0, y, color=GREEN_LT, alpha=0.55, zorder=2)
ax.scatter(x, y, s=190, marker="s", color=GREEN, edgecolor=GREEN_DK, lw=1.8, zorder=6)
for xi, yi in zip(x, y):
    fmt_label(ax, xi, yi, f"CMF {yi:.2f}%", GREEN)
ax.axhline(0, color=REF, lw=2.0, ls="--", label="ref100 (0% por definição)")
# ASGARD: mesmo eixo, mas marcador distinto e sem linha conectando (não pareado)
ax.scatter([2], [ASG_VAL["economia_vs_ref100_pct"]], s=280, marker="o",
           color=ASG, edgecolor="#8A5A00", lw=1.8, zorder=7, label="ASGARD (não pareado)")
ax.annotate("ASGARD 21,3%", (2, ASG_VAL["economia_vs_ref100_pct"]),
            textcoords="offset points", xytext=(-10, 12), ha="right", fontsize=9,
            fontweight="bold", color=INK,
            bbox=dict(boxstyle="round,pad=0.25", fc="white", ec=ASG, lw=1.4), zorder=8)
ax.set_ylim(-1.5, 25)
base(ax, "Economia de energia vs. referência", "Economia (%)")
ax.legend(loc="upper center", framealpha=0.95, ncol=3)
save(fig, "01_economia_energia.png")

# --------------------------- 2. Consumo --------------------------------------
fig, ax = plt.subplots(figsize=(9, 5.5))
yc = cmf["energia_kj"]; yr = ref["energia_kj"]
ax.plot(x, yc, "-", color=GREEN, lw=2.8, label="CMF (GreenRAN)", zorder=5)
ax.fill_between(x, min(yr), yc, color=GREEN_LT, alpha=0.5, zorder=2)
ax.scatter(x, yc, s=190, marker="s", color=GREEN, edgecolor=GREEN_DK, lw=1.8, zorder=6)
ax.plot(x, yr, "", color=REF, lw=2.2, ls="--", label="ref100", zorder=5)
ax.scatter(x, yr, s=150, marker="^", color=REF, edgecolor=GREEN_DK, lw=1.4, zorder=6)
for xi, yi in zip(x, yc): fmt_label(ax, xi, yi, f"CMF {yi:.1f} kJ", GREEN, dy=-16)
ax.scatter([2], [ASG_VAL["energia_kj"]], s=280, marker="o", color=ASG,
           edgecolor="#8A5A00", lw=1.8, zorder=7, label="ASGARD (não pareado)")
ax.annotate("ASGARD 301,7 kJ", (2, ASG_VAL["energia_kj"]),
            textcoords="offset points", xytext=(-10, -18), ha="right", fontsize=9,
            fontweight="bold", color=INK,
            bbox=dict(boxstyle="round,pad=0.25", fc="white", ec=ASG, lw=1.4), zorder=8)
ax.set_ylim(295, 345)
base(ax, "Consumo total de energia (janela de análise)", "Energia (kJ)")
ax.legend(loc="upper center", framealpha=0.95, ncol=3)
save(fig, "02_consumo_energia.png")

# --------------------------- 3. Potência aplicada ----------------------------
fig, ax = plt.subplots(figsize=(9, 5.5))
yp = cmf["potencia_aplicada_media_pct"]
ax.plot(x, yp, "-", color=GREEN, lw=2.8, label="CMF (GreenRAN)", zorder=5)
ax.fill_between(x, 0, yp, color=GREEN_LT, alpha=0.55, zorder=2)
ax.scatter(x, yp, s=190, marker="s", color=GREEN, edgecolor=GREEN_DK, lw=1.8, zorder=6)
for xi, yi in zip(x, yp): fmt_label(ax, xi, yi, f"CMF {yi:.1f}%", GREEN)
ax.axhline(100, color=REF, lw=2.0, ls="--", label="ref100 (fixo 100%)")
ax.scatter([2], [ASG_VAL["potencia_aplicada_media_pct"]], s=280, marker="o",
           color=ASG, edgecolor="#8A5A00", lw=1.8, zorder=7, label="ASGARD (não pareado)")
ax.annotate("ASGARD ~64%", (2, ASG_VAL["potencia_aplicada_media_pct"]),
            textcoords="offset points", xytext=(-10, -20), ha="right", fontsize=9,
            fontweight="bold", color=INK,
            bbox=dict(boxstyle="round,pad=0.25", fc="white", ec=ASG, lw=1.4), zorder=8)
ax.set_ylim(55, 106)
base(ax, "Potência média efetivamente aplicada", "Potência aplicada (%)")
ax.legend(loc="lower right", framealpha=0.95)
save(fig, "03_potencia_aplicada.png")

# --------------------------- 4. Latência -------------------------------------
quantis = [("latencia_media_ms", "Média"), ("latencia_mediana_ms", "Mediana"),
           ("latencia_p95_ms", "P95"), ("latencia_p99_ms", "P99"),
           ("latencia_max_ms", "Máximo")]
fig, ax = plt.subplots(figsize=(10, 6))
xp = list(range(len(quantis)))
ycmf = [statistics.mean(cmf[k]) for k, _ in quantis]
yref = [statistics.mean(ref[k]) for k, _ in quantis]
ax.plot(xp, ycmf, "-", color=GREEN, lw=2.8, label="CMF (GreenRAN, média 3 seeds)", zorder=5)
ax.fill_between(xp, 0, ycmf, color=GREEN_LT, alpha=0.45, zorder=2)
ax.scatter(xp, ycmf, s=190, marker="s", color=GREEN, edgecolor=GREEN_DK, lw=1.8, zorder=6)
ax.plot(xp, yref, "", color=REF, lw=2.2, ls="--", label="ref100 (média 3 seeds)", zorder=5)
ax.scatter(xp, yref, s=140, marker="^", color=REF, edgecolor=GREEN_DK, lw=1.3, zorder=6)
for xi, yi in zip(xp, ycmf):
    fmt_label(ax, xi, yi, f"CMF {yi:.2f}", GREEN, dy=12)
ax.set_xticks(xp); ax.set_xticklabels([q for _, q in quantis])
base(ax, "Latência — CMF × ref100 (3 seeds pareados)", "Latência (ms)", xlabel="Quantil", xticks=False)
ax.text(0.98, 0.62, "ASGARD: 4,16 ms (máx. veicular, escala/serviço distinto — ver aviso)",
        transform=ax.transAxes, ha="right", va="top", fontsize=8.5, color="#8A5A00",
        bbox=dict(boxstyle="round,pad=0.3", fc="white", ec=ASG, lw=1.2))
ax.legend(loc="upper left", framealpha=0.95, bbox_to_anchor=(0.0, 0.98))
save(fig, "04_latencia.png")

# --------------------------- 5. Perda ----------------------------------------
perdas = [("perda_agregada_pct", "Agregada"),
          ("perda_por_ue_media_pct", "Média por UE"),
          ("perda_por_ue_max_pct", "Máx. por UE")]
fig, ax = plt.subplots(figsize=(9, 5.5))
xp = list(range(len(perdas)))
yc = [statistics.mean(cmf[k]) for k, _ in perdas]
yr = [statistics.mean(ref[k]) for k, _ in perdas]
ax.plot(xp, yc, "-", color=GREEN, lw=2.8, label="CMF (média 3 seeds)", zorder=5)
ax.fill_between(xp, 0, yc, color=GREEN_LT, alpha=0.5, zorder=2)
ax.scatter(xp, yc, s=190, marker="s", color=GREEN, edgecolor=GREEN_DK, lw=1.8, zorder=6)
ax.plot(xp, yr, "", color=REF, lw=2.2, ls="--", label="ref100 (média 3 seeds)", zorder=5)
ax.scatter(xp, yr, s=140, marker="^", color=REF, edgecolor=GREEN_DK, lw=1.3, zorder=6)
for xi, yi in zip(xp, yc): fmt_label(ax, xi, yi, f"CMF {yi:.4f}%", GREEN, dy=12)
ax.set_xticks(xp); ax.set_xticklabels([p for _, p in perdas])
base(ax, "Perda de pacotes — CMF × ref100 (3 seeds pareados)", "Perda (%)", xlabel="Agregação", xticks=False)
ax.text(0.97, 0.58, "ASGARD: 2,31% (máx. veicular — escala distinta)",
        transform=ax.transAxes, ha="right", va="top", fontsize=8.3, color="#8A5A00",
        bbox=dict(boxstyle="round,pad=0.3", fc="white", ec=ASG, lw=1.2))
ax.legend(loc="upper center", framealpha=0.95, ncol=2)
save(fig, "05_perda_pacotes.png")

# --------------------------- 6. SLA ------------------------------------------
fig, ax = plt.subplots(figsize=(9, 5.5))
servicos = ["Câmera", "Sensor", "Geral (15 UEs)"]
valores_cmf = [100.0, 100.0, 100.0]   # 3/3, 12/12, 15/15 em todos os seeds
valores_ref = [100.0, 100.0, 100.0]
ax.plot(servicos, valores_cmf, "-", color=GREEN, lw=2.8, label="CMF (3/3, 12/12, 15/15)", zorder=5)
ax.fill_between(servicos, 90, valores_cmf, color=GREEN_LT, alpha=0.5, zorder=2)
ax.scatter(servicos, valores_cmf, s=200, marker="s", color=GREEN,
           edgecolor=GREEN_DK, lw=1.8, zorder=6)
ax.plot(servicos, valores_ref, "", color=REF, lw=2.2, ls="--", label="ref100", zorder=5)
ax.scatter(servicos, valores_ref, s=140, marker="^", color=REF,
           edgecolor=GREEN_DK, lw=1.3, zorder=6)
for xi, yi in zip(servicos, valores_cmf):
    fmt_label(ax, xi, yi, "CMF 100%", GREEN, dy=-18)
ax.set_ylim(90, 104)
base(ax, "SLA por serviço — conformidade", "UEs conformes (%)", xlabel="Serviço", xticks=False)
ax.text(0.98, 0.30, "Veículos (IMSI 16–20): NÃO AVALIADOS — sem limite formal no CMF.\n"
        "ASGARD: SLA veicular em paridade (0 em risco) — escala distinta.",
        transform=ax.transAxes, ha="right", va="top", fontsize=8.3, color="#8A5A00",
        bbox=dict(boxstyle="round,pad=0.3", fc="white", ec=ASG, lw=1.2))
ax.legend(loc="lower left", framealpha=0.95)
save(fig, "06_sla.png")

print("\nTodos os gráficos gerados em", OUT)
