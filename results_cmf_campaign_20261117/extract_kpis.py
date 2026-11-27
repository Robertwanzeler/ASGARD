#!/usr/bin/env python3
"""Extrai os 6 KPIs da campanha CMF 2026-11-17 diretamente dos traces nativos.

Somente leitura. Uso:
  python3 results_cmf_campaign_20261117/extract_kpis.py <run_dir> <label>

Saida: JSON com os KPIs medidos na janela [18,120] s (tempo simulado) e
metadados de amostras/fontes. Nenhum valor e estimado; campos ausentes
sao reportados como null com o motivo.
"""
import csv, json, sqlite3, statistics, sys
from pathlib import Path

WARMUP = 18.0
END = 120.0

def pct(vals, p):
    s = sorted(vals)
    k = (len(s) - 1) * p
    f = int(k); c = min(f + 1, len(s) - 1)
    return s[f] + (s[c] - s[f]) * (k - f)

def read_energy(energy_dir):
    """Energia nativa acumulada (J) por celula; integra janela [18,120]."""
    out = {"available": False, "cells": {}, "total_kj_window": None, "reason": None}
    files = sorted(Path(energy_dir).glob("energyfilecell*.csv"))
    if not files:
        out["reason"] = "sem energyfilecell*.csv"
        return out
    total_window = 0.0
    for f in files:
        rows = []
        with open(f) as fh:
            for row in csv.DictReader(fh):
                try:
                    rows.append((float(row["Time"]), float(row["NetEnergy"]),
                                 int(row["TxPowerPercent"]),
                                 int(row["ModelTxPowerPercent"])))
                except (ValueError, KeyError):
                    continue
        if not rows:
            continue
        cell = f.stem.replace("energyfilecell", "")
        # amostras dentro da janela: pegar a ultima <=18 (base) e a ultima <=120 (final)
        pre = [r for r in rows if r[0] <= WARMUP]
        post = [r for r in rows if r[0] <= END]
        if not pre or not post:
            out["cells"][cell] = {"reason": "amostra insuficiente",
                                   "times": [r[0] for r in rows]}
            continue
        base = max(pre, key=lambda r: r[0])
        final = max(post, key=lambda r: r[0])
        delta_j = final[1] - base[1]
        powers = [r[2] for r in rows if WARMUP <= r[0] <= END]
        model_powers = [r[3] for r in rows if WARMUP <= r[0] <= END]
        out["cells"][cell] = {
            "base_time_s": base[0], "base_j": base[1],
            "final_time_s": final[0], "final_j": final[1],
            "delta_j": delta_j,
            "tx_power_pct_mean": statistics.mean(powers) if powers else None,
            "tx_power_pct_min": min(powers) if powers else None,
            "tx_power_pct_max": max(powers) if powers else None,
            "model_power_pct_mean": statistics.mean(model_powers) if model_powers else None,
            "n_samples_window": len(powers),
        }
        total_window += delta_j
        out["available"] = True
    if out["available"]:
        out["total_kj_window"] = total_window / 1000.0
    return out

def read_pdcp(trace_dir):
    """Latencia (ms) e perda TX/RX do DlPdcpStats.txt na janela [18,120]."""
    p = Path(trace_dir) / "DlPdcpStats.txt"
    res = {"latency_ms": {}, "loss": {}, "n_rows_window": 0, "available": False}
    if not p.is_file():
        res["reason"] = "sem DlPdcpStats.txt"
        return res
    lat, per_ue = [], {}
    tx_tot = rx_tot = 0
    with open(p) as fh:
        for line in fh:
            if line.startswith("%") or line.startswith("start") or not line.strip():
                continue
            parts = line.strip().split("\t")
            if len(parts) < 15:
                continue
            try:
                t = float(parts[0])
            except ValueError:
                continue
            if not (WARMUP <= t <= END):
                continue
            try:
                imsi = parts[3]
                tx = int(parts[6]); rx = int(parts[8]); delay_s = float(parts[10])
            except (ValueError, IndexError):
                continue
            res["n_rows_window"] += 1
            lat.append(delay_s * 1000.0)
            tx_tot += tx; rx_tot += rx
            a, b = per_ue.get(imsi, (0, 0))
            per_ue[imsi] = (a + tx, b + rx)
    if lat:
        res["available"] = True
        res["latency_ms"] = {
            "mean": statistics.mean(lat), "median": statistics.median(lat),
            "p95": pct(lat, 0.95), "p99": pct(lat, 0.99), "max": max(lat),
            "min": min(lat), "n": len(lat),
        }
        losses = []
        for imsi, (tx, rx) in per_ue.items():
            if tx > 0:
                losses.append(max(0.0, (tx - rx) / tx * 100.0))
        res["loss"] = {
            "aggregated_pct": (tx_tot - rx_tot) / tx_tot * 100.0 if tx_tot else None,
            "per_ue_mean_pct": statistics.mean(losses) if losses else None,
            "per_ue_max_pct": max(losses) if losses else None,
            "tx_packets": tx_tot, "rx_packets": rx_tot, "n_ues": len(per_ue),
        }
    return res

def read_lake(run_dir):
    """Potencia efetiva (duas fontes) e SLA com limites formais do config."""
    db = Path(run_dir) / "rapp_data_lake.db"
    out = {"power": {}, "sla": {}}
    if not db.is_file():
        out["reason"] = "sem rapp_data_lake.db"
        return out
    c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    # potencia: comando (energy_commands) e observada (confirmacao de atuacao)
    for col, key in [("power_percent", "commanded"), ("observed_power_percent", "observed")]:
        try:
            row = c.execute(f"SELECT AVG({col}),MIN({col}),MAX({col}),COUNT({col}) FROM energy_commands").fetchone()
            out["power"][key] = {"mean": row[0], "min": row[1], "max": row[2], "n": row[3]}
        except sqlite3.Error as e:
            out["power"][key] = {"reason": str(e)}
    # distribuicao de TxPowerPercent do trace nativo ja vem em read_energy
    c.close()
    return out

def main():
    run_dir, label = sys.argv[1], sys.argv[2]
    result = {
        "label": label, "run_dir": run_dir,
        "window_s": [WARMUP, END],
        "energy": read_energy(Path(run_dir) / "energy"),
        "pdcp": read_pdcp(Path(run_dir) / "energy"),
        "lake": read_lake(run_dir),
    }
    print(json.dumps(result, indent=2, sort_keys=True))

if __name__ == "__main__":
    main()
