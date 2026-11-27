#!/usr/bin/env python3
"""Consolida os KPIs extraidos em CSVs brutos e agregados (campanha 2026-11-17)."""
import csv, json, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent

def load(label):
    p = ROOT / f"{label}_kpis.json"
    return json.loads(p.read_text()) if p.is_file() else None

def main():
    labels = sys.argv[1:] or ["cmf_seed46", "ref100_seed46"]
    rows = []
    for label in labels:
        d = load(label)
        if not d:
            continue
        e = d["energy"]; p = d["pdcp"]["latency_ms"]; l = d["pdcp"]["loss"]
        cells = e.get("cells", {})
        pow_mean = [c["tx_power_pct_mean"] for c in cells.values() if c.get("tx_power_pct_mean") is not None]
        pow_min = [c["tx_power_pct_min"] for c in cells.values() if c.get("tx_power_pct_min") is not None]
        pow_max = [c["tx_power_pct_max"] for c in cells.values() if c.get("tx_power_pct_max") is not None]
        rows.append({
            "label": label,
            "janela_s": "18-120",
            "energia_kj": e.get("total_kj_window"),
            "potencia_aplicada_media_pct": sum(pow_mean)/len(pow_mean) if pow_mean else None,
            "potencia_aplicada_min_pct": min(pow_min) if pow_min else None,
            "potencia_aplicada_max_pct": max(pow_max) if pow_max else None,
            "latencia_media_ms": p.get("mean"),
            "latencia_mediana_ms": p.get("median"),
            "latencia_p95_ms": p.get("p95"),
            "latencia_p99_ms": p.get("p99"),
            "latencia_max_ms": p.get("max"),
            "perda_agregada_pct": l.get("aggregated_pct"),
            "perda_por_ue_media_pct": l.get("per_ue_mean_pct"),
            "perda_por_ue_max_pct": l.get("per_ue_max_pct"),
            "tx_packets": l.get("tx_packets"),
            "rx_packets": l.get("rx_packets"),
            "amostras_pdcp": p.get("n"),
        })
    if not rows:
        print("sem dados"); return
    out = ROOT / "kpis_consolidados.csv"
    with open(out, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        w.writeheader(); w.writerows(rows)
    print(f"salvo {out} ({len(rows)} linhas)")
    # economia se houver referencia
    ref = next((r for r in rows if str(r["label"]).startswith("ref100")), None)
    for r in rows:
        if ref and str(r["label"]).startswith("cmf") and r["energia_kj"] and ref["energia_kj"]:
            r["economia_vs_ref100_pct"] = (ref["energia_kj"] - r["energia_kj"]) / ref["energia_kj"] * 100
    out2 = ROOT / "kpis_consolidados_com_economia.csv"
    with open(out2, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        w.writeheader(); w.writerows(rows)
    print(f"salvo {out2}")

if __name__ == "__main__":
    main()
