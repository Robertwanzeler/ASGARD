#!/usr/bin/env python3
"""Analise de SLA por servico a partir do trace PDCP (somente leitura).

Limites formais: config/greenran_fixed_scenario.json
  camera  (IMSI 1-3)   : latencia <= 80 ms, throughput >= 25 Mbps
  sensor  (IMSI 4-15)  : latencia <= 500 ms, perda <= 5%
  vehicle (IMSI 16-20) : SEM limite formal no config do CMF -> nao avaliado

Uso: python3 analyze_sla.py <trace_dir> <label>
"""
import csv, json, statistics, sys
from pathlib import Path

WARMUP, END = 18.0, 120.0
CAMERA_IMSIS = set(range(1, 4))
SENSOR_IMSIS = set(range(4, 16))
VEHICLE_IMSIS = set(range(16, 21))
CAM_LAT_MS, CAM_TP_MBPS = 80.0, 25.0
SEN_LAT_MS, SEN_LOSS_PCT = 500.0, 5.0


def service(imsi):
    if imsi in CAMERA_IMSIS: return "camera"
    if imsi in SENSOR_IMSIS: return "sensor"
    if imsi in VEHICLE_IMSIS: return "vehicle"
    return "unknown"


def analyze(trace_dir, label):
    p = Path(trace_dir) / "DlPdcpStats.txt"
    # imsi -> {"delays":[], "tx":0, "rx":0, "rx_bytes":0, "tmin":inf, "tmax":0}
    per = {}
    with open(p) as fh:
        for line in fh:
            if line.startswith("%") or line.startswith("start") or not line.strip():
                continue
            parts = line.rstrip("\n").split("\t")
            if len(parts) < 15: continue
            try:
                t0 = float(parts[0]); t1 = float(parts[1])
            except ValueError: continue
            if not (WARMUP <= t0 <= END): continue
            try:
                imsi = int(parts[3]); tx = int(parts[6]); rx = int(parts[8])
                rx_bytes = int(parts[9]); delay_s = float(parts[10])
            except (ValueError, IndexError): continue
            d = per.setdefault(imsi, {"delays": [], "tx": 0, "rx": 0,
                                      "rx_bytes": 0, "tmin": t1, "tmax": t0})
            d["delays"].append(delay_s * 1000.0)
            d["tx"] += tx; d["rx"] += rx; d["rx_bytes"] += rx_bytes
            d["tmin"] = min(d["tmin"], t0); d["tmax"] = max(d["tmax"], t1)

    rows = []
    for imsi in sorted(per):
        d = per[imsi]
        lat = d["delays"]
        loss = max(0.0, (d["tx"] - d["rx"]) / d["tx"] * 100.0) if d["tx"] else None
        window = max(d["tmax"] - d["tmin"], 1e-6)
        tp = d["rx_bytes"] * 8.0 / window / 1_000_000.0
        svc = service(imsi)
        ok_lat = ok_tp = ok_loss = None
        if svc == "camera":
            ok_lat = statistics.mean(lat) <= CAM_LAT_MS
            ok_tp = tp >= CAM_TP_MBPS
        elif svc == "sensor":
            ok_lat = statistics.mean(lat) <= SEN_LAT_MS
            ok_loss = (loss is not None and loss <= SEN_LOSS_PCT)
        rows.append({
            "label": label, "imsi": imsi, "service": svc,
            "lat_mean_ms": statistics.mean(lat), "lat_max_ms": max(lat),
            "loss_pct": loss, "throughput_mbps": tp,
            "window_s": window, "n_samples": len(lat),
            "limit_lat_ms": CAM_LAT_MS if svc == "camera" else (SEN_LAT_MS if svc == "sensor" else None),
            "limit_tp_mbps": CAM_TP_MBPS if svc == "camera" else None,
            "limit_loss_pct": SEN_LOSS_PCT if svc == "sensor" else None,
            "ok_latency": ok_lat, "ok_throughput": ok_tp, "ok_loss": ok_loss,
            "compliant": (all(v is True for v in (ok_lat, ok_tp, ok_loss) if v is not None)
                          if svc in ("camera", "sensor") else None),
        })
    return rows


def main():
    trace_dir, label = sys.argv[1], sys.argv[2]
    rows = analyze(trace_dir, label)
    out = Path(__file__).resolve().parent / f"sla_por_servico_{label}.csv"
    with open(out, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        w.writeheader(); w.writerows(rows)
    print(f"salvo {out} ({len(rows)} IMSIs)")
    # resumo por servico
    from collections import defaultdict
    g = defaultdict(list)
    for r in rows: g[r["service"]].append(r)
    for svc in ("camera", "sensor", "vehicle"):
        rr = g[svc]
        if not rr: continue
        comp = [r["compliant"] for r in rr if r["compliant"] is not None]
        print(f"  {svc}: ues={len(rr)} | lat_media={statistics.mean(r['lat_mean_ms'] for r in rr):.3f}ms "
              f"| perda_media={statistics.mean(r['loss_pct'] for r in rr if r['loss_pct'] is not None):.4f}% "
              f"| tp_medio={statistics.mean(r['throughput_mbps'] for r in rr):.2f}Mbps "
              f"| compliant={sum(comp)}/{len(comp)}" if comp else
              f"  {svc}: ues={len(rr)} (sem limite formal -> nao avaliado)")


if __name__ == "__main__":
    main()
