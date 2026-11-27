#!/usr/bin/env python3
"""Comparação de braços CMF usando SOMENTE os KPIs do artigo (Fig. 6).

Adamczyk & Kliks (IEEE Comm. Mag. 2023), seção "Evaluation Results":
3 modos (disabled / prioritize MRO / prioritize MLB), descarte dos 15%
iniciais (warm-up: 150 s de 1.000 s no artigo) e 6 indicadores:

1. Mean BS load           -> média de utilization_ratio (decisões)
2. Mean user satisfaction -> SLA ponderado por serviço (ue_metrics)
3. Number of call blockages (CBs) -> linhas de UE fora do SLA (contagem)
4. Number of RLFs         -> linhas de UE com degradação severa (perda > 10%)
5. Number of handovers    -> N/A (cenário de potência, sem handover)
6. Ping-pong handovers    -> N/A (idem)

Além dos KPIs de rede, reporta conflitos por tipo (DCD/ICD/ImCD) e
vereditos por mensagem do CR Agent (ledger CMF).
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from collections import Counter
from pathlib import Path
from typing import Any

SERVICE_WEIGHTS = {"camera": 0.35, "vehicle": 0.35, "sensor": 0.20, "background": 0.10}
WARMUP_FRACTION = 0.15  # artigo: 150 s descartados de 1.000 s
RLF_LOSS_THRESHOLD = 0.10  # degradação severa ~ radio link failure

MODE_ALIASES = {
    "disabled": "no mitigation (artigo: disabled)",
    "priority_service": "prioritize MRO (serviço)",
    "priority_energy": "prioritize MLB (energia)",
}


def _fraction(values: list[bool]) -> float:
    return sum(values) / len(values) if values else 0.0


def _loss_percent(row: sqlite3.Row) -> float:
    value = row["packet_loss_percent"]
    if value is not None:
        return max(0.0, float(value))
    rate = row["packet_loss_rate"]
    if rate is not None:
        return max(0.0, float(rate)) * 100.0
    return 0.0


def _sla_ok(row: sqlite3.Row, device: str) -> bool:
    if device == "camera":
        return (
            float(row["throughput_kbps"] or 0.0) >= 25_000.0
            and float(row["latency_us"] or 0.0) <= 100_000.0
        )
    if device == "vehicle":
        return float(row["latency_us"] or 0.0) <= 20_000.0 and _loss_percent(row) <= 1.0
    if device == "sensor":
        return (
            float(row["latency_us"] or 0.0) <= 500_000.0 and _loss_percent(row) <= 5.0
        )
    return True


def _article_kpis(run_dir: Path) -> dict[str, Any]:
    db_path = run_dir / "rapp_data_lake.db"
    if not db_path.is_file():
        raise FileNotFoundError(f"Data Lake ausente: {db_path}")
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        decisions = conn.execute(
            "SELECT * FROM decisions_history ORDER BY id"
        ).fetchall()
        ue_rows = conn.execute("SELECT * FROM ue_metrics ORDER BY id").fetchall()
        metrics = conn.execute("SELECT * FROM extended_metrics ORDER BY id").fetchall()
    finally:
        conn.close()

    total_decisions = len(decisions)
    # População PÓS-warmup (protocolo do artigo: descarta 15% inicial,
    # "initial instability"). A população completa fica reportada ao lado
    # para transparência (é a população do avaliador do repo).
    warmup_dec = int(total_decisions * WARMUP_FRACTION)
    decisions_warm = decisions[warmup_dec:] or decisions[-1:]
    n_dec_warm = len(decisions_warm)
    ue_warm = ue_rows[int(len(ue_rows) * WARMUP_FRACTION):] or ue_rows[-1:]
    metrics_warm = metrics[int(len(metrics) * WARMUP_FRACTION):] or metrics[-1:]

    # Conflitos/resoluções do caminho do artigo (todas as decisões).
    conflicts = Counter()
    sources = Counter()
    for row in decisions:
        raw = row["rapp_cmf_result_json"] if "rapp_cmf_result_json" in row.keys() else None
        if not raw:
            continue
        try:
            cmf = json.loads(raw)
        except (TypeError, ValueError):
            continue
        sources[cmf.get("classification_source") or "none"] += 1
        for conflict in cmf.get("article_conflicts") or []:
            conflicts[str(conflict.get("origin") or "?")] += 1
        for conflict in cmf.get("implicit_conflicts") or []:
            conflicts["imcd"] += 1

    def network_kpis(dec_slice, ue_slice, met_slice):
        utilization = [
            float(row["utilization_ratio"] or 0.0)
            for row in dec_slice
            if row["utilization_ratio"] is not None
        ]
        mean_load = sum(utilization) / len(utilization) if utilization else 0.0
        failures = {"camera": 0, "vehicle": 0, "sensor": 0}
        severe = 0
        scores: dict[str, float] = {}
        for device in ("camera", "vehicle", "sensor"):
            rows_dev = [
                row for row in ue_slice
                if str(row["device_type"] or "").lower() == device
            ]
            if device == "sensor":
                rows_dev = [
                    row for row in rows_dev
                    if float(row["latency_us"] or 0.0) > 0.0
                    or float(row["throughput_kbps"] or 0.0) > 0.0
                    or float(row["tx_bytes"] or 0.0) > 0.0
                    or float(row["rx_bytes"] or 0.0) > 0.0
                ]
            ok_flags = [_sla_ok(row, device) for row in rows_dev]
            scores[device] = _fraction(ok_flags)
            failures[device] = len(rows_dev) - sum(ok_flags)
            severe += sum(
                1 for row in rows_dev if _row_loss_rate(row) > RLF_LOSS_THRESHOLD
            )
        background_ok = [
            float(row["latency_p95_per_ue_us"] or 0.0) <= 2_000_000.0
            and float(row["global_packet_loss_rate"] or 0.0) <= 0.10
            for row in met_slice
        ]
        scores["background"] = _fraction(background_ok)
        satisfaction = sum(
            SERVICE_WEIGHTS[key] * scores[key] for key in SERVICE_WEIGHTS
        )
        return {
            "mean_bs_load": round(mean_load, 6),
            "mean_user_satisfaction": round(satisfaction, 6),
            "satisfaction_by_service": {k: round(v, 6) for k, v in scores.items()},
            "sla_failures_by_service": dict(failures),
            "call_blockages": sum(failures.values()),
            "rlfs": severe,
            "handovers": None,
            "ping_pong_handovers": None,
            "handovers_note": "N/A: cenário GreenRAN é de controle de potência (sem handover)",
        }

    return {
        "run_dir": str(run_dir),
        "decisions_total": total_decisions,
        "decisions_after_warmup": n_dec_warm,
        "warmup_discarded_fraction": WARMUP_FRACTION,
        # Protocolo do artigo (população pós-warmup) — primário.
        "article_kpis": network_kpis(decisions_warm, ue_warm, metrics_warm),
        # População completa (igual ao avaliador do repo) — transparência.
        "article_kpis_full_population": network_kpis(decisions, ue_rows, metrics),
        "cmf_detections": {
            "classification_source": dict(sources),
            "conflicts_by_origin": dict(conflicts),
        },
        "cr_message_verdicts": _ledger_verdicts(run_dir),
    }


def _row_loss_rate(row: sqlite3.Row) -> float:
    try:
        rate = row["packet_loss_rate"]
        if rate is not None:
            return max(0.0, float(rate))
    except (IndexError, KeyError):
        pass
    try:
        value = row["packet_loss_percent"]
        if value is not None:
            return max(0.0, float(value)) / 100.0
    except (IndexError, KeyError):
        pass
    return 0.0


def _ledger_verdicts(run_dir: Path) -> dict[str, Any]:
    db_path = run_dir / "cmf_control_ledger.db"
    if not db_path.is_file():
        return {"ledger_present": False}
    conn = sqlite3.connect(str(db_path))
    try:
        rows = conn.execute(
            "SELECT source, verdict, COUNT(*) FROM cmf_control_ledger "
            "GROUP BY source, verdict ORDER BY source, verdict"
        ).fetchall()
    finally:
        conn.close()
    counts = [f"{source}/{verdict}={count}" for source, verdict, count in rows]
    return {"ledger_present": True, "by_source_verdict": counts}


def _delta(value: float, reference: float) -> float | None:
    if reference is None or abs(reference) < 1e-12:
        return None
    return round((value - reference) / abs(reference) * 100.0, 2)


def build_comparison(arms: list[tuple[str, Path]]) -> dict[str, Any]:
    reports = {}
    for label, run_dir in arms:
        reports[label] = _article_kpis(run_dir)
    ref_label, _ref_dir = arms[0]
    ref = reports[ref_label]["article_kpis"]
    for label, report in reports.items():
        if label == ref_label:
            continue
        kpis = report["article_kpis"]
        report["delta_vs_" + ref_label] = {
            "mean_bs_load_pct": _delta(kpis["mean_bs_load"], ref["mean_bs_load"]),
            "mean_user_satisfaction_pct": _delta(
                kpis["mean_user_satisfaction"], ref["mean_user_satisfaction"]
            ),
            "call_blockages_pct": _delta(kpis["call_blockages"], ref["call_blockages"]),
            "rlfs_pct": _delta(kpis["rlfs"], ref["rlfs"]),
        }
    return {
        "schema": "greenran.cmf_article_kpis.v1",
        "kpi_source": "Adamczyk & Kliks 2023, Evaluation Results (Fig. 6)",
        "warmup_discard": WARMUP_FRACTION,
        "arms": reports,
    }


def _print_markdown(report: dict[str, Any]) -> None:
    print("População pós-warmup (protocolo do artigo, 15% descartados):")
    print("| Modo | Mean BS load | User satisfaction | CBs | RLFs | Conflitos (origem) |")
    print("|---|---|---|---|---|---|")
    for label, data in report["arms"].items():
        kpis = data["article_kpis"]
        det = data["cmf_detections"]
        origin = ", ".join(
            f"{k}:{v}" for k, v in sorted(det["conflicts_by_origin"].items())
        ) or "—"
        src = ", ".join(
            f"{k}:{v}" for k, v in sorted(det["classification_source"].items()) if k != "none"
        ) or "0 conflitos"
        print(
            f"| {label} | {kpis['mean_bs_load']:.4f} | "
            f"{kpis['mean_user_satisfaction']:.4f} | {kpis['call_blockages']} | "
            f"{kpis['rlfs']} | {origin} ({src}) |"
        )
    print("\nPopulação completa (igual ao avaliador do repo):")
    print("| Modo | Satisfaction | CBs | RLFs |")
    print("|---|---|---|---|")
    for label, data in report["arms"].items():
        kpis = data["article_kpis_full_population"]
        print(
            f"| {label} | {kpis['mean_user_satisfaction']:.4f} | "
            f"{kpis['call_blockages']} | {kpis['rlfs']} |"
        )
    ref_label = next(iter(report["arms"]))
    print(f"\nDeltas vs. '{ref_label}' (pós-warmup; load sujeito a variância entre runs):")
    for label, data in report["arms"].items():
        delta = data.get(f"delta_vs_{ref_label}")
        if not delta:
            continue
        pretty = ", ".join(f"{k}={v}%" for k, v in delta.items() if v is not None)
        print(f"  {label}: {pretty}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--arm", action="append", default=[],
        help="label=run_dir (repita para cada braço; o primeiro é a referência)",
    )
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()

    pairs = args.arm or [
        f"disabled={Path('runs/cmf_article_disabled_seed46')}",
        f"shadow_fig2={Path('runs/cmf_article_shadow_fig2_feeder_seed46')}",
        f"standalone_pservice={Path('runs/cmf_article_standalone_fig2_pservice_seed46')}",
        f"standalone_penergy={Path('runs/cmf_article_standalone_fig2_penergy_seed46')}",
    ]
    arms = []
    for item in pairs:
        label, _, run_dir = item.partition("=")
        arms.append((label, Path(run_dir).expanduser().resolve()))
    report = build_comparison(arms)
    text = json.dumps(report, indent=1, ensure_ascii=False)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text + "\n", encoding="utf-8")
        print(f"[compare] relatório salvo em {args.output}")
    _print_markdown(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
