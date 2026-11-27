#!/usr/bin/env python3
"""Publica amostras de UE do Data Lake no InfluxDB usado pelo Grafana.

O dashboard legado ``per_UE_stats`` espera uma measurement por UE/campo.
Este sincronizador é deliberadamente somente de observabilidade: não altera
o SQLite, não apaga measurements e só publica campos que existem no lake.
"""

import argparse
import bisect
import json
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / 'src'
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from energy_calibration import load_calibration, state_power_w, virtual_infrastructure_power_w


def _measurement(value):
    return str(value).replace('\\', '\\\\').replace(' ', '\\ ' ).replace(',', '\\,')


def _tag(value):
    return _measurement(value).replace('=', '\\=')


def _line(measurement, value, timestamp):
    return f"{_measurement(measurement)} value={float(value)} {int(timestamp) * 1_000_000_000}"


def _operational_line(row):
    """Uma série tipada por UE para consultas agregadas no Grafana."""
    service = row['device_type'] or 'unknown'
    fields = {
        'cell_id': row['cell_id'],
        'latency_p95_ms': (
            row['latency_p95_us'] / 1000.0
            if row['latency_p95_us'] is not None else None
        ),
        'latency_ms': (
            row['latency_us'] / 1000.0
            if row['latency_us'] is not None else None
        ),
        'jitter_ms': row['jitter_us'] / 1000.0 if row['jitter_us'] is not None else None,
        'packet_loss_pct': row['packet_loss_percent'],
        'throughput_mbps': (
            row['throughput_kbps'] / 1000.0
            if row['throughput_kbps'] is not None else None
        ),
        'backlog_kb': row['backlog_bytes'] / 1024.0 if row['backlog_bytes'] is not None else None,
        'pdcp_tx_pdus': row['tx_pdus'],
    }
    encoded = [f'{name}={float(value)}' for name, value in fields.items() if value is not None]
    if not encoded:
        return None
    tags = f"service={_tag(service)},ue={int(row['imsi'])}"
    return f"greenran_ue_metrics,{tags} {','.join(encoded)} {int(row['timestamp']) * 1_000_000_000}"


def _service_line(timestamp, service, rows):
    """Resume todos os UEs de um serviço em um ponto por snapshot."""
    def numbers(field, divisor=1.0):
        return [row[field] / divisor for row in rows if row[field] is not None]

    # Keep the service summary on the same evidence rule used by the
    # baseline-vs-TA-SAM comparison: a latency sample without traffic or a
    # usable PDCP provenance is not a real service observation.
    latency_p95 = [
        row['latency_p95_us'] / 1000.0
        for row in rows
        if row['latency_p95_us'] is not None
        and not (
            str(row['pdcp_provenance'] or '') in ('', 'unavailable')
            and int(row['tx_pdus'] or 0) == 0
            and int(row['rx_pdus'] or 0) == 0
        )
    ]
    latency_mean = numbers('latency_us', 1000.0)
    packet_loss = numbers('packet_loss_percent')
    jitter = numbers('jitter_us', 1000.0)
    backlog = numbers('backlog_bytes', 1024.0)
    throughput = numbers('throughput_kbps', 1000.0)
    pdus = numbers('tx_pdus')
    fields = {
        'latency_p95_ms': max(latency_p95) if latency_p95 else None,
        'latency_ms': sum(latency_mean) / len(latency_mean) if latency_mean else None,
        'packet_loss_pct': max(packet_loss) if packet_loss else None,
        'jitter_ms': max(jitter) if jitter else None,
        'backlog_kb': sum(backlog) / len(backlog) if backlog else None,
        'throughput_mbps': sum(throughput) if throughput else None,
        'pdcp_tx_pdus': sum(pdus) if pdus else None,
    }
    encoded = [f'{name}={float(value)}' for name, value in fields.items() if value is not None]
    if not encoded:
        return None
    return (
        f"greenran_service_metrics,service={_tag(service)} "
        f"{','.join(encoded)} {int(timestamp) * 1_000_000_000}"
    )


def _as_float(value):
    """Converte para float sem fabricar zero; None e lixo viram omissão.

    Snapshots JSON trazem 0 (int) para campos que o Influx provisionou como
    float — escrever inteiro neles causa conflito de tipo (HTTP 400 partial
    write) e congela o sincronizador.
    """
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _summary_line(measurement, fields, timestamp, tags=''):
    """Encode a legacy Grafana summary without fabricating unavailable values."""
    encoded = []
    for name, value in fields.items():
        if value is None:
            continue
        if isinstance(value, bool):
            encoded.append(f'{name}={1 if value else 0}i')
        elif isinstance(value, int):
            encoded.append(f'{name}={value}i')
        else:
            encoded.append(f'{name}={float(value)}')
    if not encoded:
        return None
    suffix = f',{tags}' if tags else ''
    return f'{measurement}{suffix} {",".join(encoded)} {int(timestamp) * 1_000_000_000}'


def _legacy_app_summary_points(conn, rows):
    """Bridge Data Lake snapshots to measurements used by the legacy panels.

    The current rApp writes app2/app3 snapshots to SQLite, while the older
    Grafana dashboards still query app*_summary.  Keep the bridge in this
    synchronizer so both dashboard generations show the same completed run.
    """
    points = []

    for row in conn.execute(
        'SELECT timestamp, snapshot_json FROM app2_snapshots '
        'WHERE timestamp IS NOT NULL ORDER BY timestamp ASC'
    ):
        try:
            snapshot = json.loads(row['snapshot_json'] or '{}')
        except (TypeError, ValueError, json.JSONDecodeError):
            continue
        sensors = snapshot.get('sensors', {}) or {}
        readings = snapshot.get('readings', {}) or {}
        network = snapshot.get('network', {}) or {}
        fields = {
            'sensors_total': int(sensors.get('total', 0) or 0),
            'sensors_active': int(sensors.get('active', 0) or 0),
            'sensors_connected': int(sensors.get('connected', sensors.get('active', 0)) or 0),
            'sensors_error': int(sensors.get('error', 0) or 0),
            'sensors_low_battery': int(sensors.get('low_battery', 0) or 0),
            # Campos sempre float no Influx: snapshots podem trazer 0 (int) e
            # um conflito de tipo rejeita o lote inteiro (HTTP 400).
            'avg_temperature': _as_float(readings.get('avg_temperature_c')),
            'avg_humidity': _as_float(readings.get('avg_humidity_percent')),
            # Keep the legacy Influx field type stable (it was provisioned as
            # integer); JSON snapshots may encode the same zero as 0.0.
            'avg_soil_conductivity': int(readings.get('avg_soil_conductivity', 0) or 0),
            'avg_battery_percent': _as_float(readings.get('avg_battery_percent')),
            'avg_power_mw': _as_float(readings.get('avg_power_mw')),
            'packet_loss': _as_float(network.get('packet_loss_percent')),
            'avg_sensor_latency_ms': _as_float(network.get('avg_latency_ms')),
            'avg_rssi_dbm': _as_float(network.get('avg_rssi_dbm')),
            'network_utilization_percent': _as_float(network.get('network_utilization_percent')),
            'delivery_success_percent': _as_float(network.get('delivery_success_percent', 100.0)),
            'tx_packets': int(network.get('tx_packets', 0) or 0),
            'rx_packets': int(network.get('rx_packets', 0) or 0),
            'lost_packets': int(network.get('lost_packets', 0) or 0),
            'alerts_count': len(snapshot.get('alerts', []) or []),
        }
        line = _summary_line('app2_summary', fields, row['timestamp'])
        if line:
            points.append(line)

    for row in conn.execute(
        'SELECT timestamp, snapshot_json FROM app3_snapshots '
        'WHERE timestamp IS NOT NULL ORDER BY timestamp ASC'
    ):
        try:
            snapshot = json.loads(row['snapshot_json'] or '{}')
        except (TypeError, ValueError, json.JSONDecodeError):
            continue
        vehicles = snapshot.get('vehicles', {}) or {}
        network = snapshot.get('network', {}) or {}
        fields = {
            'total_vehicles': int(vehicles.get('total_vehicles', 0) or 0),
            'ego_present': bool(vehicles.get('ego_present', False)),
            'high_risk_vehicles': int(vehicles.get('high_risk_vehicles', 0) or 0),
            'medium_risk_vehicles': int(vehicles.get('medium_risk_vehicles', 0) or 0),
            'degraded_autonomy_vehicles': int(vehicles.get('degraded_autonomy_vehicles', 0) or 0),
            'max_latency_ms': _as_float(network.get('max_latency_ms', vehicles.get('max_latency_ms', 0.0))),
            'max_packet_loss_percent': _as_float(network.get('max_packet_loss_percent', vehicles.get('max_packet_loss_percent', 0.0))),
            'max_speed_mps': _as_float(network.get('max_speed_mps', vehicles.get('max_speed_mps', 0.0))),
            'events_count': int(snapshot.get('events_count', 0) or 0),
        }
        line = _summary_line(
            'app3_summary', fields, row['timestamp'],
            tags='app=app3_veicular,source=ns3_pdcp_real',
        )
        if line:
            points.append(line)

    # Leituras individuais da App2 alimentam o painel "Temperatura por
    # Sensor".  Elas também existem no Data Lake histórico, mas não eram
    # exportadas pelo sincronizador de UEs.
    for row in conn.execute(
        'SELECT timestamp, sensor_id, sensor_type, status, domain, connectivity, '
        'gateway_id, value, battery_percent, latency_ms, packet_loss_percent, '
        'rssi_dbm, power_mw FROM app2_sensor_readings '
        'WHERE timestamp IS NOT NULL AND value IS NOT NULL '
        'ORDER BY timestamp ASC, sensor_id ASC'
    ):
        tags = ','.join([
            f'sensor_id={_tag(row["sensor_id"])}',
            f'type={_tag(row["sensor_type"] or "unknown")}',
            f'status={_tag(row["status"] or "unknown")}',
            f'connectivity={_tag(row["connectivity"] or "unknown")}',
            f'gateway_id={_tag(row["gateway_id"] or "unknown")}',
            f'domain={_tag(row["domain"] or "unknown")}',
        ])
        fields = {
            'value': row['value'],
            'battery_percent': row['battery_percent'],
            'latency_ms': row['latency_ms'],
            'packet_loss_percent': row['packet_loss_percent'],
            'rssi_dbm': row['rssi_dbm'],
            'power_mw': row['power_mw'],
        }
        encoded = [f'{name}={float(value)}' for name, value in fields.items() if value is not None]
        if encoded:
            points.append(
                f'sensor_reading,{tags} {",".join(encoded)} '
                f'{int(row["timestamp"]) * 1_000_000_000}'
            )

    # App1 has no dedicated table in this run.  Publish only camera metrics
    # that are actually present in ue_metrics; unavailable visual/event fields
    # remain explicit zero values for the legacy panel schema.
    grouped = {}
    for row in rows:
        if (row['device_type'] or '').lower() != 'camera':
            continue
        grouped.setdefault(int(row['timestamp']), []).append(row)
    for timestamp, camera_rows in grouped.items():
        latencies = [float(r['latency_us']) / 1000.0 for r in camera_rows if r['latency_us'] is not None]
        fields = {
            'events_total': 0,
            'events_open': 0,
            'events_validated': 0,
            'analyses_total': 0,
            'analyses_critical': 0,
            'visual_risk_score': 0.0,
            'motion_intensity': 0.0,
            'videos_uploaded': 0,
            'videos_valid': 0,
            'videos_with_artifacts': 0,
            'stored_megabytes': 0.0,
            'cameras_total': len(camera_rows),
            'cameras_enabled': len(camera_rows),
            'cameras_bound': len(camera_rows),
            'cameras_evidence_ready': 0,
            'cameras_critical_active': 0,
            'avg_latency_ms': sum(latencies) / len(latencies) if latencies else None,
            'active_cameras': len(camera_rows),
        }
        line = _summary_line('app1_summary', fields, timestamp, tags='app=app1_vigilancia')
        if line:
            points.append(line)

    return points


def _energy_comparison_points(conn):
    """Publish the 100% baseline versus applied ASGARD power state.

    ``power_w`` is generated by the versioned RU/mmWave calibration model;
    it is deliberately labelled as modeled energy rather than a physical
    wattmeter reading.  The 100% baseline is recalculated using the same
    topology and calibration as each ASGARD command, making the comparison
    meaningful even if the number of active radio units changes between runs.
    """
    try:
        calibration = load_calibration()
        rows = conn.execute(
            'SELECT timestamp, power_percent, applied_power_percent, power_w, '
            'ru_count, mmwave_count, calibration_version, energy_reference_source '
            'FROM energy_commands WHERE timestamp IS NOT NULL '
            'ORDER BY timestamp ASC, id ASC'
        ).fetchall()
    except (sqlite3.Error, ValueError):
        return []

    points = []
    for row in rows:
        try:
            applied_percent = row['applied_power_percent']
            if applied_percent is None:
                applied_percent = row['power_percent']
            applied_percent = max(0.0, min(100.0, float(applied_percent)))
            ru_count = max(0, int(row['ru_count'] or 0))
            mmwave_count = max(0, int(row['mmwave_count'] or 0))
            if ru_count + mmwave_count <= 0:
                continue
            baseline_power_w = state_power_w(calibration, ru_count, mmwave_count, 100.0)
            asgard_power_w = row['power_w']
            if asgard_power_w is None:
                asgard_power_w = state_power_w(
                    calibration, ru_count, mmwave_count, applied_percent,
                )
            asgard_power_w = float(asgard_power_w)
            if baseline_power_w <= 0.0 or asgard_power_w < 0.0:
                continue
        except (TypeError, ValueError):
            continue

        saved_power_w = max(0.0, baseline_power_w - asgard_power_w)
        telemetry = conn.execute(
            'SELECT COUNT(DISTINCT imsi), COALESCE(SUM(throughput_kbps), 0) '
            'FROM ue_metrics WHERE timestamp BETWEEN ? AND ?',
            (int(row['timestamp']) - 5, int(row['timestamp']) + 5),
        ).fetchone()
        ue_count = int(telemetry[0] or 0)
        throughput_mbps = float(telemetry[1] or 0.0) / 1000.0
        du_count = max(1, mmwave_count)
        virtual_baseline_w = virtual_infrastructure_power_w(
            calibration, ru_count=ru_count, mmwave_count=mmwave_count,
            du_count=du_count, ue_count=ue_count,
            throughput_mbps=throughput_mbps, power_percent=100.0,
        )
        virtual_asgard_w = virtual_infrastructure_power_w(
            calibration, ru_count=ru_count, mmwave_count=mmwave_count,
            du_count=du_count, ue_count=ue_count,
            throughput_mbps=throughput_mbps, power_percent=applied_percent,
        )
        virtual_saved_w = max(0.0, virtual_baseline_w - virtual_asgard_w)
        fields = {
            'baseline_power_percent': 100.0,
            'asgard_power_percent': applied_percent,
            'power_reduction_percent': max(0.0, 100.0 - applied_percent),
            'modeled_energy_saving_percent': 100.0 * saved_power_w / baseline_power_w,
            'baseline_power_w': baseline_power_w,
            'asgard_power_w': asgard_power_w,
            'saved_power_w': saved_power_w,
            'virtual_baseline_power_w': virtual_baseline_w,
            'virtual_asgard_power_w': virtual_asgard_w,
            'virtual_saved_power_w': virtual_saved_w,
            'virtual_energy_saving_percent': (
                100.0 * virtual_saved_w / virtual_baseline_w
                if virtual_baseline_w > 0.0 else 0.0
            ),
            'virtual_ue_count': ue_count,
            'virtual_throughput_mbps': throughput_mbps,
        }
        tags = ','.join([
            'baseline=fixed_100_percent',
            'controller=asgard',
            f'calibration={_tag(row["calibration_version"] or calibration.get("calibration_version", "unknown"))}',
            f'source={_tag(row["energy_reference_source"] or calibration.get("energy_reference_source", "calibrated_model"))}',
        ])
        line = _summary_line('greenran_energy_comparison', fields, row['timestamp'], tags=tags)
        if line:
            points.append(line)
    return points


def _xapp_economics_points(conn):
    """Publish non-duplicating, per-xApp attribution of each decision.

    Only Energy Saver owns a direct watt channel in the current model.  The
    other xApps publish their action/allocation evidence with zero direct W;
    this prevents summing the same global saving four times.
    """
    try:
        rows = conn.execute(
            'SELECT timestamp, power_percent, applied_power_percent, power_w, '
            'ru_count, mmwave_count FROM energy_commands '
            'WHERE timestamp IS NOT NULL ORDER BY timestamp ASC, id ASC'
        ).fetchall()
    except sqlite3.Error:
        return []

    points = []
    for index, row in enumerate(rows, start=1):
        decision = conn.execute(
            'SELECT decision, reason, confidence, tasam_energy_action, '
            'tasam_power_percent, ran_allocation, ai_allocation, '
            'ran_completion_ratio, ai_completion_ratio, armd_safety_level, '
            'baseline_p95_us, '
            'collection_event_stage_name, selected_assistant, '
            'effective_policy_source '
            'FROM decisions_history WHERE timestamp BETWEEN ? AND ? '
            'ORDER BY ABS(timestamp - ?) ASC LIMIT 1',
            (int(row['timestamp']) - 5, int(row['timestamp']) + 5, int(row['timestamp'])),
        ).fetchone()
        if decision is None:
            continue

        # Pair the control decision with the closest observed latency window.
        # The baseline comes from the decision evidence; the TA-SAM value is
        # the real p95 observed after the command. Missing evidence stays N/D
        # (fields are omitted) instead of being fabricated as zero.
        latency_row = conn.execute(
            'SELECT latency_p95_us FROM extended_metrics '
            'WHERE timestamp BETWEEN ? AND ? ORDER BY ABS(timestamp - ?) ASC LIMIT 1',
            (int(row['timestamp']) - 5, int(row['timestamp']) + 5, int(row['timestamp'])),
        ).fetchone()
        vehicle_latency_row = conn.execute(
            'SELECT max_latency_ms FROM app3_snapshots '
            'WHERE timestamp BETWEEN ? AND ? ORDER BY ABS(timestamp - ?) ASC LIMIT 1',
            (int(row['timestamp']) - 5, int(row['timestamp']) + 5, int(row['timestamp'])),
        ).fetchone()
        baseline_latency_ms = (
            float(decision['baseline_p95_us']) / 1000.0
            if decision['baseline_p95_us'] is not None else None
        )
        tasam_latency_ms = (
            float(latency_row['latency_p95_us']) / 1000.0
            if latency_row is not None and latency_row['latency_p95_us'] is not None else None
        )
        vehicle_latency_ms = (
            float(vehicle_latency_row['max_latency_ms'])
            if vehicle_latency_row is not None and vehicle_latency_row['max_latency_ms'] is not None else None
        )

        applied = row['applied_power_percent']
        applied = row['power_percent'] if applied is None else applied
        try:
            applied = max(0.0, min(100.0, float(applied)))
            radio_baseline = state_power_w(
                load_calibration(), int(row['ru_count'] or 0), int(row['mmwave_count'] or 0), 100.0
            )
            radio_applied = float(row['power_w']) if row['power_w'] is not None else state_power_w(
                load_calibration(), int(row['ru_count'] or 0), int(row['mmwave_count'] or 0), applied
            )
            direct_saved = max(0.0, radio_baseline - radio_applied)
        except (TypeError, ValueError):
            continue

        common_tags = {
            'action': decision['tasam_energy_action'] or decision['decision'] or 'UNKNOWN',
            'decision': decision['decision'] or 'UNKNOWN',
            'stage': decision['collection_event_stage_name'] or 'unknown',
            'source': decision['effective_policy_source'] or 'unknown',
        }
        ran_pct = max(0.0, min(100.0, float(decision['ran_allocation'] or 0.0) * 100.0))
        ai_pct = max(0.0, min(100.0, float(decision['ai_allocation'] or 0.0) * 100.0))
        guard_active = 1.0 if str(decision['armd_safety_level'] or '').upper() not in {'', 'CLEAR', 'ADVISORY'} else 0.0

        per_xapp = {
            'energy_saver': {
                'direct_saving_w': direct_saved,
                'direct_saving_percent': 100.0 * direct_saved / radio_baseline if radio_baseline > 0 else None,
                'power_percent': applied,
                'action_power_percent': applied,
                'ran_allocation_percent': ran_pct,
                'ai_allocation_percent': ai_pct,
                'sla_guard_active': guard_active,
            },
            'slicer': {
                'direct_saving_w': 0.0,
                'direct_saving_percent': 0.0,
                'action_power_percent': applied,
                'ran_allocation_percent': ran_pct,
                'ai_allocation_percent': ai_pct,
                'sla_guard_active': guard_active,
            },
            'vehicle_control': {
                'direct_saving_w': 0.0,
                'direct_saving_percent': 0.0,
                'action_power_percent': applied,
                'ai_allocation_percent': ai_pct,
                'sla_guard_active': guard_active,
                # Vehicle Control uses the vehicle-specific App3 latency;
                # it must not inherit the global RAN latency.
                'baseline_latency_ms': None,
                'tasam_latency_ms': vehicle_latency_ms,
            },
            'tasam_actuator': {
                'direct_saving_w': 0.0,
                'direct_saving_percent': 0.0,
                'power_percent': applied,
                'action_power_percent': applied,
                'ran_allocation_percent': ran_pct,
                'ai_allocation_percent': ai_pct,
                'sla_guard_active': guard_active,
                # There is no independent actuator processing-latency sensor
                # in this run; keep the latency series absent (N/D).
                'baseline_latency_ms': None,
                'tasam_latency_ms': None,
            },
        }
        for xapp, values in per_xapp.items():
            fields = {
                **values,
                # Comparison fields used by the per-xApp Grafana charts:
                # baseline is always the explicit 100% reference, while the
                # applied values come from the observed TA-SAM command.
                'baseline_power_percent': 100.0,
                'baseline_power_w': radio_baseline,
                'applied_power_w': radio_applied,
                'baseline_latency_ms': baseline_latency_ms,
                'tasam_latency_ms': tasam_latency_ms,
                'decision_count': index,
                'confidence_percent': float(decision['confidence'] or 0.0) * 100.0,
                'ran_completion_percent': float(decision['ran_completion_ratio'] or 0.0) * 100.0,
                'ai_completion_percent': float(decision['ai_completion_ratio'] or 0.0) * 100.0,
            }
            tags = ','.join([f'xapp={_tag(xapp)}'] + [f'{key}={_tag(value)}' for key, value in common_tags.items()])
            line = _summary_line('greenran_xapp_economics', fields, row['timestamp'], tags=tags)
            if line:
                points.append(line)
    return points


_SERVICE_ECONOMICS_SERVICES = ('camera', 'sensor', 'vehicle')


def _service_latency_comparison_points(conn, since_timestamp=None):
    """Latência por serviço: referência a 100% (sem ASGARD) x observado.

    Baseline e TA-SAM usam o maior p95 observado entre os UEs do serviço.
    O baseline vem do último período a 100% (sem ação do ASGARD/TA-SAM), a
    condição de controle do artigo; o TA-SAM é observado na era atual.

    O estado de potência vem de ``energy_commands`` (applied quando existe);
    a busca pela era 100% retrocede até 7 dias.  Janelas sem amostras ficam
    ausentes (N/D) em vez de serem fabricadas como zero.
    """
    try:
        now_ts = int(time.time())
        week_ago = now_ts - 7 * 24 * 3600

        # 1. Linha do tempo de potência (7 dias) — (ts, potencia aplicada)
        power_timeline = [
            (int(row['timestamp']), float(row['p']))
            for row in conn.execute(
                'SELECT timestamp, COALESCE(NULLIF(applied_power_percent, 0), '
                'power_percent) AS p FROM energy_commands '
                'WHERE timestamp IS NOT NULL AND timestamp >= ? '
                'ORDER BY timestamp ASC',
                (week_ago,),
            ).fetchall()
        ]

        # 2. Último período contíguo a 100% (potencia >= 99.5)
        ref_start = ref_end = None
        last_100_idx = None
        for idx, (ts, p) in enumerate(power_timeline):
            if p >= 99.5:
                last_100_idx = idx
        if last_100_idx is not None:
            start_idx = last_100_idx
            while start_idx > 0 and power_timeline[start_idx - 1][1] >= 99.5:
                start_idx -= 1
            ref_start = power_timeline[start_idx][0]
            if last_100_idx + 1 < len(power_timeline):
                ref_end = power_timeline[last_100_idx + 1][0]
            else:
                ref_end = now_ts  # ainda estamos a 100%

        # 3. Referência por serviço: maior p95 entre os UEs no período a 100%
        reference_ms = {}
        if ref_start is not None and ref_end is not None and ref_end > ref_start:
            for row in conn.execute(
                'SELECT device_type, MAX(latency_p95_us) AS max_p95 '
                'FROM ue_metrics '
                'WHERE device_type IN (?, ?, ?) AND latency_p95_us IS NOT NULL '
                "AND COALESCE(pdcp_provenance, '') NOT IN ('', 'unavailable') "
                'AND NOT (COALESCE(tx_pdus, 0) = 0 AND COALESCE(rx_pdus, 0) = 0) '
                'AND timestamp BETWEEN ? AND ? '
                'GROUP BY device_type',
                (*_SERVICE_ECONOMICS_SERVICES, ref_start, ref_end),
            ).fetchall():
                service = str(row['device_type'] or '')
                if service in reference_ms or row['max_p95']:
                    reference_ms[service] = float(row['max_p95']) / 1000.0

        # 4. Média MÓVEL da era atual (janela de 30 min, pulando os primeiros
        # 120s pós-transição — artefatos de attach/restart): estável por
        # construção — não reinicia a cada restart nem carrega viés inicial.
        current_era_start = None
        if power_timeline:
            last_p = power_timeline[-1][1]
            i = len(power_timeline) - 1
            while i > 0 and (power_timeline[i - 1][1] >= 99.5) == (last_p >= 99.5):
                i -= 1
            current_era_start = power_timeline[i][0]
        asgard_mean_ms = {}
        if current_era_start is not None:
            window_start = max(current_era_start + 120, now_ts - 1800)
            for row in conn.execute(
                'SELECT device_type, AVG(latency_p95_us) AS avg_p95 '
                'FROM ue_metrics '
                'WHERE device_type IN (?, ?, ?) AND latency_p95_us IS NOT NULL '
                "AND COALESCE(pdcp_provenance, '') NOT IN ('', 'unavailable') "
                'AND NOT (COALESCE(tx_pdus, 0) = 0 AND COALESCE(rx_pdus, 0) = 0) '
                'AND timestamp BETWEEN ? AND ? '
                'GROUP BY device_type',
                (*_SERVICE_ECONOMICS_SERVICES, window_start, now_ts),
            ).fetchall():
                service = str(row['device_type'] or '')
                if service in _SERVICE_ECONOMICS_SERVICES and row['avg_p95']:
                    asgard_mean_ms[service] = float(row['avg_p95']) / 1000.0

        # Amostras do App3 (métrica própria do app veicular) para a janela.
        app3_samples = ([], [])
        hour_ago = now_ts - 3600
        for row in conn.execute(
            'SELECT timestamp, max_latency_ms FROM app3_snapshots '
            'WHERE max_latency_ms IS NOT NULL AND timestamp IS NOT NULL '
            'AND timestamp >= ? ORDER BY timestamp ASC',
            (hour_ago,),
        ):
            app3_samples[0].append(int(row['timestamp']))
            app3_samples[1].append(float(row['max_latency_ms']))
    except sqlite3.Error:
        return []

    # Comandos a publicar: somente os posteriores ao checkpoint.
    try:
        command_sql = (
            'SELECT timestamp FROM energy_commands '
            'WHERE timestamp IS NOT NULL'
        )
        if since_timestamp is not None:
            command_sql += f' AND timestamp > {int(since_timestamp) - 60}'
        command_sql += ' ORDER BY timestamp ASC'
        commands = [
            int(row['timestamp'])
            for row in conn.execute(command_sql).fetchall()
        ]
    except sqlite3.Error:
        return []

    def _window_max_ms(samples, start_ts, end_ts):
        """Pior p95 da janela — mesma semântica do painel comparativo
        'Latência P95 máxima por serviço' (consistência entre painéis)."""
        timestamps, values = samples
        if not timestamps:
            return None
        low = bisect.bisect_left(timestamps, start_ts)
        high = bisect.bisect_right(timestamps, end_ts)
        window = values[low:high]
        return max(window) if window else None

    points = []
    for ts in commands:
        for service in _SERVICE_ECONOMICS_SERVICES:
            fields = {}
            reference = reference_ms.get(service)
            observed = asgard_mean_ms.get(service)
            if reference is not None:
                fields['baseline_latency_ms'] = reference
            if observed is not None:
                fields['tasam_latency_ms'] = observed
            if service == 'vehicle':
                app3 = _window_max_ms(app3_samples, ts - 5, ts + 5)
                if app3 is not None:
                    fields['app3_max_latency_ms'] = app3
            if not fields:
                continue
            line = _summary_line(
                'greenran_service_economics',
                fields,
                ts,
                tags=f'service={_tag(service)}',
            )
            if line:
                points.append(line)
    return points


# Campos por célula derivados dos arquivos de evidência nativa do ns-3
# (du-cell-N.txt / cu-up-cell-N.txt).  Soma em contadores/volumes; média em
# usages/latência.  Janelas sem valor ficam ausentes (nada fabricado).
_CELL_DU_FIELDS = {
    'dl_prb_usage_pct': ('dlPrbUsage', 'mean'),
    'ul_prb_usage_pct': ('ulPrbUsage', 'mean'),
    'rru_prb_used_dl': ('RRU.PrbUsedDl.UEID', 'sum'),
    'tb_tot_nbr_dl': ('TB.TotNbrDl.1.UEID', 'sum'),
    'tb_err_total_nbr_dl': ('TB.ErrTotalNbrDl.1.UEID', 'sum'),
    'tb_initial_qpsk': ('TB.TotNbrDlInitial.Qpsk.UEID', 'sum'),
    'tb_initial_16qam': ('TB.TotNbrDlInitial.16Qam.UEID', 'sum'),
    'tb_initial_64qam': ('TB.TotNbrDlInitial.64Qam.UEID', 'sum'),
    'buffer_size': ('DRB.BufferSize.Qos.UEID', 'sum'),
    'mean_active_ue_dl': ('DRB.MeanActiveUeDl', 'max'),
    'pdcp_volume_dl': ('QosFlow.PdcpPduVolumeDL_Filter.UEID', 'sum'),
}
_CELL_CUUP_FIELDS = {
    'pdcp_sdu_delay_dl_ms': ('DRB.PdcpSduDelayDl (cellAverageLatency)', 'mean'),
    'pdcp_bytes_dl': ('m_pDCPBytesDL (cellDlTxVolume)', 'sum'),
    'pdcp_bytes_ul': ('m_pDCPBytesUL (0)', 'sum'),
    'pdcp_volume_dl_bytes': ('QosFlow.PdcpPduVolumeDL_Filter.UEID(txPdcpPduBytesNrRlc)', 'sum'),
    'pdcp_pdu_nbr_dl': ('DRB.PdcpPduNbrDl.Qos.UEID (txPdcpPduNrRlc)', 'sum'),
    'pdcp_bitrate_dl': ('DRB.PdcpSduBitRateDl.UEID(pdcpThroughput)', 'sum'),
}


def _parse_evidence_csv(path):
    """Retorna (col_names, rows) do CSV de evidência; None se vazio/ausente."""
    try:
        if not path.exists() or path.stat().st_size == 0:
            return None
        with open(path, 'r', encoding='utf-8', errors='replace') as handle:
            header = handle.readline().strip()
            rows = [line.rstrip('\n') for line in handle if line.strip()]
    except OSError:
        return None
    if not header or not rows:
        return None
    names = [name.strip() for name in header.split(',')]
    return names, rows


def _latest_evidence_rows(rows):
    """Última janela (maior timestamp da coluna 0) do arquivo acumulado."""
    def _ts(line):
        try:
            return float(line.split(',', 1)[0])
        except (ValueError, IndexError):
            return -1.0
    latest = max(_ts(line) for line in rows)
    return [line for line in rows if _ts(line) == latest]


def _cell_metrics_points(state_dir):
    """Telemetria por célula a partir da evidência nativa (du/cu-up).

    Um ponto por célula ativa por ciclo do sync, com timestamp de relógio de
    parede (snapshot).  Células sem arquivos atualizados não geram série.
    """
    trace_dir = Path(state_dir) / 'ns3_traces'
    if not trace_dir.is_dir():
        return []
    points = []
    for du_path in sorted(trace_dir.glob('du-cell-*.txt')):
        match = re.fullmatch(r'du-cell-(\d+)\.txt', du_path.name)
        if not match:
            continue
        cell = match.group(1)
        fields = {}
        parsed = _parse_evidence_csv(du_path)
        if parsed:
            names, rows = parsed
            window = _latest_evidence_rows(rows)
            for field, (column_name, agg) in _CELL_DU_FIELDS.items():
                try:
                    index = names.index(column_name)
                except ValueError:
                    continue
                values = []
                for line in window:
                    parts = line.split(',')
                    if index >= len(parts):
                        continue
                    raw = parts[index].strip()
                    if not raw:
                        continue
                    try:
                        values.append(float(raw))
                    except ValueError:
                        continue
                if values:
                    if agg == 'sum':
                        fields[field] = sum(values)
                    elif agg == 'max':
                        fields[field] = max(values)
                    else:
                        fields[field] = sum(values) / len(values)
        cuup_path = trace_dir / f'cu-up-cell-{cell}.txt'
        parsed = _parse_evidence_csv(cuup_path)
        if parsed:
            names, rows = parsed
            window = _latest_evidence_rows(rows)
            for field, (column_name, agg) in _CELL_CUUP_FIELDS.items():
                try:
                    index = names.index(column_name)
                except ValueError:
                    continue
                values = []
                for line in window:
                    parts = line.split(',')
                    if index >= len(parts):
                        continue
                    raw = parts[index].strip()
                    if not raw:
                        continue
                    try:
                        values.append(float(raw))
                    except ValueError:
                        continue
                if values:
                    fields[field] = (
                        sum(values) if agg == 'sum' else sum(values) / len(values)
                    )
        if not fields:
            continue
        encoded = [f'{name}={float(value)}' for name, value in fields.items()]
        line = (
            f'greenran_cell_metrics,cell={_tag(cell)} '
            f'{",".join(encoded)} {int(time.time()) * 1_000_000_000}'
        )
        points.append(line)
    return points


# ---------------------------------------------------------------------------
# Traces de eventos de KPI do artigo (Adamczyk & Kliks): RLF, RRC reject
# (call blockage) e handover, escritos pelo cenário ns-3 da campanha
# (``ArticleKpiRlfTrace.csv`` / ``ArticleKpiRrcRejectTrace.csv`` /
# ``ArticleKpiHandoverTrace.csv``; schema confirmado contra os callbacks
# ``WriteArticleKpi*`` do cenário). A ingestão é idempotente: o timestamp
# de cada evento é determinístico (âncora ``started_at`` do run +
# ``TimeSeconds`` do trace), então re-execuções reescrevem o mesmo ponto
# em vez de duplicar. Somente linhas parseáveis viram pontos — ausência de
# eventos nunca é fabricada.
# ---------------------------------------------------------------------------

ARTICLE_KPI_EVENTS_MEASUREMENT = 'greenran_article_kpi_events'

ARTICLE_KPI_EVENT_FILES = {
    'rlf': ('ArticleKpiRlfTrace.csv', frozenset(
        {'TimeSeconds', 'Imsi', 'CellId', 'LastSinrValue'})),
    'rrc_reject': ('ArticleKpiRrcRejectTrace.csv', frozenset(
        {'TimeSeconds', 'Imsi', 'CellId', 'Rnti'})),
    'handover': ('ArticleKpiHandoverTrace.csv', frozenset(
        {'TimeSeconds', 'Imsi', 'SourceCellId', 'TargetCellId', 'Rnti'})),
}


def _article_kpi_trace_dir(state_dir):
    """Diretório autoritativo dos traces de evento (``ns3_traces`` primeiro)."""
    state_dir = Path(state_dir)
    for candidate in ('ns3_traces', 'ns3_energy'):
        if (state_dir / candidate).is_dir():
            return state_dir / candidate
    return None


def _parse_article_kpi_csv(path):
    """Lê um trace de evento; devolve lista de dicts com as colunas do header.

    Linhas malformadas são contadas em ``skipped`` e puladas — nenhum
    evento é inventado e nenhuma linha válida é descartada silenciosamente.
    O parser é orientado ao header: aceita colunas extras e tolera
    diferenças de caixa, mas exige as colunas do callback correspondente.
    """
    result = {'rows': [], 'skipped': 0, 'present': False}
    try:
        text = path.read_text(encoding='utf-8', errors='replace')
    except OSError:
        return result
    result['present'] = True
    header = None
    columns = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = [part.strip() for part in line.split(',')]
        if header is None:
            header = [part.lower() for part in parts]
            columns = {name: index for index, name in enumerate(header)}
            continue
        try:
            row = {
                'time_s': float(parts[columns['timeseconds']]),
                'imsi': int(parts[columns['imsi']]),
            }
            if 'cellid' in columns:
                row['cell_id'] = int(parts[columns['cellid']])
            if 'sourcecellid' in columns:
                row['source_cell_id'] = int(parts[columns['sourcecellid']])
            if 'targetcellid' in columns:
                row['target_cell_id'] = int(parts[columns['targetcellid']])
            if 'rnti' in columns:
                row['rnti'] = int(parts[columns['rnti']])
            if 'lastsinrvalue' in columns:
                row['last_sinr'] = float(parts[columns['lastsinrvalue']])
        except (IndexError, KeyError, TypeError, ValueError):
            result['skipped'] += 1
            continue
        result['rows'].append(row)
    return result


def _article_kpi_ping_pong_events(handover_rows):
    """Deriva ping-pong (sequência A→B→A do mesmo IMSI) dos handovers.

    O artigo não publica a janela de tempo do ping-pong; cada evento
    registra ``window_s`` = Δt entre os dois handovers para que o
    consumidor possa aplicar a janela que preferir. Um par só é emitido
    entre handovers **consecutivos** do mesmo IMSI.
    """
    by_imsi = {}
    for row in handover_rows:
        by_imsi.setdefault(int(row['imsi']), []).append(row)
    events = []
    for imsi in sorted(by_imsi):
        ordered = sorted(by_imsi[imsi], key=lambda row: row['time_s'])
        for previous, current in zip(ordered, ordered[1:]):
            a = previous['source_cell_id']
            b = previous['target_cell_id']
            if (
                current['source_cell_id'] == b
                and current['target_cell_id'] == a
                and a != b
            ):
                events.append({
                    'time_s': current['time_s'],
                    'imsi': imsi,
                    'cell_id': a,
                    'target_cell_id': b,
                    'window_s': current['time_s'] - previous['time_s'],
                })
    return events


def _article_kpi_anchor_epoch(state_dir):
    """Época (s) do instante inicial do run, para timestamps determinísticos.

    Fonte primária: ``wall_clock_status.json.started_at``. Fallback: mtime
    do trace de handover (estável entre re-execuções do sync no mesmo run).
    Limitação documentada: se nem ``started_at`` nem o mtime estiverem
    disponíveis, os eventos deste run não são publicados (nada é fabricado).
    """
    state_dir = Path(state_dir)
    status_path = state_dir / 'wall_clock_status.json'
    try:
        status = json.loads(status_path.read_text(encoding='utf-8'))
        started_at = str(status.get('started_at') or '')
        if started_at:
            return float(datetime.fromisoformat(started_at).timestamp())
    except (OSError, TypeError, ValueError):
        pass
    for directory in ('ns3_traces', 'ns3_energy'):
        handover_path = state_dir / directory / 'ArticleKpiHandoverTrace.csv'
        try:
            return float(handover_path.stat().st_mtime)
        except OSError:
            continue
    return None


def _article_kpi_event_points(state_dir, run_id=None):
    """Constrói os pontos de linha (line protocol) dos eventos de KPI.

    Tags: ``event`` (rlf|rrc_reject|handover|ping_pong) e ``run_id``.
    Campos: imsi/cell/target_cell/rnti/sinr/window_s conforme o tipo de
    evento (mesma medição, campos distintos — sem conflito de tipo no
    InfluxDB). O evento de ping-pong é derivado do trace de handover.
    """
    trace_dir = _article_kpi_trace_dir(state_dir)
    if trace_dir is None:
        return {'points': [], 'events': {}, 'skipped': {}, 'anchor': None,
                'trace_dir': None}
    if run_id is None:
        run_id = Path(state_dir).name
    anchor = _article_kpi_anchor_epoch(state_dir)
    parsed = {
        event: _parse_article_kpi_csv(trace_dir / filename)
        for event, (filename, _required) in ARTICLE_KPI_EVENT_FILES.items()
    }
    points = []
    counts = {}
    skipped = {}
    for event, parsed_result in parsed.items():
        rows = parsed_result['rows']
        counts[event] = len(rows)
        skipped[event] = parsed_result['skipped']
        for row in rows:
            if anchor is None:
                continue
            timestamp_ns = int(round((anchor + row['time_s']) * 1_000_000_000))
            fields = [f"imsi={int(row['imsi'])}i"]
            if 'cell_id' in row:
                fields.append(f"cell={int(row['cell_id'])}i")
            if 'source_cell_id' in row:
                fields.append(f"cell={int(row['source_cell_id'])}i")
            if 'target_cell_id' in row:
                fields.append(f"target_cell={int(row['target_cell_id'])}i")
            if 'rnti' in row:
                fields.append(f"rnti={int(row['rnti'])}i")
            if 'last_sinr' in row:
                fields.append(f"sinr={float(row['last_sinr'])}")
            points.append(
                f"{ARTICLE_KPI_EVENTS_MEASUREMENT},"
                f"event={event},run_id={_tag(run_id)} "
                f"{','.join(fields)} {timestamp_ns}"
            )
    for row in _article_kpi_ping_pong_events(parsed['handover']['rows']):
        if anchor is None:
            continue
        timestamp_ns = int(round((anchor + row['time_s']) * 1_000_000_000))
        counts['ping_pong'] = counts.get('ping_pong', 0) + 1
        points.append(
            f"{ARTICLE_KPI_EVENTS_MEASUREMENT},"
            f"event=ping_pong,run_id={_tag(run_id)} "
            f"imsi={int(row['imsi'])}i,"
            f"cell={int(row['cell_id'])}i,"
            f"target_cell={int(row['target_cell_id'])}i,"
            f"window_s={float(row['window_s'])} "
            f"{timestamp_ns}"
        )
    return {
        'points': points,
        'events': counts,
        'skipped': skipped,
        'anchor': anchor,
        'trace_dir': str(trace_dir),
    }


def publish_article_kpi_events(state_dir, influx_url, run_id=None,
                               batch_size=4000):
    """Publica os traces de evento no InfluxDB (idempotente por timestamp).

    Nunca lança exceção de parsing/ausência de arquivo; falha de rede é
    propagada para o chamador decidir (o sync contínuo tenta de novo no
    próximo ciclo).
    """
    built = _article_kpi_event_points(state_dir, run_id=run_id)
    points = built['points']
    written = 0
    if points:
        for start in range(0, len(points), batch_size):
            body = (
                '\n'.join(points[start:start + batch_size]) + '\n'
            ).encode()
            request = urllib.request.Request(
                influx_url.rstrip('/') + '/write?db=influx&precision=ns',
                data=body,
                method='POST',
                headers=_influx_write_headers(),
            )
            with urllib.request.urlopen(request, timeout=30) as response:
                if response.status not in (200, 204):
                    raise RuntimeError(f'InfluxDB respondeu HTTP {response.status}')
            written += len(body.splitlines())
    return {
        'events': built['events'],
        'skipped': built['skipped'],
        'anchor': built['anchor'],
        'trace_dir': built['trace_dir'],
        'points_published': written,
    }


def _influx_write_headers():
    """Basic-auth headers for the v1 write API (creds via env ou secrets.env)."""
    import base64
    import os

    user = os.environ.get('GREENRAN_INFLUXDB_USER', '')
    password = os.environ.get('GREENRAN_INFLUXDB_PASSWORD', '')
    if not user:
        secrets_path = Path(__file__).resolve().parents[1] / 'secrets.env'
        try:
            secret_lines = secrets_path.read_text(encoding='utf-8').splitlines()
        except OSError:
            secret_lines = []
        for line in secret_lines:
            stripped = line.strip()
            if stripped.startswith('GREENRAN_INFLUXDB_USER='):
                user = stripped.split('=', 1)[1].strip()
            elif stripped.startswith('GREENRAN_INFLUXDB_PASSWORD='):
                password = stripped.split('=', 1)[1].strip()
    headers = {'Content-Type': 'text/plain'}
    if user:
        token = base64.b64encode(f'{user}:{password}'.encode()).decode()
        headers['Authorization'] = f'Basic {token}'
    return headers


def publish(db_path, influx_url, batch_size=4000, checkpoint_path=None,
            article_kpi_run_id=None):
    """Publish the lake and advance an optional timestamp checkpoint.

    The point builders still read the lake consistently as one snapshot, but
    the checkpoint filters the line protocol before writing. This keeps the
    live loop idempotent without changing source timestamps or replaying the
    complete history on every five-second cycle.
    """
    since_timestamp = None
    if checkpoint_path:
        try:
            since_timestamp = int(Path(checkpoint_path).read_text(encoding='utf-8').strip())
        except (OSError, ValueError):
            since_timestamp = None
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    # The UE collector can publish several snapshots between two rApp
    # decisions.  A single max(timestamp) checkpoint would then advance past
    # a newer control decision that was written slightly earlier than the UE
    # snapshot.  Keep the live watermark bounded by the control stream so
    # energy/xApp economics are never skipped.
    control_latest_candidates = []
    for table in ('energy_commands', 'decisions_history'):
        try:
            value = conn.execute(f'SELECT MAX(timestamp) FROM {table}').fetchone()[0]
        except sqlite3.Error:
            value = None
        if value is not None:
            control_latest_candidates.append(int(value))
    control_latest = max(control_latest_candidates) if control_latest_candidates else None
    if since_timestamp is not None and control_latest is not None and since_timestamp > control_latest:
        # Recover once from checkpoints produced by the old global-max logic.
        since_timestamp = max(0, control_latest - 1)
    rows = conn.execute(
        """
        SELECT timestamp, imsi, device_type, cell_id, tx_pdus, rx_pdus,
               pdcp_provenance, throughput_kbps,
               backlog_bytes, latency_p95_us, latency_us, jitter_us,
               packet_loss_percent
        FROM ue_metrics
        WHERE timestamp IS NOT NULL AND imsi IS NOT NULL
        ORDER BY timestamp ASC, imsi ASC
        """
    ).fetchall()

    # Instantes sem evidência de tráfego (sem PDCP real e sem MAC) não são
    # publicados como zeros: o Grafana mostra lacuna honesta em vez de
    # sugerir tráfego nulo entre os ciclos do simulador.
    rows = [
        row for row in rows
        if not (
            str(row['pdcp_provenance'] or '') in ('', 'unavailable')
            and int(row['tx_pdus'] or 0) == 0
            and int(row['rx_pdus'] or 0) == 0
        )
    ]

    # Campos disponíveis no Data Lake e equivalentes diretos no dashboard.
    # SINR, PRB e erros físicos não são fabricados quando não existem.
    points = []
    service_samples = {}
    for row in rows:
        ue = int(row['imsi'])
        ts = int(row['timestamp'])
        mappings = {
            f"ue_position_cell_{ue}": row['cell_id'],
            f"ue_{ue}_qosflow.pdcppduvolumedl_filter": row['tx_pdus'],
            f"ue_{ue}_tb.totnbrdl.1.ueid": row['tx_pdus'],
            f"ue_{ue}_tb.totnbrdlinitial": row['tx_pdus'],
            f"ue_{ue}_drb.buffersize.qos.ueid": row['backlog_bytes'],
            f"ue_{ue}_drb.uethpdlpdcpbased.ueid": row['throughput_kbps'],
            f"ue_{ue}_drb.uethpdl.ueid": row['throughput_kbps'],
            # Valores derivados diretamente de campos já persistidos no lake.
            # Unidades explícitas evitam que a camada de visualização infira ou
            # fabrique telemetria física ausente do run.
            f"ue_{ue}_pdcp.latency_p95_ms": (
                row['latency_p95_us'] / 1000.0
                if row['latency_p95_us'] is not None else None
            ),
            f"ue_{ue}_pdcp.latency_ms": (
                row['latency_us'] / 1000.0
                if row['latency_us'] is not None else None
            ),
            f"ue_{ue}_pdcp.jitter_ms": (
                row['jitter_us'] / 1000.0
                if row['jitter_us'] is not None else None
            ),
            f"ue_{ue}_pdcp.packet_loss_pct": row['packet_loss_percent'],
        }
        for measurement, value in mappings.items():
            if value is not None:
                points.append(_line(measurement, value, ts))
        operational_point = _operational_line(row)
        if operational_point:
            points.append(operational_point)
        service_samples.setdefault((ts, row['device_type'] or 'unknown'), []).append(row)

    for (timestamp, service), samples in service_samples.items():
        service_point = _service_line(timestamp, service, samples)
        if service_point:
            points.append(service_point)

    points.extend(_legacy_app_summary_points(conn, rows))
    points.extend(_energy_comparison_points(conn))
    points.extend(_xapp_economics_points(conn))
    points.extend(_service_latency_comparison_points(conn, since_timestamp))
    points.extend(_cell_metrics_points(db_path.parent))

    if since_timestamp is not None:
        cutoff_ns = since_timestamp * 1_000_000_000
        points = [point for point in points if int(point.rsplit(' ', 1)[-1]) > cutoff_ns]

    # Eventos de KPI do artigo não passam pelo watermark de UE: os traces
    # são idempotentes (timestamp determinístico por run), então reenviar
    # todos a cada ciclo só reescreve os mesmos pontos no InfluxDB.
    article_kpi_stats = {'points': 0, 'events': {}, 'skipped': {}}
    try:
        article_built = _article_kpi_event_points(
            db_path.parent, run_id=article_kpi_run_id
        )
        article_kpi_stats = {
            'points': len(article_built['points']),
            'events': article_built['events'],
            'skipped': article_built['skipped'],
        }
        points.extend(article_built['points'])
    except Exception as exc:  # defensivo: nunca bloquear o sync contínuo
        article_kpi_stats['error'] = f"{type(exc).__name__}: {exc}"

    written = 0
    for start in range(0, len(points), batch_size):
        body = ('\n'.join(points[start:start + batch_size]) + '\n').encode()
        request = urllib.request.Request(
            influx_url.rstrip('/') + '/write?db=influx&precision=ns',
            data=body,
            method='POST',
            headers=_influx_write_headers(),
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                if response.status not in (200, 204):
                    raise RuntimeError(f'InfluxDB respondeu HTTP {response.status}')
        except urllib.error.HTTPError as exc:
            body = exc.read().decode('utf-8', errors='replace')
            if 'partial write' in body:
                # O Influx grava os pontos válidos e descarta só os
                # conflitantes (ex.: campo int onde já existe float).  Abortar
                # here congela o checkpoint e trava o sincronizador em loop.
                print(
                    f"[SYNC] partial write aceito ({exc.code}): {body[:200]}",
                    flush=True,
                )
            else:
                raise
        written += len(body.splitlines())

    latest_ue = max((row['timestamp'] for row in rows if row['timestamp'] is not None), default=None)
    # Prefer the control watermark when available; otherwise fall back to UE
    # ingestion so a fresh collector without decisions still advances.
    latest = control_latest if control_latest is not None else latest_ue
    if checkpoint_path and latest is not None and (written or since_timestamp is None):
        checkpoint = Path(checkpoint_path)
        checkpoint.parent.mkdir(parents=True, exist_ok=True)
        temporary = checkpoint.with_suffix(checkpoint.suffix + '.tmp')
        temporary.write_text(str(int(latest)) + '\n', encoding='utf-8')
        temporary.replace(checkpoint)
    return {
        'rows': len(rows),
        'points': written,
        'latest_timestamp': latest,
        'article_kpi_events': article_kpi_stats,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--db', required=True, type=Path)
    parser.add_argument('--influx-url', default='http://127.0.0.1:8086')
    parser.add_argument('--checkpoint', type=Path)
    parser.add_argument(
        '--run-id',
        help='Valor da tag run_id dos eventos de KPI do artigo '
             '(padrão: nome do diretório do run)',
    )
    parser.add_argument(
        '--article-kpi-events-only', action='store_true',
        help='Publica somente os traces de evento de KPI do artigo, sem '
             'as métricas contínuas do lake (idempotente; útil para '
             'reprocessar um run)',
    )
    args = parser.parse_args()
    if args.article_kpi_events_only:
        result = publish_article_kpi_events(
            args.db.parent, args.influx_url, run_id=args.run_id
        )
        print(json.dumps(result, sort_keys=True))
        return
    result = publish(
        args.db,
        args.influx_url,
        checkpoint_path=args.checkpoint,
        article_kpi_run_id=args.run_id,
    )
    print(json.dumps(result, sort_keys=True))


if __name__ == '__main__':
    main()
