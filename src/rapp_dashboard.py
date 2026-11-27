#!/usr/bin/env python3
"""
GreenRAN O-RAN - rApp Dashboard (Flask)
========================================

Dashboard web para monitoramento em tempo real do rApp-ResourceOptimizer.

Rotas:
    /           - Dashboard principal
    /metrics    - Métricas em tempo real (JSON)
    /decisions  - Histórico de decisões
    /pattern    - Análise de padrões
    /xapps      - Status dos xApps
    /api/*      - API para dados

Uso:
    python3 rapp_dashboard.py [--port PORT] [--host HOST]
"""

import os
import sys
import json
import time
from pathlib import Path
from datetime import datetime
from flask import Flask, render_template, jsonify, request, redirect
from greenran_paths import (
    STATE_DIR,
    TEMPLATES_DIR,
    EXTENDED_METRICS_JSON_PATH,
    XAPP_HEALTH_PATH,
    RAPP_POLICIES_DIR,
    RAPP_LOG_PATH,
    XAPP_INTENTS_DIR,
    ARTICLE00_SCENARIO_CONTROL_PATH,
    RAPP_DB_PATH,
    as_str,
    load_fixed_scenario_config,
    get_fixed_total_ues,
    get_fixed_active_cameras,
    get_fixed_max_vehicles,
    get_fixed_vehicle_base_imsi,
)
from greenran_runtime import load_runtime_config

from rapp_data_lake import DataLake
from rapp_pattern_engine import PatternRecognition
from rapp_alerts import AlertManager
from rapp_policy_consumer import load_current_policies
from energy_calibration import load_calibration, state_power_w

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_DIR = os.path.dirname(SCRIPT_DIR)
if PROJECT_DIR not in sys.path:
    sys.path.insert(0, PROJECT_DIR)

from network_quality import evaluate_network_quality

from apps.app3_veicular.backend.services import VehicleStateStore  # noqa: E402

app = Flask(__name__, template_folder=as_str(TEMPLATES_DIR))
RUNTIME_CONFIG = load_runtime_config()


@app.after_request
def _no_cache_html(response):
    """HTML nunca fica preso no cache do browser (mudanças de layout aparecem no F5)."""
    if (response.content_type or '').startswith('text/html'):
        response.headers['Cache-Control'] = 'no-store, max-age=0'
        response.headers['Pragma'] = 'no-cache'
    return response

DATA_LAKE = DataLake()
PATTERN_ENGINE = PatternRecognition(DATA_LAKE)
ALERT_MANAGER = AlertManager()
APP3_STORE = VehicleStateStore(STATE_DIR)

METRICS_FILE = as_str(EXTENDED_METRICS_JSON_PATH)
XAPP_HEALTH_FILE = as_str(XAPP_HEALTH_PATH)
POLICY_STATUS_FILE = as_str(RAPP_POLICIES_DIR / "policy_status.json")
APP1_MONITORING_FILE = as_str(STATE_DIR / "app1_vigilancia" / "monitoring_snapshot.json")
APP2_MONITORING_FILE = as_str(STATE_DIR / "app2_monitoramento" / "monitoring_snapshot.json")
APP3_MONITORING_FILE = as_str(STATE_DIR / "app3_veicular" / "monitoring_snapshot.json")
DEVICE_ROLES_FILE = as_str(STATE_DIR / "xapp_metrics" / "device_roles.json")
CONFLICT_LEARNED_REPORT_FILE = as_str(STATE_DIR / "greenran_conflict_report.json")
CONFLICT_LEARNED_ADJ_FILE = as_str(STATE_DIR / "greenran_conflict_adjacency.json")
SCENARIO_CONTROL_FILE = as_str(ARTICLE00_SCENARIO_CONTROL_PATH)
ONLINE_STATUS_FILE = as_str(STATE_DIR / "online_status.json")
ONLINE_STATE_FILE = as_str(STATE_DIR / "online_state.json")
TRUE_ONLINE_STATUS_FILE = as_str(STATE_DIR / "tasam_true_online_real" / "true_online_status.json")
TASAM_EVAL_FILE = as_str(Path(PROJECT_DIR) / 'runs' / 'sac_bootstrap' / 'tasam_candidate_evaluation_latest.json')
MARL_CONTROL_GATE_FILE = as_str(Path(PROJECT_DIR) / 'runs' / 'sac_bootstrap' / 'marl_control_gate_latest.json')
MARL_GATE_WATCH_STATUS_FILE = as_str(Path(PROJECT_DIR) / 'runs' / 'sac_bootstrap' / 'marl_runtime_gate_watch_status.json')

APP2_CONNECTED_CRITICAL_RATIO = 0.85
APP2_CONNECTED_WARNING_RATIO = 0.90
APP2_CONNECTED_GUARD_RATIO = 0.95
APP2_PACKET_LOSS_CRITICAL_PERCENT = 10.0
APP2_PACKET_LOSS_WARNING_PERCENT = 5.0
APP2_DELIVERY_CRITICAL_PERCENT = 90.0
APP2_DELIVERY_WARNING_PERCENT = 95.0
APP2_LATENCY_CRITICAL_MS = 1000.0
APP2_LATENCY_WARNING_MS = 500.0
APP2_BATTERY_CRITICAL_PERCENT = 15.0
APP2_BATTERY_WARNING_PERCENT = 25.0
APP2_ERROR_CRITICAL_RATIO = 0.20
APP2_ERROR_WARNING_COUNT = 2
VEHICLE_LATENCY_WARNING_MS = 50.0
VEHICLE_LATENCY_CRITICAL_MS = 100.0
VEHICLE_PACKET_LOSS_WARNING_PERCENT = 2.0
VEHICLE_PACKET_LOSS_CRITICAL_PERCENT = 5.0
CAMERA_THROUGHPUT_MIN_MBPS = float(RUNTIME_CONFIG.get("shared_resources", {}).get("camera_throughput_target_mbps", 25.0) or 25.0)
CAMERA_THROUGHPUT_GUARD_MBPS = float(RUNTIME_CONFIG.get("shared_resources", {}).get("camera_throughput_guard_mbps", 30.0) or 30.0)
CAMERA_LATENCY_WARNING_MS = float(RUNTIME_CONFIG.get("shared_resources", {}).get("camera_latency_warning_ms", 80.0) or 80.0)
CAMERA_LATENCY_CRITICAL_MS = float(RUNTIME_CONFIG.get("shared_resources", {}).get("camera_latency_target_ms", 100.0) or 100.0)
P95_TARGET_MS = float(RUNTIME_CONFIG.get("shared_resources", {}).get("p95_target_ms", 80.0) or 80.0)
P95_CRITICAL_MS = float(RUNTIME_CONFIG.get("shared_resources", {}).get("resource_p95_critical_ms", 120.0) or 120.0)
CVAR_TARGET_MS = float(RUNTIME_CONFIG.get("shared_resources", {}).get("cvar_target_ms", 120.0) or 120.0)
CVAR_CRITICAL_MS = float(RUNTIME_CONFIG.get("shared_resources", {}).get("resource_cvar_critical_ms", 250.0) or 250.0)




def get_fixed_scenario_metadata():
    """Resume o baseline canonico do manifesto de cenario fixo."""
    payload = load_fixed_scenario_config()
    scenario_id = str(payload.get('scenario_id', 'unknown') or 'unknown')
    total_ues = int(get_fixed_total_ues())
    active_cameras = int(get_fixed_active_cameras())
    max_vehicles = int(get_fixed_max_vehicles())
    base_imsi = int(get_fixed_vehicle_base_imsi())
    background_ues = max(0, total_ues - active_cameras)
    return {
        'scenario_id': scenario_id,
        'total_ues': total_ues,
        'active_cameras': active_cameras,
        'background_ues': background_ues,
        'max_vehicles': max_vehicles,
        'vehicle_base_imsi': base_imsi,
        'vehicle_imsi_end': base_imsi + max(max_vehicles - 1, 0),
    }

def _latest_extended_metrics_payload():
    """Converte a última amostra do Data Lake para o formato dos cards.

    Runs concluídos normalmente não deixam ``xapp_metrics/extended_metrics.json``
    no diretório de estado.  Nesse caso, a última linha de ``extended_metrics``
    é a fonte canônica do snapshot histórico.
    """
    try:
        row = DATA_LAKE.conn.execute(
            """
            SELECT timestamp, datetime, sim_time_s, global_worst_latency_us,
                   global_avg_latency_us, global_min_latency_us, global_max_latency_us,
                   global_jitter_us, global_packet_loss_rate, total_active_ues,
                   total_active_cameras, total_critical_ues, total_tx_bytes,
                   total_rx_bytes, total_tx_pdus, total_rx_pdus, throughput_kbps,
                   energy_state, slicer_state, latency_p5_us, latency_p95_us,
                   latency_min_nonzero_us, valid_samples, latency_p95_per_ue_us,
                   variance_per_ue_us2, cvar_per_ue_us, ue_count, collector_mode,
                   throughput_source, real_latency_sample_count,
                   proxy_latency_sample_count, pdcp_stale, rlc_stale, mac_stale,
                   pdcp_trace_age_s, rlc_trace_age_s, mac_trace_age_s,
                   pdcp_latest_sim_time_s
            FROM extended_metrics
            ORDER BY timestamp DESC LIMIT 1
            """
        ).fetchone()
        if not row:
            return None

        def value(name, default=0):
            try:
                return row[name] if row[name] is not None else default
            except (IndexError, KeyError):
                return default

        payload = {
            'global_metrics': {
                'global_worst_latency_us': float(value('global_worst_latency_us')),
                'global_avg_latency_us': float(value('global_avg_latency_us')),
                'global_min_latency_us': float(value('global_min_latency_us')),
                'global_max_latency_us': float(value('global_max_latency_us')),
                'global_jitter_us': float(value('global_jitter_us')),
                'global_packet_loss_rate': float(value('global_packet_loss_rate')),
                'latency_p5_us': float(value('latency_p5_us')),
                'latency_p95_us': float(value('latency_p95_us')),
                'cvar_per_ue_us': float(value('cvar_per_ue_us')),
                'throughput_kbps': float(value('throughput_kbps')),
                'total_active_ues': int(value('total_active_ues')),
                'total_active_cameras': int(value('total_active_cameras')),
                'total_critical_ues': int(value('total_critical_ues')),
                'total_tx_bytes': int(value('total_tx_bytes')),
                'total_rx_bytes': int(value('total_rx_bytes')),
                'energy_state': value('energy_state', ''),
                'slicer_state': value('slicer_state', ''),
                'collector_mode': value('collector_mode', ''),
                'throughput_source': value('throughput_source', ''),
                'real_latency_sample_count': int(value('real_latency_sample_count')),
                'proxy_latency_sample_count': int(value('proxy_latency_sample_count')),
                'pdcp_stale': bool(value('pdcp_stale')),
                'pdcp_latest_sim_time_s': float(value('pdcp_latest_sim_time_s')),
            },
            'active_cameras': int(value('total_active_cameras')),
            'critical_cameras': int(value('total_critical_ues')),
            'timestamp': int(value('timestamp')),
            'datetime': value('datetime', ''),
            'sim_time_s': float(value('sim_time_s')),
            'data_mode': 'historical_db',
            'data_source': str(RAPP_DB_PATH),
            'snapshot_datetime': value('datetime', ''),
        }
        # These fields are consumed by the live/API normalization too.
        payload['global_metrics']['latency_p95_per_ue_us'] = float(value('latency_p95_per_ue_us'))
        payload['global_metrics']['variance_per_ue_us2'] = float(value('variance_per_ue_us2'))
        payload['global_metrics']['ue_count'] = int(value('ue_count'))
        return payload
    except Exception as exc:
        print(f"Erro ao obter último snapshot histórico: {exc}")
        return None


def get_current_metrics():
    """Obtém métricas atuais ou o último snapshot histórico do run servido."""
    if os.path.exists(METRICS_FILE):
        try:
            with open(METRICS_FILE, 'r') as f:
                payload = json.load(f)
                if isinstance(payload, dict) and payload.get('global_metrics'):
                    wall_status = _safe_read_json(Path(STATE_DIR) / 'wall_clock_status.json', {})
                    if isinstance(wall_status, dict) and wall_status.get('phase') == 'finished':
                        payload['data_mode'] = 'historical_db'
                        payload['data_source'] = str(RAPP_DB_PATH)
                    else:
                        payload.setdefault('data_mode', 'runtime')
                        payload.setdefault('data_source', METRICS_FILE)
                    return payload
        except:
            pass
    return _latest_extended_metrics_payload()


def get_xapp_status():
    """Obtém status dos xApps."""
    if os.path.exists(XAPP_HEALTH_FILE):
        try:
            with open(XAPP_HEALTH_FILE, 'r') as f:
                return json.load(f)
        except:
            pass
    return {}


def get_policy_status():
    """Obtém status das políticas."""
    status = {}
    if os.path.exists(POLICY_STATUS_FILE):
        try:
            with open(POLICY_STATUS_FILE, 'r') as f:
                status = json.load(f)
        except Exception:
            status = {}

    current = load_current_policies()
    status["current_energy_policy"] = current.get("energy_policy", {})
    status["current_slice_policy"] = current.get("slice_policy", {})
    status["armd"] = current.get("armd", {})
    return status


def _safe_read_json(path, default):
    if os.path.exists(path):
        try:
            with open(path, 'r') as f:
                return json.load(f)
        except Exception:
            pass
    return default


def get_app1_monitoring():
    """Obtém snapshot de monitoramento da App1-Vigilancia."""
    if os.path.exists(APP1_MONITORING_FILE):
        try:
            with open(APP1_MONITORING_FILE, 'r') as f:
                snapshot = json.load(f)
                if isinstance(snapshot, dict) and 'camera_sla' not in snapshot:
                    snapshot['camera_sla'] = {}
                return snapshot
        except Exception:
            pass
    return {}


def evaluate_app2_sla(snapshot):
    """Avalia a margem operacional da App2 com os mesmos limiares do rApp."""
    sensors = snapshot.get('sensors', {}) if isinstance(snapshot, dict) else {}
    readings = snapshot.get('readings', {}) if isinstance(snapshot, dict) else {}
    network = snapshot.get('network', {}) if isinstance(snapshot, dict) else {}

    total_sensors = int(sensors.get('total', 0) or 0)
    connected_sensors = int(sensors.get('connected', 0) or 0)
    error_sensors = int(sensors.get('error', 0) or 0)
    low_battery_sensors = int(sensors.get('low_battery', 0) or 0)

    connected_ratio = (connected_sensors / total_sensors) if total_sensors > 0 else 0.0
    error_ratio = (error_sensors / total_sensors) if total_sensors > 0 else 0.0
    packet_loss = float(network.get('packet_loss_percent', 0.0) or 0.0)
    delivery_success = float(network.get('delivery_success_percent', 100.0) or 0.0)
    avg_latency_ms = float(network.get('avg_latency_ms', 0.0) or 0.0)
    avg_battery_percent = float(readings.get('avg_battery_percent', 0.0) or 0.0)

    observed = {
        'total_sensors': total_sensors,
        'connected_sensors': connected_sensors,
        'connected_ratio': round(connected_ratio, 4),
        'error_sensors': error_sensors,
        'error_ratio': round(error_ratio, 4),
        'low_battery_sensors': low_battery_sensors,
        'packet_loss_percent': round(packet_loss, 2),
        'delivery_success_percent': round(delivery_success, 2),
        'avg_latency_ms': round(avg_latency_ms, 2),
        'avg_battery_percent': round(avg_battery_percent, 2),
    }

    if total_sensors <= 0:
        return {
            'status': 'INATIVA',
            'runtime_status': 'idle',
            'proposal_status': 'idle',
            'reason': 'Nenhum sensor ativo no snapshot.',
            'observed': observed,
        }

    critical_reasons = []
    warning_reasons = []

    if connected_ratio < APP2_CONNECTED_CRITICAL_RATIO:
        critical_reasons.append(f"conectividade {connected_ratio:.0%} < 85%")
    elif connected_ratio < APP2_CONNECTED_WARNING_RATIO:
        warning_reasons.append(f"conectividade {connected_ratio:.0%} < 90%")
    elif connected_ratio < APP2_CONNECTED_GUARD_RATIO:
        warning_reasons.append(f"conectividade {connected_ratio:.0%} < 95%")

    if packet_loss >= APP2_PACKET_LOSS_CRITICAL_PERCENT:
        critical_reasons.append(f"packet loss {packet_loss:.1f}% >= 10%")
    elif packet_loss >= APP2_PACKET_LOSS_WARNING_PERCENT:
        warning_reasons.append(f"packet loss {packet_loss:.1f}% >= 5%")

    if delivery_success < APP2_DELIVERY_CRITICAL_PERCENT:
        critical_reasons.append(f"entrega {delivery_success:.1f}% < 90%")
    elif delivery_success < APP2_DELIVERY_WARNING_PERCENT:
        warning_reasons.append(f"entrega {delivery_success:.1f}% < 95%")

    if avg_latency_ms >= APP2_LATENCY_CRITICAL_MS:
        critical_reasons.append(f"latência média {avg_latency_ms:.0f}ms >= 1000ms")
    elif avg_latency_ms >= APP2_LATENCY_WARNING_MS:
        warning_reasons.append(f"latência média {avg_latency_ms:.0f}ms >= 500ms")

    if avg_battery_percent < APP2_BATTERY_CRITICAL_PERCENT:
        critical_reasons.append(f"bateria média {avg_battery_percent:.1f}% < 15%")
    elif avg_battery_percent < APP2_BATTERY_WARNING_PERCENT or low_battery_sensors > 0:
        warning_reasons.append(f"bateria média {avg_battery_percent:.1f}% / baixa={low_battery_sensors}")

    if error_ratio >= APP2_ERROR_CRITICAL_RATIO:
        critical_reasons.append(f"sensores em erro {error_ratio:.0%} >= 20%")
    elif error_sensors >= APP2_ERROR_WARNING_COUNT:
        warning_reasons.append(f"sensores em erro={error_sensors}")

    if critical_reasons:
        return {
            'status': 'CRÍTICA',
            'runtime_status': 'blocked',
            'proposal_status': 'violation',
            'reason': critical_reasons[0],
            'observed': observed,
        }
    if warning_reasons:
        return {
            'status': 'GUARDA',
            'runtime_status': 'warning',
            'proposal_status': 'warning',
            'reason': warning_reasons[0],
            'observed': observed,
        }
    return {
        'status': 'PROTEGIDA',
        'runtime_status': 'ok',
        'proposal_status': 'ok',
        'reason': 'SLA mMTC atendido para conectividade, entrega, latência e bateria.',
        'observed': observed,
    }


def get_app2_monitoring():
    """Obtém snapshot da App2-Monitoramento, preferindo o Data Lake."""
    snapshot = DATA_LAKE.get_latest_app2_snapshot()
    if snapshot:
        if isinstance(snapshot, dict):
            snapshot['app2_sla'] = evaluate_app2_sla(snapshot)
        return snapshot
    if os.path.exists(APP2_MONITORING_FILE):
        try:
            with open(APP2_MONITORING_FILE, 'r') as f:
                snapshot = json.load(f)
                if isinstance(snapshot, dict):
                    snapshot['app2_sla'] = evaluate_app2_sla(snapshot)
                return snapshot
        except Exception:
            pass
    return {}


def evaluate_vehicle_sla(snapshot):
    """Avalia a margem operacional veicular com os mesmos limiares do App3/rApp."""
    summary = snapshot.get('vehicles', {}) if isinstance(snapshot, dict) else {}
    total_vehicles = int(summary.get('total_vehicles', 0) or 0)
    observed = {
        'total_vehicles': total_vehicles,
        'ego_present': bool(summary.get('ego_present', False)),
        'high_risk_vehicles': int(summary.get('high_risk_vehicles', 0) or 0),
        'medium_risk_vehicles': int(summary.get('medium_risk_vehicles', 0) or 0),
        'degraded_autonomy_vehicles': int(summary.get('degraded_autonomy_vehicles', 0) or 0),
        'max_latency_ms': round(float(summary.get('max_latency_ms', 0.0) or 0.0), 2),
        'max_packet_loss_percent': round(float(summary.get('max_packet_loss_percent', 0.0) or 0.0), 2),
        'max_speed_mps': round(float(summary.get('max_speed_mps', 0.0) or 0.0), 2),
    }

    if total_vehicles <= 0:
        return {
            'status': 'INATIVA',
            'runtime_status': 'idle',
            'proposal_status': 'idle',
            'reason': 'Nenhum veículo ativo no snapshot.',
            'observed': observed,
        }

    high_risk = observed['high_risk_vehicles']
    medium_risk = observed['medium_risk_vehicles']
    degraded = observed['degraded_autonomy_vehicles']
    max_latency = observed['max_latency_ms']
    max_packet_loss = observed['max_packet_loss_percent']

    critical_reasons = []
    warning_reasons = []

    if high_risk > 0:
        critical_reasons.append(f"veículos em risco alto={high_risk}")
    if degraded > 0:
        critical_reasons.append(f"autonomia degradada em {degraded} veículo(s)")
    if max_latency >= VEHICLE_LATENCY_CRITICAL_MS:
        critical_reasons.append(f"latência veicular {max_latency:.0f}ms >= 100ms")
    elif max_latency >= VEHICLE_LATENCY_WARNING_MS:
        warning_reasons.append(f"latência veicular {max_latency:.0f}ms >= 50ms")
    if max_packet_loss >= VEHICLE_PACKET_LOSS_CRITICAL_PERCENT:
        critical_reasons.append(f"packet loss veicular {max_packet_loss:.1f}% >= 5%")
    elif max_packet_loss >= VEHICLE_PACKET_LOSS_WARNING_PERCENT:
        warning_reasons.append(f"packet loss veicular {max_packet_loss:.1f}% >= 2%")
    if medium_risk > 0 and not critical_reasons:
        warning_reasons.append(f"veículos em risco médio={medium_risk}")

    if critical_reasons:
        return {
            'status': 'CRÍTICA',
            'runtime_status': 'blocked',
            'proposal_status': 'violation',
            'reason': critical_reasons[0],
            'observed': observed,
        }
    if warning_reasons:
        return {
            'status': 'GUARDA',
            'runtime_status': 'warning',
            'proposal_status': 'warning',
            'reason': warning_reasons[0],
            'observed': observed,
        }
    return {
        'status': 'PROTEGIDA',
        'runtime_status': 'ok',
        'proposal_status': 'ok',
        'reason': 'SLA veicular atendido para risco, autonomia e rede.',
        'observed': observed,
    }


def _get_historical_app3_monitoring():
    """Lê o último snapshot App3 do mesmo Data Lake, sem atualizar o runtime."""
    try:
        row = DATA_LAKE.conn.execute(
            """
            SELECT snapshot_json FROM app3_snapshots
            ORDER BY timestamp DESC LIMIT 1
            """
        ).fetchone()
        if row and row[0]:
            snapshot = json.loads(row[0])
            if isinstance(snapshot, dict):
                snapshot['data_mode'] = 'historical_db'
                snapshot['vehicle_sla'] = evaluate_vehicle_sla(snapshot)
                return snapshot
    except Exception as exc:
        print(f"Erro ao obter snapshot histórico da App3: {exc}")
    return {}


def get_app3_monitoring():
    """Obtém snapshot App3 sem misturar estado atual com um run histórico."""
    metrics = get_current_metrics() or {}
    if metrics.get('data_mode') == 'historical_db':
        historical = _get_historical_app3_monitoring()
        if historical:
            return historical
        # Não chame refresh_snapshot para um run concluído.  O arquivo pode
        # existir, mas deve ser tratado apenas como evidência congelada.
        snapshot = _safe_read_json(APP3_MONITORING_FILE, {})
        if isinstance(snapshot, dict) and snapshot:
            snapshot['data_mode'] = 'historical_file'
            snapshot['vehicle_sla'] = evaluate_vehicle_sla(snapshot)
            return snapshot
        return {}
    try:
        snapshot = APP3_STORE.refresh_snapshot()
        if isinstance(snapshot, dict):
            snapshot['vehicle_sla'] = evaluate_vehicle_sla(snapshot)
        return snapshot
    except Exception:
        if os.path.exists(APP3_MONITORING_FILE):
            try:
                with open(APP3_MONITORING_FILE, 'r') as f:
                    snapshot = json.load(f)
                    if isinstance(snapshot, dict):
                        snapshot['vehicle_sla'] = evaluate_vehicle_sla(snapshot)
                    return snapshot
            except Exception:
                pass
    return {}


def get_service_sla_status():
    """Consolida os SLAs de App1/câmeras, App3/veículos e App2/sensores."""
    app1_monitoring = get_app1_monitoring()
    app2_monitoring = get_app2_monitoring()
    app3_monitoring = get_app3_monitoring()
    camera_protection = get_camera_protection()
    network_quality = evaluate_network_quality(get_current_metrics() or {})

    app1_sla = (app1_monitoring.get('camera_sla', {}) if isinstance(app1_monitoring, dict) else {}) or {}
    app1_observed = app1_sla.get('observed', {}) or {}
    app1_network = (app1_monitoring.get('network', {}) if isinstance(app1_monitoring, dict) else {}) or {}
    app1_runtime_status = app1_sla.get('runtime_status', 'idle')
    if app1_runtime_status == 'blocked':
        app1_status = 'CRÍTICA'
    elif app1_runtime_status == 'warning':
        app1_status = 'GUARDA'
    elif app1_runtime_status == 'ok':
        app1_status = 'PROTEGIDA'
    else:
        app1_status = camera_protection.get('status', 'INATIVA')
    camera_service = {
        'status': app1_status,
        'reason': app1_sla.get('reason') or camera_protection.get('reason', 'Sem dados'),
        'proposal_status': app1_sla.get('proposal_status', 'idle'),
        'runtime_status': app1_runtime_status,
        'active': int(app1_network.get('active_cameras', app1_sla.get('active_cameras', camera_protection.get('active_cameras', 0))) or 0),
        'throughput_mbps': round(float(app1_observed.get('min_throughput_mbps', app1_network.get('min_camera_throughput_mbps', camera_protection.get('min_throughput_mbps', 0.0))) or 0.0), 1),
        'latency_ms': round(float(app1_observed.get('max_latency_ms', app1_network.get('max_camera_latency_ms', float(camera_protection.get('max_latency', 0.0) or 0.0) / 1000.0)) or 0.0), 1),
    }

    app2_sla = (app2_monitoring.get('app2_sla', {}) if isinstance(app2_monitoring, dict) else {}) or {}
    app2_observed = app2_sla.get('observed', {}) or {}
    app2_service = {
        'status': app2_sla.get('status', 'INATIVA'),
        'reason': app2_sla.get('reason', 'Sem dados'),
        'proposal_status': app2_sla.get('proposal_status', 'idle'),
        'runtime_status': app2_sla.get('runtime_status', 'idle'),
        'active': app2_observed.get('total_sensors', 0),
        'connected': app2_observed.get('connected_sensors', 0),
        'latency_ms': round(float(app2_observed.get('avg_latency_ms', 0.0) or 0.0), 1),
        'packet_loss_percent': round(float(app2_observed.get('packet_loss_percent', 0.0) or 0.0), 1),
    }

    app3_sla = (app3_monitoring.get('vehicle_sla', {}) if isinstance(app3_monitoring, dict) else {}) or {}
    app3_observed = app3_sla.get('observed', {}) or {}
    app3_service = {
        'status': app3_sla.get('status', 'INATIVA'),
        'reason': app3_sla.get('reason', 'Sem dados'),
        'proposal_status': app3_sla.get('proposal_status', 'idle'),
        'runtime_status': app3_sla.get('runtime_status', 'idle'),
        'active': app3_observed.get('total_vehicles', 0),
        'high_risk': app3_observed.get('high_risk_vehicles', 0),
        'degraded': app3_observed.get('degraded_autonomy_vehicles', 0),
        'latency_ms': round(float(app3_observed.get('max_latency_ms', 0.0) or 0.0), 1),
        'packet_loss_percent': round(float(app3_observed.get('max_packet_loss_percent', 0.0) or 0.0), 1),
    }

    # O agregado histórico não traz uma linha UE por serviço.  Os snapshots
    # App2/App3 e o resumo de câmeras são a fonte correta para preencher a
    # saúde operacional sem deixar sensores/veículos como "inativos".
    if (get_current_metrics() or {}).get('data_mode') == 'historical_db':
        network_quality = dict(network_quality or {})
        network_quality.update({
            'active_cameras': camera_service['active'],
            'active_sensors': app2_service['active'],
            'active_vehicles': app3_service['active'],
            'camera_min_throughput_mbps': camera_service['throughput_mbps'],
            'camera_max_latency_ms': camera_service['latency_ms'],
            'vehicle_max_latency_ms': app3_service['latency_ms'],
            'vehicle_max_packet_loss_percent': app3_service['packet_loss_percent'],
            'camera_status': 'HISTORICO',
            'sensor_status': 'OK' if app2_service['status'] == 'PROTEGIDA' else app2_service['status'],
            'vehicle_status': 'OK' if app3_service['status'] == 'PROTEGIDA' else app3_service['status'],
            'camera_score': 100.0 if camera_service['throughput_mbps'] >= 30.0 and camera_service['latency_ms'] < 80.0 else 60.0,
            'sensor_score': 100.0 if app2_service['status'] == 'PROTEGIDA' else 60.0,
            'vehicle_score': 100.0 if app3_service['status'] == 'PROTEGIDA' else 60.0,
        })

    return {
        'camera': camera_service,
        'app3': app3_service,
        'app2': app2_service,
        'network_quality': network_quality,
    }


def get_scenario_actor_counts():
    """Obtém contagens lógicas do cenário atual a partir do metadata de papéis."""
    counts = {
        'cameras': 0,
        'pedestrians': 0,
        'vehicles': 0,
        'stationary_sensors': 0,
        'total_roles': 0,
    }
    payload = _safe_read_json(DEVICE_ROLES_FILE, {})
    roles = payload.get('roles', {}) if isinstance(payload, dict) else {}
    if not isinstance(roles, dict):
        return counts

    for role in roles.values():
        if not isinstance(role, dict):
            continue
        counts['total_roles'] += 1
        device_type = str(role.get('device_type', '') or '').lower()
        mobility = str(role.get('mobility_profile', '') or '').lower()
        if device_type == 'camera':
            counts['cameras'] += 1
        elif mobility == 'pedestrian':
            counts['pedestrians'] += 1
        elif mobility == 'vehicle':
            counts['vehicles'] += 1
        elif mobility == 'stationary':
            counts['stationary_sensors'] += 1
    return counts


def get_learned_conflict_assets():
    """Obtém o relatório e a adjacência aprendida do pipeline de conflitos."""
    report = _safe_read_json(CONFLICT_LEARNED_REPORT_FILE, {})
    adjacency = _safe_read_json(CONFLICT_LEARNED_ADJ_FILE, {})

    # Alguns runs de coleta registram os caminhos de conflito no lake, mas
    # não exportam os artefatos JSON do treino.  Nesse caso, não deixamos a
    # seção vazia: montamos uma leitura observacional mínima a partir dos
    # eventos persistidos, deixando claro na interface que é evidência do run.
    if not report:
        try:
            rows = DATA_LAKE.conn.execute(
                """
                SELECT graph_path, COUNT(*) AS learned_count
                FROM conflict_events
                WHERE graph_path IS NOT NULL AND TRIM(graph_path) <> ''
                GROUP BY graph_path
                ORDER BY learned_count DESC
                """
            ).fetchall()
            confirmed = []
            for row in rows:
                nodes = [part.strip() for part in str(row['graph_path'] or '').split('->') if part.strip()]
                count = int(row['learned_count'] or 0)
                for source, target in zip(nodes, nodes[1:]):
                    confirmed.append({
                        'source': source,
                        'target': target,
                        'relation': 'observado no run',
                        'baseline_weight': 0,
                        'learned_count': count,
                        'learned_strength': 1.0,
                    })
            if confirmed:
                report = {
                    'summary': {
                        'baseline_edges': 0,
                        'learned_edges': len(confirmed),
                        'confirmed_by_data': len(confirmed),
                        'weak_or_low_support': 0,
                        'spurious_in_baseline': 0,
                        'emergent_from_data': len(confirmed),
                    },
                    'confirmed_by_data': confirmed,
                    'weak_or_low_support': [],
                    'generated_from_events': True,
                }
        except Exception as exc:
            print(f"Erro ao derivar relações observadas dos conflitos: {exc}")
    return report, adjacency


def get_decision_stats():
    """Obtém estatísticas de decisões no escopo correto do run."""
    metrics = get_current_metrics() or {}
    if metrics.get('data_mode') == 'historical_db':
        try:
            rows = DATA_LAKE.conn.execute(
                """
                SELECT decision, COUNT(*) AS count
                FROM decisions_history
                GROUP BY decision
                """
            ).fetchall()
            result = {'total': 0, 'blocked': 0, 'allowed': 0, 'conditional': 0, 'scope': 'run'}
            for row in rows:
                decision = str(row['decision'] or '').lower()
                count = int(row['count'] or 0)
                result['total'] += count
                if decision in result:
                    result[decision] += count
            return result
        except Exception as exc:
            print(f"Erro ao obter estatísticas do run histórico: {exc}")
    result = DATA_LAKE.get_decision_stats(24)
    result.setdefault('scope', '24h')
    return result


def get_drl_stats():
    """Extrai estatisticas do caminho DRL visivel no runtime."""
    import re
    from datetime import datetime
    
    drl_predictions = []
    log_path = as_str(RAPP_LOG_PATH)
    
    if os.path.exists(log_path):
        try:
            with open(log_path, 'r') as f:
                for line in f:
                    if 'rApp DRL' in line:
                        match = re.search(
                            r'\[rApp DRL\] CVaR predicted: ([\d.]+)ms, Decision: (\w+), Power: (\w+)',
                            line
                        )
                        if match:
                            # Extrair timestamp da linha
                            ts_match = re.search(r'(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})', line)
                            timestamp = ts_match.group(1) if ts_match else datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                            
                            drl_predictions.append({
                                'timestamp': timestamp,
                                'cvar': float(match.group(1)),
                                'decision': match.group(2),
                                'power': match.group(3)
                            })
        except Exception as e:
            print(f"[Dashboard] DRL parse error: {e}")
    
    # Calcular estatísticas
    total = len(drl_predictions)
    allowed = sum(1 for p in drl_predictions if p['decision'] == 'ALLOWED')
    blocked = sum(1 for p in drl_predictions if p['decision'] == 'BLOCKED')
    conditional = sum(1 for p in drl_predictions if p['decision'] == 'CONDITIONAL')
    
    #Últimas previsões
    recent = drl_predictions[-30:] if drl_predictions else []

    runtime_status = {
        'loaded': False,
        'active': bool(drl_predictions),
        'paused_by_priority': False,
        'priority_source': '',
        'reason': '',
    }

    try:
        from greenran_paths import DRL_VENV_SITE_PACKAGES
        if os.path.exists(as_str(DRL_VENV_SITE_PACKAGES)):
            runtime_status['loaded'] = True
    except Exception:
        runtime_status['loaded'] = False

    if not drl_predictions:
        service_slas = get_service_sla_status()
        camera = service_slas.get('camera', {}) or {}
        app3 = service_slas.get('app3', {}) or {}
        app2 = service_slas.get('app2', {}) or {}
        latest_reason = ''
        try:
            row = DATA_LAKE.conn.execute(
                "SELECT reason FROM decisions_history ORDER BY timestamp DESC LIMIT 1"
            ).fetchone()
            latest_reason = row[0] if row and row[0] else ''
        except Exception:
            latest_reason = ''

        if camera.get('runtime_status') in {'warning', 'blocked'}:
            runtime_status.update({
                'paused_by_priority': True,
                'priority_source': 'camera',
                'reason': latest_reason or camera.get('reason', 'Prioridade de câmera ativa'),
            })
        elif app3.get('runtime_status') in {'warning', 'blocked'}:
            runtime_status.update({
                'paused_by_priority': True,
                'priority_source': 'vehicle',
                'reason': app3.get('reason', 'Prioridade veicular ativa'),
            })
        elif app2.get('runtime_status') in {'warning', 'blocked'}:
            runtime_status.update({
                'paused_by_priority': True,
                'priority_source': 'app2',
                'reason': app2.get('reason', 'Prioridade de sensores ativa'),
            })
        elif runtime_status['loaded']:
            runtime_status['reason'] = 'DRL carregada, mas ainda sem previsões registradas no log.'
        else:
            runtime_status['reason'] = 'DRL não carregada no runtime atual.'
    
    return {
        'predictions': drl_predictions[-100:],  # últimas 100
        'recent': recent,
        'runtime_status': runtime_status,
        'stats': {
            'total': total,
            'allowed': allowed,
            'blocked': blocked,
            'conditional': conditional,
            'allowed_pct': (allowed / total * 100) if total > 0 else 0,
            'blocked_pct': (blocked / total * 100) if total > 0 else 0,
            'conditional_pct': (conditional / total * 100) if total > 0 else 0,
            'avg_cvar': sum(p['cvar'] for p in drl_predictions) / total if total > 0 else 0
        }
    }


def get_period_stats():
    """
    Obtém estatísticas por período de simulação.
    
    Período 1: 0-300s (tráfego leve)
    Período 2: 300-600s (tráfego pesado)
    
    Returns:
        Dict com current_period, period1_stats, period2_stats
    """
    try:
        conn = DATA_LAKE.conn
        cursor = conn.cursor()
        
        # Obter última métrica para determinar período atual
        cursor.execute("SELECT sim_time_s FROM extended_metrics ORDER BY timestamp DESC LIMIT 1")
        row = cursor.fetchone()
        
        if not row:
            return {
                'current_period': 1,
                'current_period_name': 'Inicializando...',
                'current_cvar': 0,
                'period1': {'allowed': 0, 'blocked': 0, 'conditional': 0},
                'period2': {'allowed': 0, 'blocked': 0, 'conditional': 0}
            }
        
        sim_time = row[0] if row[0] else 0
        
        # Determinar período atual
        if sim_time < 300:
            current_period = 1
            current_period_name = "PERÍODO 1 (0-5min) - Tráfego LEVE"
        else:
            current_period = 2
            current_period_name = "PERÍODO 2 (5-10min) - Tráfego PESADO"
        
        # Obter CVaR atual
        cursor.execute("SELECT cvar_per_ue_us FROM extended_metrics ORDER BY timestamp DESC LIMIT 1")
        row = cursor.fetchone()
        current_cvar = (row[0] / 1000) if row and row[0] else 0
        
        # Estatísticas Período 1 (0-300s)
        cursor.execute("""
            SELECT decision, COUNT(*) as cnt
            FROM decisions_history 
            WHERE timestamp IN (
                SELECT timestamp FROM extended_metrics WHERE sim_time_s <= 300
            )
            GROUP BY decision
        """)
        period1 = {'allowed': 0, 'blocked': 0, 'conditional': 0}
        for row in cursor.fetchall():
            if row[0] == 'ALLOWED':
                period1['allowed'] = row[1]
            elif row[0] == 'BLOCKED':
                period1['blocked'] = row[1]
            elif row[0] == 'CONDITIONAL':
                period1['conditional'] = row[1]
        
        # Estatísticas Período 2 (300-600s)
        cursor.execute("""
            SELECT decision, COUNT(*) as cnt
            FROM decisions_history 
            WHERE timestamp IN (
                SELECT timestamp FROM extended_metrics WHERE sim_time_s > 300 AND sim_time_s <= 600
            )
            GROUP BY decision
        """)
        period2 = {'allowed': 0, 'blocked': 0, 'conditional': 0}
        for row in cursor.fetchall():
            if row[0] == 'ALLOWED':
                period2['allowed'] = row[1]
            elif row[0] == 'BLOCKED':
                period2['blocked'] = row[1]
            elif row[0] == 'CONDITIONAL':
                period2['conditional'] = row[1]
        
        return {
            'current_period': current_period,
            'current_period_name': current_period_name,
            'current_cvar': current_cvar,
            'period1': period1,
            'period2': period2
        }
        
    except Exception as e:
        print(f"Erro ao obter estatísticas de período: {e}")
        return {
            'current_period': 1,
            'current_period_name': 'Erro',
            'current_cvar': 0,
            'period1': {'allowed': 0, 'blocked': 0, 'conditional': 0},
            'period2': {'allowed': 0, 'blocked': 0, 'conditional': 0}
        }


def get_camera_protection():
    """
    Obtém status de proteção das câmeras.
    
    As câmeras têm prioridade máxima:
    - throughput < 25Mbps: violação direta
    - throughput 25-30Mbps: faixa de guarda
    - latência >= 80ms: violação direta
    
    Returns:
        Dict com status de proteção
    """
    try:
        metrics = get_current_metrics()
        if not metrics:
            return {
                'status': 'SEM DADOS',
                'active_cameras': 0,
                'max_latency': 0,
                'min_throughput_mbps': 0,
                'sla_compliant': None,
                'guard_active': False,
                'reason': 'Sem métricas atuais'
            }

        camera_entries = [
            ue for ue in (metrics.get('ue_metrics', {}) or {}).values()
            if ue.get('device_type') == 'camera'
        ]

        # A amostra histórica agregada não contém métricas por câmera.  Não
        # invente uma violação nem classifique como "ATIVA": exponha o número
        # de câmeras do snapshot e marque a evidência como histórica.
        if not camera_entries and metrics.get('data_mode') == 'historical_db':
            global_metrics = metrics.get('global_metrics', {}) or {}
            return {
                'status': 'HISTÓRICO',
                'active_cameras': int(global_metrics.get('total_active_cameras', metrics.get('active_cameras', 0)) or 0),
                'max_latency': float(global_metrics.get('latency_p95_us', 0.0) or 0.0),
                'min_throughput_mbps': float(global_metrics.get('throughput_kbps', 0.0) or 0.0) / 1000.0,
                'sla_compliant': None,
                'guard_active': False,
                'reason': 'Snapshot histórico agregado; sem métricas individuais por câmera.'
            }

        if not camera_entries:
            return {
                'status': 'SEM DADOS',
                'active_cameras': 0,
                'max_latency': 0,
                'min_throughput_mbps': 0,
                'sla_compliant': None,
                'guard_active': False,
                'reason': 'Nenhuma câmera ativa'
            }

        max_latency = max(float(ue.get('latency_us', 0) or 0) for ue in camera_entries)
        min_throughput_kbps = min(
            float(ue.get('rx_throughput_kbps', ue.get('throughput_kbps', 0)) or 0)
            for ue in camera_entries
        )
        min_throughput_mbps = min_throughput_kbps / 1000.0

        if min_throughput_mbps < CAMERA_THROUGHPUT_MIN_MBPS:
            status = 'CRÍTICA'
            sla_compliant = False
            guard_active = False
            reason = f'Throughput {min_throughput_mbps:.1f}Mbps < {CAMERA_THROUGHPUT_MIN_MBPS:.0f}Mbps'
        elif max_latency / 1000.0 >= CAMERA_LATENCY_CRITICAL_MS:
            status = 'CRÍTICA'
            sla_compliant = False
            guard_active = False
            reason = f'Latência {max_latency / 1000.0:.1f}ms >= {CAMERA_LATENCY_CRITICAL_MS:.0f}ms'
        elif min_throughput_mbps < CAMERA_THROUGHPUT_GUARD_MBPS:
            status = 'GUARDA'
            sla_compliant = True
            guard_active = True
            reason = (
                f'Throughput {min_throughput_mbps:.1f}Mbps em '
                f'[{CAMERA_THROUGHPUT_MIN_MBPS:.0f}-{CAMERA_THROUGHPUT_GUARD_MBPS:.0f}Mbps]'
            )
        elif max_latency / 1000.0 >= CAMERA_LATENCY_WARNING_MS:
            status = 'GUARDA'
            sla_compliant = True
            guard_active = True
            reason = (
                f'Latência {max_latency / 1000.0:.1f}ms em '
                f'[{CAMERA_LATENCY_WARNING_MS:.0f}-{CAMERA_LATENCY_CRITICAL_MS:.0f}ms]'
            )
        else:
            status = 'PROTEGIDA'
            sla_compliant = True
            guard_active = False
            reason = 'SLA com margem'
        
        return {
            'status': status,
            'active_cameras': len(camera_entries),
            'max_latency': max_latency,
            'min_throughput_mbps': min_throughput_mbps,
            'sla_compliant': sla_compliant,
            'guard_active': guard_active,
            'reason': reason
        }

    except Exception as e:
        print(f"Erro ao obter proteção das câmeras: {e}")
        return {
            'status': 'SEM DADOS',
            'active_cameras': 0,
            'max_latency': 0,
            'min_throughput_mbps': 0,
            'sla_compliant': None,
            'guard_active': False,
            'reason': 'Erro ao ler métricas'
        }


def get_cvar_history(count=50):
    """
    Obtém histórico de CVaR para gráfico.
    
    Args:
        count: Número de amostras a retornar
        
    Returns:
        List de valores de CVaR em ms
    """
    try:
        cursor = DATA_LAKE.conn.cursor()
        cursor.execute("""
            SELECT cvar_per_ue_us 
            FROM extended_metrics 
            ORDER BY timestamp DESC 
            LIMIT ?
        """, (count,))
        
        cvar_values = [row[0] / 1000 for row in cursor.fetchall()]
        cvar_values.reverse()
        
        return cvar_values
        
    except Exception as e:
        print(f"Erro ao obter histórico de CVaR: {e}")
        return [0] * count


def get_recent_metrics(minutes=30):
    """Obtém métricas recentes."""
    return DATA_LAKE.get_recent_metrics(minutes)


def get_historical_metrics(limit=120):
    """Obtém a série final do run quando não há janela de relógio atual."""
    try:
        rows = DATA_LAKE.conn.execute(
            """
            SELECT timestamp, global_avg_latency_us, total_active_cameras,
                   total_critical_ues, energy_state, slicer_state
            FROM extended_metrics
            ORDER BY timestamp DESC LIMIT ?
            """,
            (int(limit),),
        ).fetchall()
        return [
            {
                'timestamp': int(row['timestamp'] or 0),
                'latency_us': float(row['global_avg_latency_us'] or 0.0),
                'cameras_active': int(row['total_active_cameras'] or 0),
                'critical_cameras': int(row['total_critical_ues'] or 0),
                'energy_state': row['energy_state'],
                'slicer_state': row['slicer_state'],
            }
            for row in reversed(rows)
        ]
    except Exception as exc:
        print(f"Erro ao obter série histórica de métricas: {exc}")
        return []


def get_recent_decisions(minutes=60, limit=60):
    """
    Obtém decisões recentes com estado.
    
    Returns:
        List de decisões com: timestamp, decision, reason, estado
    """
    try:
        cursor = DATA_LAKE.conn.cursor()
        cursor.execute('''
            SELECT timestamp, datetime, decision, reason, confidence,
                   collection_event_stage_name, collection_event_cycle,
                   collection_event_stage_index, energy_state,
                   CASE 
                       WHEN decision = 'BLOCKED' THEN 'CRITICAL'
                       WHEN decision = 'ALLOWED' THEN 'NORMAL'
                       WHEN decision = 'CONDITIONAL' THEN 'CONDITIONAL'
                       ELSE 'UNKNOWN'
                   END as estado
            FROM decisions_history
            WHERE timestamp > (SELECT MAX(timestamp) - ? * 60 FROM decisions_history)
            ORDER BY timestamp DESC
            LIMIT ?
        ''', (minutes, int(limit)))
        
        decisions = []
        for row in cursor.fetchall():
            decisions.append({
                'timestamp': row[0],
                'datetime': row[1],
                'decision': row[2],
                'reason': row[3],
                'confidence': round(float(row[4] or 0.0), 4),
                'stage': row[5] or '',
                'cycle': int(row[6] or 0),
                'stage_index': int(row[7] or 0),
                'energy_state': row[8] or '',
                'estado': row[9]
            })
        
        return decisions
    except Exception as e:
        print(f"Erro ao obter decisões: {e}")
        return []


def get_latest_resource_allocation():
    """Obtém a última alocação RAN/AI aplicada no runtime."""
    try:
        cursor = DATA_LAKE.conn.cursor()
        cursor.execute(
            """
            SELECT
                datetime,
                controller_id,
                target_policy_id,
                resource_budget,
                usable_budget,
                d_ran,
                d_ai,
                r_ran,
                r_ai,
                ran_completion_ratio,
                ai_completion_ratio,
                utilization_ratio,
                snapshot_json
            FROM resource_allocation_history
            ORDER BY timestamp DESC
            LIMIT 1
            """
        )
        row = cursor.fetchone()
        if not row:
            return {}
        shadow = {}
        try:
            payload = json.loads(row[12] or '{}') if row[12] else {}
            shadow = (payload.get('marl_shadow') or {}) if isinstance(payload, dict) else {}
        except (TypeError, ValueError, json.JSONDecodeError):
            shadow = {}
        comparison = (shadow.get('comparison') or {}) if isinstance(shadow, dict) else {}
        payload = payload if isinstance(payload, dict) else {}
        return {
            'datetime': row[0],
            'controller_id': row[1],
            'target_policy_id': row[2],
            'resource_budget': round(float(row[3] or 0.0), 4),
            'usable_budget': round(float(row[4] or 0.0), 4),
            'd_ran': round(float(row[5] or 0.0), 4),
            'd_ai': round(float(row[6] or 0.0), 4),
            'r_ran': round(float(row[7] or 0.0), 4),
            'r_ai': round(float(row[8] or 0.0), 4),
            'ran_completion_ratio': round(float(row[9] or 0.0), 4),
            'ai_completion_ratio': round(float(row[10] or 0.0), 4),
            'utilization_ratio': round(float(row[11] or 0.0), 4),
            'allocation_state': str(payload.get('allocation_state', 'ALLOWED') or 'ALLOWED').upper(),
            'healthy_streak': int(payload.get('healthy_streak', 0) or 0),
            'floor_total_ran': round(float(payload.get('floor_total_ran', 0.0) or 0.0), 4),
            'floor_total_ai': round(float(payload.get('floor_total_ai', 0.0) or 0.0), 4),
            'reinforcement_ran': round(float(payload.get('reinforcement_ran', 0.0) or 0.0), 4),
            'reinforcement_ai': round(float(payload.get('reinforcement_ai', 0.0) or 0.0), 4),
            'floor_feasible': bool(payload.get('floor_feasible', True)),
            'floor_policy': payload.get('floor_policy', 'sla_per_ue_v1'),
            'per_ue_allocation': payload.get('per_ue_allocation', []),
            'per_ue_floor_applied': bool(payload.get('per_ue_floor_applied', False)),
            'per_ue_floor_violation_count': int(payload.get('per_ue_floor_violation_count', 0) or 0),
            'per_ue_floor_feasible': bool(payload.get('per_ue_floor_feasible', payload.get('floor_feasible', True))),
            'per_ue_application_status': payload.get('per_ue_application_status', 'not_applicable'),
            'per_ue_policy_id': payload.get('per_ue_policy_id', ''),
            'per_ue_ack_timestamp': float(payload.get('per_ue_ack_timestamp', 0.0) or 0.0),
            'per_ue_ack_reason': payload.get('per_ue_ack_reason', ''),
            'marl_shadow': {
                'policy_id': shadow.get('policy_id', ''),
                'available': bool(shadow.get('available', False)),
                'source': shadow.get('source', ''),
                'checkpoint_readiness': shadow.get('checkpoint_readiness', ''),
                'checkpoint_error': shadow.get('checkpoint_error', ''),
                'delta_r_ran_vs_live': round(float(shadow.get('delta_r_ran_vs_live', 0.0) or 0.0), 4),
                'delta_r_ai_vs_live': round(float(shadow.get('delta_r_ai_vs_live', 0.0) or 0.0), 4),
                'mean_action_vector': shadow.get('mean_action_vector', []),
                'comparison': {
                    'live_score': round(float(comparison.get('live_score', 0.0) or 0.0), 6),
                    'shadow_score': round(float(comparison.get('shadow_score', 0.0) or 0.0), 6),
                    'score_delta': round(float(comparison.get('score_delta', 0.0) or 0.0), 6),
                    'recommend_shadow': bool(comparison.get('recommend_shadow', False)),
                    'live_ran_completion_est': round(float(comparison.get('live_ran_completion_est', 0.0) or 0.0), 4),
                    'shadow_ran_completion_est': round(float(comparison.get('shadow_ran_completion_est', 0.0) or 0.0), 4),
                    'live_ai_completion_est': round(float(comparison.get('live_ai_completion_est', 0.0) or 0.0), 4),
                    'shadow_ai_completion_est': round(float(comparison.get('shadow_ai_completion_est', 0.0) or 0.0), 4),
                },
            },
        }
    except Exception as e:
        print(f"Erro ao obter alocação mais recente: {e}")
        return {}


def get_resource_summary():
    """Resumo de recursos separado do painel de energia.

    A dashboard runtime has the rApp allocation budget and delivered
    throughput.  Physical PRB/RB allocation is intentionally reported as
    unavailable unless the scheduler trace exposes it explicitly.
    """
    latest = get_latest_resource_allocation()
    metrics = get_current_metrics() or {}
    global_metrics = metrics.get('global_metrics', {}) if isinstance(metrics, dict) else {}
    historical = metrics.get('data_mode') == 'historical_db'
    try:
        latest_timestamp = int(metrics.get('timestamp', 0) or 0)
        if historical and latest_timestamp > 0:
            window_predicate = 'timestamp BETWEEN ? AND ?'
            window_args = (latest_timestamp - 3600, latest_timestamp)
        else:
            window_predicate = "timestamp >= strftime('%s', 'now') - 3600"
            window_args = ()
        row = DATA_LAKE.conn.execute(
            f"""
            SELECT COUNT(*) AS samples,
                   AVG(resource_budget) AS resource_budget,
                   AVG(usable_budget) AS usable_budget,
                   AVG(r_ran) AS r_ran,
                   AVG(r_ai) AS r_ai,
                   AVG(utilization_ratio) AS utilization_ratio,
                   AVG(ran_completion_ratio) AS ran_completion_ratio,
                   AVG(ai_completion_ratio) AS ai_completion_ratio
                   ,AVG(floor_total_ran) AS floor_total_ran
                   ,AVG(floor_total_ai) AS floor_total_ai
                   ,AVG(reinforcement_ran) AS reinforcement_ran
                   ,AVG(reinforcement_ai) AS reinforcement_ai
            FROM resource_allocation_history
            WHERE {window_predicate}
            """,
            window_args,
        ).fetchone()
        samples = int(row['samples'] or 0) if row else 0
        window = {
            'samples': samples,
            'resource_budget': round(float(row['resource_budget'] or 0.0), 4) if row else 0.0,
            'usable_budget': round(float(row['usable_budget'] or 0.0), 4) if row else 0.0,
            'r_ran': round(float(row['r_ran'] or 0.0), 4) if row else 0.0,
            'r_ai': round(float(row['r_ai'] or 0.0), 4) if row else 0.0,
            'utilization_ratio': round(float(row['utilization_ratio'] or 0.0), 4) if row else 0.0,
            'ran_completion_ratio': round(float(row['ran_completion_ratio'] or 0.0), 4) if row else 0.0,
            'ai_completion_ratio': round(float(row['ai_completion_ratio'] or 0.0), 4) if row else 0.0,
            'floor_total_ran': round(float(row['floor_total_ran'] or 0.0), 4) if row else 0.0,
            'floor_total_ai': round(float(row['floor_total_ai'] or 0.0), 4) if row else 0.0,
            'reinforcement_ran': round(float(row['reinforcement_ran'] or 0.0), 4) if row else 0.0,
            'reinforcement_ai': round(float(row['reinforcement_ai'] or 0.0), 4) if row else 0.0,
        }
    except Exception as e:
        print(f"Erro ao obter resumo de recursos: {e}")
        window = {'samples': 0}
    return {
        'latest': latest,
        'window_1h': window,
        'resource_headroom': round(max(0.0, 1.0 - float(window.get('utilization_ratio', 0.0) or 0.0)), 4),
        'delivered_bandwidth_mbps': round(float(global_metrics.get('throughput_kbps', 0.0) or 0.0) / 1000.0, 3),
        'direct_bandwidth_allocation_available': False,
        'resource_unit': 'rApp budget share',
        'window_scope': 'run' if historical else 'last_1h',
        'allocation_state': latest.get('allocation_state', 'ALLOWED') if latest else 'ALLOWED',
        'floor_feasible': latest.get('floor_feasible', True) if latest else True,
        'note': (
            'Janela relativa ao run histórico; PRB/RB físico indisponível no trace, '
            'throughput é banda entregue, não banda alocada.'
            if historical else
            'PRB/RB físico indisponível no trace atual; throughput é banda entregue, não banda alocada.'
        ),
    }


def get_marl_shadow_runtime_summary(window=200):
    """Aggregate recent live-vs-shadow proxy comparisons for ops visibility."""
    try:
        cursor = DATA_LAKE.conn.cursor()
        cursor.execute(
            """
            SELECT
                timestamp,
                datetime,
                policy_id,
                source,
                checkpoint_readiness,
                available,
                recommend_shadow,
                live_score,
                shadow_score,
                score_delta,
                live_ran_completion_est,
                shadow_ran_completion_est,
                live_ai_completion_est,
                shadow_ai_completion_est
            FROM marl_shadow_comparison_history
            ORDER BY timestamp DESC
            LIMIT ?
            """,
            (int(window),),
        )
        rows = cursor.fetchall()
        if not rows:
            return {}
        sample_count = len(rows)
        checkpoint_rows = [row for row in rows if (row[3] or '') in {'checkpoint', 'mixed'}]
        positive_rows = [row for row in rows if float(row[9] or 0.0) > 0.01]
        recommend_rows = [row for row in rows if int(row[6] or 0) == 1]
        latest = rows[0]
        avg_score_delta = sum(float(row[9] or 0.0) for row in rows) / sample_count
        avg_ran_delta = sum(float(row[11] or 0.0) - float(row[10] or 0.0) for row in rows) / sample_count
        avg_ai_delta = sum(float(row[13] or 0.0) - float(row[12] or 0.0) for row in rows) / sample_count
        return {
            'sample_count': sample_count,
            'checkpoint_coverage': round(len(checkpoint_rows) / sample_count, 4),
            'positive_score_rate': round(len(positive_rows) / sample_count, 4),
            'recommend_rate': round(len(recommend_rows) / sample_count, 4),
            'avg_score_delta': round(avg_score_delta, 6),
            'avg_ran_completion_delta': round(avg_ran_delta, 4),
            'avg_ai_completion_delta': round(avg_ai_delta, 4),
            'latest_policy_id': latest[2] or '',
            'latest_source': latest[3] or '',
            'latest_readiness': latest[4] or '',
            'latest_score_delta': round(float(latest[9] or 0.0), 6),
            'latest_recommend_shadow': bool(latest[6]),
            'latest_datetime': latest[1],
        }
    except Exception as e:
        print(f"Erro ao obter resumo MARL shadow runtime: {e}")
        return {}


def get_latest_decision_snapshot():
    """Obtém a última decisão operacional do rApp."""
    try:
        cursor = DATA_LAKE.conn.cursor()
        cursor.execute(
            """
            SELECT datetime, decision, energy_state, confidence, reason,
                   collection_event_stage_name, collection_event_cycle,
                   collection_event_stage_index,
                   network_improvement_pct, cvar_improvement_pct, p95_improvement_pct,
                   baseline_cvar_us, baseline_p95_us, improvement_source, improvement_valid
            FROM decisions_history
            ORDER BY timestamp DESC
            LIMIT 1
            """
        )
        row = cursor.fetchone()
        if not row:
            return {}
        return {
            'datetime': row[0],
            'decision': row[1],
            'energy_state': row[2],
            'confidence': round(float(row[3] or 0.0), 4),
            'reason': row[4] or '',
            'stage': row[5] or '',
            'cycle': int(row[6] or 0),
            'stage_index': int(row[7] or 0),
            'network_improvement_pct': round(float(row[8] or 0.0), 3),
            'cvar_improvement_pct': round(float(row[9] or 0.0), 3),
            'p95_improvement_pct': round(float(row[10] or 0.0), 3),
            'baseline_cvar_us': float(row[11] or 0.0),
            'baseline_p95_us': float(row[12] or 0.0),
            'improvement_source': row[13] or '',
            'improvement_valid': bool(row[14] or 0),
        }
    except Exception as e:
        print(f"Erro ao obter última decisão: {e}")
        return {}


def get_collection_health_summary():
    """Resume a saúde operacional da coleta lenta do cenário real."""
    summary = {
        'status': 'unknown',
        'label': 'Sem dados',
        'sim_time_latest': 0.0,
        'sim_time_oldest': 0.0,
        'sim_time_advance': 0.0,
        'throughput_latest_kbps': 0.0,
        'throughput_peak_kbps': 0.0,
        'throughput_floor_kbps': 0.0,
        'throughput_low_spikes': 0,
        'note': 'Ainda não há amostras suficientes.',
    }
    try:
        cursor = DATA_LAKE.conn.cursor()
        cursor.execute(
            """
            SELECT datetime, sim_time_s, throughput_kbps
            FROM extended_metrics
            ORDER BY timestamp DESC
            LIMIT 12
            """
        )
        rows = cursor.fetchall()
        if not rows:
            return summary

        sim_times = [float(row[1] or 0.0) for row in rows]
        throughputs = [float(row[2] or 0.0) for row in rows]
        latest_sim = sim_times[0]
        oldest_sim = sim_times[-1]
        sim_advance = latest_sim - oldest_sim
        peak_tp = max(throughputs) if throughputs else 0.0
        floor_tp = min(throughputs) if throughputs else 0.0
        low_spikes = sum(
            1 for value in throughputs
            if value > 0.0 and value < 5000.0
        )
        zeroish_spikes = sum(1 for value in throughputs if value <= 0.0)

        summary.update({
            'sim_time_latest': round(latest_sim, 3),
            'sim_time_oldest': round(oldest_sim, 3),
            'sim_time_advance': round(sim_advance, 3),
            'throughput_latest_kbps': round(throughputs[0], 3) if throughputs else 0.0,
            'throughput_peak_kbps': round(peak_tp, 3),
            'throughput_floor_kbps': round(floor_tp, 3),
            'throughput_low_spikes': int(low_spikes + zeroish_spikes),
        })

        if sim_advance <= 0.0:
            summary.update({
                'status': 'stalled',
                'label': 'Coleta parada',
                'note': 'O sim_time não avançou nas amostras recentes.',
            })
        elif sim_advance < 0.5:
            summary.update({
                'status': 'slow',
                'label': 'Coleta lenta',
                'note': 'O sim_time está avançando muito pouco por janela.',
            })
        else:
            summary.update({
                'status': 'collecting',
                'label': 'Coleta ativa',
                'note': 'O cenário segue coletando no regime real.',
            })

        # A janela servida pode ser o último run concluído.  Nesse caso os
        # timestamps continuam válidos como evidência, mas não representam
        # uma coleta ativa neste instante.
        current_metrics = get_current_metrics() or {}
        if current_metrics.get('data_mode') == 'historical_db':
            summary.update({
                'status': 'historical',
                'label': 'Histórico — concluído',
                'note': 'Evidência congelada do run concluído; não há coleta ativa.',
            })

        if peak_tp >= 50000.0 and (low_spikes + zeroish_spikes) > 0:
            summary['note'] += ' Há jitter de throughput no coletor, mas sem evidência de queda total do cenário.'

        return summary
    except Exception as e:
        print(f"Erro ao obter resumo da coleta: {e}")
        summary['note'] = 'Erro ao ler a saúde da coleta.'
        return summary


def _live_file_info(path):
    """Read a runtime JSON file and expose freshness without failing the panel."""
    info = {
        'path': str(path),
        'exists': False,
        'age_s': None,
        'updated_at': 0,
        'data': {},
    }
    try:
        stat = os.stat(path)
        info['exists'] = True
        info['age_s'] = round(max(0.0, time.time() - stat.st_mtime), 1)
        with open(path, 'r', encoding='utf-8') as handle:
            payload = json.load(handle)
        if isinstance(payload, dict):
            info['data'] = payload
            try:
                info['updated_at'] = int(payload.get('updated_at', 0) or payload.get('generated_at', 0) or 0)
            except (TypeError, ValueError):
                info['updated_at'] = 0
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        pass
    return info


def _live_db_snapshot():
    """Return small, read-only slices of the active data lake for live polling."""
    result = {
        'counts': {},
        'latest_metric': {},
        'latest_decision': {},
        'latest_allocation': {},
        'stage_counts': {},
        'recent_metrics': [],
        'recent_allocations': [],
        'recent_decisions': [],
        'rows_last_minute': 0,
        'decisions_last_minute': 0,
    }
    tables = (
        'extended_metrics',
        'decisions_history',
        'resource_allocation_history',
        'marl_global_state_history',
        'marl_shadow_comparison_history',
        'judge_outcome_history',
    )
    try:
        cursor = DATA_LAKE.conn.cursor()
        for table in tables:
            try:
                result['counts'][table] = int(cursor.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0] or 0)
            except Exception:
                result['counts'][table] = 0

        row = cursor.execute(
            """
            SELECT timestamp, datetime, sim_time_s, latency_p95_us, cvar_per_ue_us,
                   throughput_kbps, total_active_ues, total_active_cameras,
                   collector_mode, throughput_source, real_latency_sample_count,
                   proxy_latency_sample_count, pdcp_stale, pdcp_latest_sim_time_s
            FROM extended_metrics ORDER BY timestamp DESC LIMIT 1
            """
        ).fetchone()
        if row:
            result['latest_metric'] = {
                'timestamp': int(row[0] or 0),
                'datetime': row[1] or '',
                'sim_time_s': round(float(row[2] or 0.0), 3),
                'p95_ms': round(float(row[3] or 0.0) / 1000.0, 3),
                'cvar_ms': round(float(row[4] or 0.0) / 1000.0, 3),
                'throughput_kbps': round(float(row[5] or 0.0), 3),
                'active_ues': int(row[6] or 0),
                'active_cameras': int(row[7] or 0),
                'collector_mode': row[8] or '',
                'throughput_source': row[9] or '',
                'real_latency_sample_count': int(row[10] or 0),
                'proxy_latency_sample_count': int(row[11] or 0),
                'pdcp_stale': bool(row[12] or 0),
                'pdcp_latest_sim_time_s': round(float(row[13] or 0.0), 3),
            }

        row = cursor.execute(
            """
            SELECT timestamp, datetime, decision, reason, confidence,
                   collection_event_stage_name, allocation_state,
                   floor_total_ran, floor_total_ai, healthy_streak
            FROM decisions_history ORDER BY timestamp DESC LIMIT 1
            """
        ).fetchone()
        if row:
            result['latest_decision'] = {
                'timestamp': int(row[0] or 0),
                'datetime': row[1] or '',
                'decision': row[2] or '',
                'reason': row[3] or '',
                'confidence': round(float(row[4] or 0.0), 4),
                'stage': row[5] or '',
                'allocation_state': row[6] or '',
                'floor_total_ran': round(float(row[7] or 0.0), 4),
                'floor_total_ai': round(float(row[8] or 0.0), 4),
                'healthy_streak': int(row[9] or 0),
            }

        row = cursor.execute(
            """
            SELECT timestamp, allocation_state, r_ran, r_ai, floor_total_ran,
                   floor_total_ai, per_ue_floor_violation_count, floor_feasible,
                   per_ue_application_status
            FROM resource_allocation_history ORDER BY timestamp DESC LIMIT 1
            """
        ).fetchone()
        if row:
            result['latest_allocation'] = {
                'timestamp': int(row[0] or 0),
                'allocation_state': row[1] or '',
                'r_ran': round(float(row[2] or 0.0), 4),
                'r_ai': round(float(row[3] or 0.0), 4),
                'floor_total_ran': round(float(row[4] or 0.0), 4),
                'floor_total_ai': round(float(row[5] or 0.0), 4),
                'floor_violations': int(row[6] or 0),
                'floor_feasible': bool(row[7] if row[7] is not None else 1),
                'per_ue_application_status': row[8] or '',
            }

        try:
            stage_rows = cursor.execute(
                """
                SELECT COALESCE(collection_event_stage_name, ''), COUNT(*)
                FROM decisions_history
                GROUP BY collection_event_stage_name
                """
            ).fetchall()
            result['stage_counts'] = {str(row[0] or 'unknown'): int(row[1] or 0) for row in stage_rows}
        except Exception:
            result['stage_counts'] = {}

        now = int(time.time())
        result['rows_last_minute'] = int(cursor.execute(
            'SELECT COUNT(*) FROM extended_metrics WHERE timestamp >= ?', (now - 60,)
        ).fetchone()[0] or 0)
        result['decisions_last_minute'] = int(cursor.execute(
            'SELECT COUNT(*) FROM decisions_history WHERE timestamp >= ?', (now - 60,)
        ).fetchone()[0] or 0)

        rows = cursor.execute(
            """
            SELECT timestamp, sim_time_s, latency_p95_us, cvar_per_ue_us,
                   throughput_kbps, real_latency_sample_count,
                   proxy_latency_sample_count
            FROM extended_metrics ORDER BY timestamp DESC LIMIT 90
            """
        ).fetchall()
        result['recent_metrics'] = [
            {
                'timestamp': int(row[0] or 0),
                'sim_time_s': round(float(row[1] or 0.0), 3),
                'p95_ms': round(float(row[2] or 0.0) / 1000.0, 3),
                'cvar_ms': round(float(row[3] or 0.0) / 1000.0, 3),
                'throughput_kbps': round(float(row[4] or 0.0), 3),
                'real': int(row[5] or 0),
                'proxy': int(row[6] or 0),
            }
            for row in reversed(rows)
        ]
        rows = cursor.execute(
            """
            SELECT timestamp, r_ran, r_ai, allocation_state
            FROM resource_allocation_history ORDER BY timestamp DESC LIMIT 90
            """
        ).fetchall()
        result['recent_allocations'] = [
            {
                'timestamp': int(row[0] or 0),
                'ran': round(float(row[1] or 0.0), 4),
                'ai': round(float(row[2] or 0.0), 4),
                'state': row[3] or '',
            }
            for row in reversed(rows)
        ]
        rows = cursor.execute(
            """
            SELECT timestamp, decision, collection_event_stage_name, reason
            FROM decisions_history ORDER BY timestamp DESC LIMIT 12
            """
        ).fetchall()
        result['recent_decisions'] = [
            {
                'timestamp': int(row[0] or 0),
                'decision': row[1] or '',
                'stage': row[2] or '',
                'reason': row[3] or '',
            }
            for row in rows
        ]
    except Exception as exc:
        result['error'] = str(exc)
    return result


def _db_latest_age_s():
    """Idade (s) da amostra mais recente no DB servido; None se indisponível."""
    try:
        import sqlite3
        con = sqlite3.connect(str(RAPP_DB_PATH))
        try:
            row = con.execute(
                "SELECT MAX(ts) FROM ("
                " SELECT MAX(timestamp) AS ts FROM metrics_history"
                " UNION ALL SELECT MAX(timestamp) FROM extended_metrics"
                " UNION ALL SELECT MAX(timestamp) FROM decisions_history)"
            ).fetchone()
        finally:
            con.close()
        if row and row[0]:
            return max(0.0, time.time() - float(row[0]))
    except Exception:
        pass
    return None


def _build_operational_summary(status, latest_metric, provenance, latest_decision, guards, online):
    """Normalize the signals that determine what needs operator attention.

    This is deliberately kept server-side so the dashboard and API consumers
    use the same thresholds and do not each implement a partial risk model.
    """
    latest_metric = latest_metric or {}
    provenance = provenance or {}
    latest_decision = latest_decision or {}
    guards = guards or {}
    online = online or {}
    status = str(status or 'unknown').lower()
    p95_ms = float(latest_metric.get('p95_ms', 0.0) or 0.0)
    cvar_ms = float(latest_metric.get('cvar_ms', 0.0) or 0.0)
    throughput_mbps = float(latest_metric.get('throughput_kbps', 0.0) or 0.0) / 1000.0
    active_cameras = int(latest_metric.get('active_cameras', 0) or 0)
    has_metric = bool(latest_metric) and bool(
        latest_metric.get('timestamp')
        or latest_metric.get('datetime')
        or p95_ms > 0.0
        or cvar_ms > 0.0
        or throughput_mbps > 0.0
        or int(latest_metric.get('active_ues', 0) or 0) > 0
        or int(latest_metric.get('active_cameras', 0) or 0) > 0
        or int(latest_metric.get('real_latency_sample_count', 0) or 0) > 0
        or int(latest_metric.get('proxy_latency_sample_count', 0) or 0) > 0
    )
    items = []

    severity_rank = {'critical': 0, 'warning': 1, 'info': 2}

    def add(severity, code, title, detail, panel='live'):
        items.append({
            'severity': severity,
            'code': code,
            'title': title,
            'detail': detail,
            'panel': panel,
        })

    if not has_metric:
        add('critical', 'telemetry_missing', 'Telemetria ausente',
            'Não há uma amostra de qualidade disponível para avaliar o run.')
    elif status in ('stale', 'stopped', 'unknown'):
        add('critical', 'telemetry_unavailable', 'Telemetria sem pulso',
            f'Estado {status.upper()}; não é seguro tratar os KPIs como atuais.')
    elif status == 'historical':
        add('info', 'historical_run', 'Run histórico',
            'Os valores abaixo são evidências congeladas de um run concluído.')

    pdcp_stale = bool(latest_metric.get('pdcp_stale', False))
    real_samples = int(provenance.get('real_samples', latest_metric.get('real_latency_sample_count', 0)) or 0)
    proxy_samples = int(provenance.get('proxy_samples', latest_metric.get('proxy_latency_sample_count', 0)) or 0)
    if pdcp_stale:
        add('critical', 'pdcp_stale', 'PDCP obsoleto',
            'A amostra PDCP mais recente não acompanha o tempo do cenário.', 'quality')
    elif has_metric and real_samples <= 0 and proxy_samples > 0:
        add('warning', 'pdcp_proxy', 'Telemetria proxy',
            f'{proxy_samples} amostra(s) proxy; a qualidade não está comprovada por PDCP real.', 'quality')

    if has_metric:
        if p95_ms >= P95_CRITICAL_MS:
            add('critical', 'p95_critical', 'P95 crítico',
                f'{p95_ms:.1f} ms ≥ {P95_CRITICAL_MS:.1f} ms.', 'quality')
        elif p95_ms >= P95_TARGET_MS:
            add('warning', 'p95_guard', 'P95 acima da meta',
                f'{p95_ms:.1f} ms ≥ {P95_TARGET_MS:.1f} ms.', 'quality')

        if cvar_ms >= CVAR_CRITICAL_MS:
            add('critical', 'cvar_critical', 'CVaR crítico',
                f'{cvar_ms:.1f} ms ≥ {CVAR_CRITICAL_MS:.1f} ms.', 'quality')
        elif cvar_ms >= CVAR_TARGET_MS:
            add('warning', 'cvar_guard', 'CVaR acima da meta',
                f'{cvar_ms:.1f} ms ≥ {CVAR_TARGET_MS:.1f} ms.', 'quality')

        if active_cameras > 0 and throughput_mbps < CAMERA_THROUGHPUT_MIN_MBPS:
            add('critical', 'throughput_sla', 'Throughput abaixo do SLA',
                f'{throughput_mbps:.2f} Mbps < {CAMERA_THROUGHPUT_MIN_MBPS:.2f} Mbps.', 'sla')
        elif active_cameras > 0 and throughput_mbps < CAMERA_THROUGHPUT_GUARD_MBPS:
            add('warning', 'throughput_guard', 'Throughput na guarda',
                f'{throughput_mbps:.2f} Mbps < {CAMERA_THROUGHPUT_GUARD_MBPS:.2f} Mbps.', 'sla')

    rollback = bool(guards.get('rollback', False) or online.get('guard', {}).get('rollback', False))
    floor_violations = int(guards.get('floor_violations', 0) or 0) + int(guards.get('per_ue_floor_violations', 0) or 0)
    if rollback:
        add('critical', 'rollback', 'Rollback ativo',
            online.get('guard', {}).get('reason') or 'A proteção do modelo acionou rollback.', 'decision')
    if guards.get('floor_feasible') is False or floor_violations > 0:
        add('critical', 'floor_violation', 'Piso de recurso inviável',
            f'{floor_violations} violação(ões) registrada(s).', 'allocation')

    decision = str(latest_decision.get('decision', '') or '').upper()
    if decision == 'BLOCKED':
        add('warning', 'decision_blocked', 'Última decisão bloqueada',
            latest_decision.get('reason') or 'A decisão rApp bloqueou a ação.', 'decision')
    elif decision == 'CONDITIONAL':
        add('warning', 'decision_conditional', 'Última decisão condicional',
            latest_decision.get('reason') or 'A decisão rApp exige guarda.', 'decision')

    items.sort(key=lambda item: (severity_rank.get(item['severity'], 9), item['code']))
    critical_count = sum(item['severity'] == 'critical' for item in items)
    warning_count = sum(item['severity'] == 'warning' for item in items)
    if critical_count:
        level, label = 'critical', 'ATENÇÃO CRÍTICA'
    elif warning_count:
        level, label = 'warning', 'ATENÇÃO'
    elif status == 'historical':
        level, label = 'info', 'HISTÓRICO'
    elif has_metric:
        level, label = 'ok', 'SAUDÁVEL'
    else:
        level, label = 'critical', 'SEM DADOS'

    if not items:
        add('info', 'telemetry_healthy', 'Telemetria saudável',
            'PDCP real, guardas viáveis e nenhum limite operacional excedido.')

    return {
        'level': level,
        'label': label,
        'items': items,
        'critical_count': critical_count,
        'warning_count': warning_count,
        'limits': {
            'p95_target_ms': round(P95_TARGET_MS, 3),
            'p95_critical_ms': round(P95_CRITICAL_MS, 3),
            'cvar_target_ms': round(CVAR_TARGET_MS, 3),
            'cvar_critical_ms': round(CVAR_CRITICAL_MS, 3),
            'throughput_min_mbps': round(CAMERA_THROUGHPUT_MIN_MBPS, 3),
            'throughput_guard_mbps': round(CAMERA_THROUGHPUT_GUARD_MBPS, 3),
        },
    }


def build_live_collection_snapshot():
    """Compose the compact, polling-friendly view of the active online run."""
    status_info = _live_file_info(ONLINE_STATUS_FILE)
    state_info = _live_file_info(ONLINE_STATE_FILE)
    training_info = _live_file_info(TRUE_ONLINE_STATUS_FILE)
    control = _safe_read_json(SCENARIO_CONTROL_FILE, {})
    metrics = get_current_metrics() or {}
    global_metrics = metrics.get('global_metrics', {}) if isinstance(metrics, dict) else {}
    db = _live_db_snapshot()
    online = status_info['data'] or state_info['data'] or {}
    training = training_info['data'] or {}
    latest_metric = db.get('latest_metric') or {}
    if not latest_metric:
        latest_metric = {
            'p95_ms': round(float(global_metrics.get('latency_p95_us', 0.0) or 0.0) / 1000.0, 3),
            'cvar_ms': round(float(global_metrics.get('cvar_per_ue_us', 0.0) or 0.0) / 1000.0, 3),
            'throughput_kbps': round(float(global_metrics.get('throughput_kbps', 0.0) or 0.0), 3),
            'active_ues': int(global_metrics.get('total_active_ues', 0) or 0),
            'active_cameras': int(metrics.get('active_cameras', 0) or 0),
            'collector_mode': global_metrics.get('collector_mode', ''),
            'throughput_source': global_metrics.get('throughput_source', ''),
            'real_latency_sample_count': int(global_metrics.get('real_latency_sample_count', 0) or 0),
            'proxy_latency_sample_count': int(global_metrics.get('proxy_latency_sample_count', 0) or 0),
            'pdcp_stale': bool(global_metrics.get('pdcp_stale', False)),
        }

    target = int(
        training.get('min_trainable_transitions')
        or training.get('target_transitions')
        or online.get('min_trainable_transitions')
        or 1500
    )
    written = int(training.get('written_transitions', 0) or 0)
    if written <= 0:
        written = int(db['counts'].get('decisions_history', 0) or 0)
    progress = min(1.0, max(0.0, written / target)) if target > 0 else 0.0

    guard = online.get('guard', {}) or {}
    allocation = db.get('latest_allocation') or {}
    stage_names = [
        'allowed_bootstrap', 'allowed_stable', 'camera_conditional',
        'camera_blocked', 'vehicle_conditional', 'vehicle_blocked',
        'app2_conditional', 'app2_blocked', 'allowed_recovery',
    ]
    current_stage = (
        control.get('collection_event_stage_name')
        or control.get('scenario')
        or (db.get('latest_decision') or {}).get('stage')
        or online.get('stage')
        or 'unknown'
    )
    stages = [
        {
            'name': name,
            'count': int(db.get('stage_counts', {}).get(name, 0) or 0),
            'active': name == current_stage,
        }
        for name in stage_names
    ]
    xapps = get_xapp_status() or {}
    xapp_view = {}
    for name in ('SLICER', 'ENERGY', 'VEHICLE'):
        payload = xapps.get(name, {}) or {}
        xapp_view[name] = {
            'status': payload.get('status', 'UNKNOWN'),
            'transport_mode': payload.get('transport_mode', 'unknown'),
            'socket_required': bool(payload.get('socket_required', False)),
            'socket_status': payload.get('socket_status', payload.get('socket', '')),
            'last_cycle': payload.get('last_cycle'),
            'pid': payload.get('pid'),
        }

    ages = [info['age_s'] for info in (status_info, training_info) if info['exists'] and info['age_s'] is not None]
    freshest_age = min(ages) if ages else None
    status = str(online.get('status') or ('running' if latest_metric else 'unknown')).lower()
    if status in ('finished', 'complete', 'completed', 'done'):
        status = 'historical'
    if status == 'running' and freshest_age is not None and freshest_age > 90:
        status = 'stale'
    if status == 'running':
        # sem arquivos de pulso no STATE_DIR, decide pela idade dos dados no DB:
        # evita "RODANDO" eterno ao servir um run concluído (DB histórico)
        db_age = _db_latest_age_s()
        if db_age is not None and db_age > 90:
            status = 'historical'
    provenance = {
        'collector_mode': latest_metric.get('collector_mode') or global_metrics.get('collector_mode', ''),
        'pdcp_real': bool(global_metrics.get('pdcp_real', latest_metric.get('real_latency_sample_count', 0) > 0)),
        'pdcp_provenance': global_metrics.get('pdcp_provenance', 'pdcp_real' if latest_metric.get('real_latency_sample_count', 0) > 0 else ''),
        'scenario_override_active': bool(global_metrics.get('scenario_override_active', False)),
        'effective_source': global_metrics.get('effective_source', 'pdcp_real'),
        'real_samples': int(global_metrics.get('real_latency_sample_count', latest_metric.get('real_latency_sample_count', 0)) or 0),
        'proxy_samples': int(global_metrics.get('proxy_latency_sample_count', latest_metric.get('proxy_latency_sample_count', 0)) or 0),
    }
    guards_snapshot = {
        'floor_violations': int(guard.get('floor_violations', 0) or 0),
        'rollback': bool(guard.get('rollback', False)),
        'rollback_count': int(online.get('rollback_count', 0) or 0),
        'allocation_state': allocation.get('allocation_state', ''),
        'floor_feasible': allocation.get('floor_feasible', True),
        'per_ue_floor_violations': int(allocation.get('floor_violations', 0) or 0),
        'r_ran': allocation.get('r_ran', 0.0),
        'r_ai': allocation.get('r_ai', 0.0),
    }
    operational_summary = _build_operational_summary(
        status, latest_metric, provenance, db.get('latest_decision', {}),
        guards_snapshot, {'guard': guard, **online},
    )
    return {
        'generated_at': int(time.time()),
        'run_dir': str(RAPP_DB_PATH.parent),
        'status': status,
        'status_label': {
            'running': 'RODANDO', 'stale': 'SEM PULSO', 'stopped': 'PARADA',
            'historical': 'HISTÓRICO — CONCLUÍDO',
        }.get(status, status.upper()),
        'freshness': {
            'status_age_s': status_info.get('age_s'),
            'training_age_s': training_info.get('age_s'),
            'metrics_age_s': _live_file_info(Path(METRICS_FILE)).get('age_s'),
            'state_age_s': state_info.get('age_s'),
        },
        'online': {
            'stage': online.get('stage', ''),
            'rollout_fraction': float(online.get('rollout_fraction', 0.0) or 0.0),
            'updates_completed': int(online.get('updates_completed', 0) or 0),
            'rollback_count': int(online.get('rollback_count', 0) or 0),
            'active_checkpoint': online.get('active_checkpoint', ''),
            'guard': {
                'floor_violations': int(guard.get('floor_violations', 0) or 0),
                'critical_streak': int(guard.get('critical_streak', 0) or 0),
                'avg_score_delta': round(float(guard.get('avg_score_delta', 0.0) or 0.0), 5),
                'rollback': bool(guard.get('rollback', False)),
                'reason': guard.get('reason', ''),
            },
        },
        'training': {
            'status': training.get('status', 'unknown'),
            'reason': training.get('reason', ''),
            'written_transitions': written,
            'target_transitions': target,
            'progress': round(progress, 4),
            'updates_completed': int(training.get('updates_completed', online.get('updates_completed', 0)) or 0),
            'trace_jsonl': training.get('trace_jsonl', ''),
        },
        'collection': {
            'profile': control.get('collection_event_profile', ''),
            'cycle': int(control.get('collection_event_cycle', 0) or 0),
            'stage': current_stage,
            'stage_index': int(control.get('collection_event_stage_index', 0) or 0),
            'stage_remaining_s': round(float(control.get('stage_remaining_s', 0.0) or 0.0), 2),
            'stages': stages,
            'rows_last_minute': int(db.get('rows_last_minute', 0) or 0),
            'decisions_last_minute': int(db.get('decisions_last_minute', 0) or 0),
        },
        'telemetry': latest_metric,
        'provenance': provenance,
        'guards': guards_snapshot,
        'operational_summary': operational_summary,
        'database': {
            'path': str(Path(STATE_DIR) / 'rapp_data_lake.db'),
            'counts': db.get('counts', {}),
        },
        'latest_decision': db.get('latest_decision', {}),
        'xapps': xapp_view,
        'recent_metrics': db.get('recent_metrics', []),
        'recent_allocations': db.get('recent_allocations', []),
        'recent_decisions': db.get('recent_decisions', []),
    }




def get_marl_gate_watch_status():
    """Return status for the periodic MARL runtime gate watcher."""
    try:
        payload = _safe_read_json(MARL_GATE_WATCH_STATUS_FILE, {})
        return {
            'updated_at': int((payload or {}).get('updated_at', 0) or 0),
            'db': (payload or {}).get('db', ''),
            'runtime_readiness': (payload or {}).get('runtime_readiness', 'unknown'),
            'gate_status': (payload or {}).get('gate_status', 'unknown'),
            'allow_control_trial': bool((payload or {}).get('allow_control_trial', False)),
            'sample_count': int((payload or {}).get('sample_count', 0) or 0),
            'latest_policy_id': (payload or {}).get('latest_policy_id', ''),
        }
    except Exception as e:
        print(f"Erro ao obter status do watcher MARL: {e}")
        return {}


def get_latest_marl_control_gate():
    """Return consolidated MARL control-gate manifest."""
    try:
        payload = _safe_read_json(MARL_CONTROL_GATE_FILE, {})
        gate = (payload or {}).get('gate') or {}
        return {
            'status': gate.get('status', 'unknown'),
            'allow_shadow': bool(gate.get('allow_shadow', False)),
            'allow_control_trial': bool(gate.get('allow_control_trial', False)),
            'manual_approval_required': bool(gate.get('manual_approval_required', True)),
            'manual_approval_valid': bool(gate.get('manual_approval_valid', False)),
            'training_readiness': gate.get('training_readiness', 'unknown'),
            'runtime_readiness': gate.get('runtime_readiness', 'unknown'),
            'policy_id': gate.get('policy_id', ''),
            'run_dir': gate.get('run_dir', ''),
            'reasons': gate.get('reasons', []),
        }
    except Exception as e:
        print(f"Erro ao obter gate MARL: {e}")
        return {}


def get_latest_tasam_evaluation():
    """Return latest TA-SAM checkpoint evaluation manifest."""
    try:
        payload = _safe_read_json(TASAM_EVAL_FILE, {})
        best = (payload or {}).get('best_run') or {}
        return {
            'readiness': best.get('readiness', 'unknown'),
            'promote_shadow': bool(best.get('promote_shadow', False)),
            'promote_control_candidate': bool(best.get('promote_control_candidate', False)),
            'run_dir': best.get('run_dir', ''),
            'critic_loss': round(float(((best.get('final_metrics') or {}).get('critic_loss', 0.0) or 0.0)), 6),
            'selected_fraction': round(float(((best.get('final_metrics') or {}).get('selected_fraction', 0.0) or 0.0)), 4),
            'reasons': best.get('reasons', []),
        }
    except Exception as e:
        print(f"Erro ao obter avaliação TA-SAM: {e}")
        return {}


def build_mobile_ops_snapshot():
    """Monta um resumo curto para operação móvel do cenário."""
    metrics = get_current_metrics() or {}
    global_metrics = metrics.get('global_metrics', {}) if isinstance(metrics, dict) else {}
    scenario_control = _safe_read_json(SCENARIO_CONTROL_FILE, {})
    service_slas = get_service_sla_status()
    latest_decision = get_latest_decision_snapshot()
    latest_alloc = get_latest_resource_allocation()
    resource_summary = get_resource_summary()
    collection = get_collection_health_summary()
    xapp_status = get_xapp_status()
    fixed_scenario = get_fixed_scenario_metadata()
    tasam_eval = get_latest_tasam_evaluation()
    marl_shadow_runtime = get_marl_shadow_runtime_summary()
    marl_control_gate = get_latest_marl_control_gate()
    marl_gate_watch = get_marl_gate_watch_status()

    historical = metrics.get('data_mode') == 'historical_db'
    camera_sla = (service_slas.get('camera') or {}) if isinstance(service_slas, dict) else {}
    app2_sla = (service_slas.get('app2') or {}) if isinstance(service_slas, dict) else {}
    app3_sla = (service_slas.get('app3') or {}) if isinstance(service_slas, dict) else {}

    return {
        'generated_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'sim_time_range': metrics.get('sim_time_range', {}),
        'global_metrics': {
            'throughput_kbps': round(float(global_metrics.get('throughput_kbps', 0.0) or 0.0), 3),
            'throughput_source': global_metrics.get('throughput_source', 'unknown'),
            'cvar_ms': round(float(global_metrics.get('cvar_per_ue_us', 0.0) or 0.0) / 1000.0, 3),
            'p95_ms': round(float(global_metrics.get('latency_p95_us', 0.0) or 0.0) / 1000.0, 3),
            'active_ues': int(global_metrics.get('total_active_ues', 0) or 0),
            'active_cameras': int(global_metrics.get('total_active_cameras', 0) or camera_sla.get('active', 0) or 0),
            'active_sensors': int(global_metrics.get('total_active_sensors', 0) or app2_sla.get('active', 0) or 0),
            'active_vehicles': int(global_metrics.get('total_active_vehicles', 0) or app3_sla.get('active', 0) or 0),
        },
        'scenario': {
            'profile': scenario_control.get('collection_event_profile', ''),
            'cycle': int(scenario_control.get('collection_event_cycle', 0) or 0),
            'stage': scenario_control.get('collection_event_stage_name', 'unknown'),
            'generated_at_iso': scenario_control.get('generated_at_iso', ''),
            'fixed_scenario': fixed_scenario,
        },
        'service_slas': service_slas,
        'latest_decision': latest_decision,
        'latest_allocation': latest_alloc,
        'resource_summary': resource_summary,
        'tasam_evaluation': tasam_eval,
        'marl_shadow_runtime': marl_shadow_runtime,
        'marl_control_gate': marl_control_gate,
        'marl_gate_watch': marl_gate_watch,
        'collection': collection,
        'xapps': {
            name: {
                'status': payload.get('status', 'UNKNOWN'),
                'pid': payload.get('pid'),
                'last_cycle': payload.get('last_cycle'),
            }
            for name, payload in (xapp_status or {}).items()
            if name in {'SLICER', 'ENERGY', 'VEHICLE'}
        },
    }


def _historical_conflict_end_timestamp():
    """Return the last conflict timestamp when the selected run is historical."""
    if (get_current_metrics() or {}).get('data_mode') != 'historical_db':
        return None
    try:
        row = DATA_LAKE.conn.execute("SELECT MAX(timestamp) FROM conflict_events").fetchone()
        return int(row[0]) if row and row[0] else None
    except Exception:
        return None


def get_recent_conflicts(minutes=60):
    """Obtém conflitos O-RAN recentes relativos ao run servido."""
    try:
        return DATA_LAKE.get_recent_conflicts(
            minutes=minutes, limit=50,
            end_timestamp=_historical_conflict_end_timestamp(),
        )
    except Exception as e:
        print(f"Erro ao obter conflitos: {e}")
        return []


def get_vehicle_history(minutes=60, limit=60):
    """Obtém histórico agregado dos veículos.

    Prioriza `ue_metrics` quando o ns-3 exporta UEs `vehicle`. Se o runtime
    estiver no caminho CARLA/mock, faz fallback para `app3_snapshots`, que é
    onde o App3 já persiste o estado veicular consolidado.
    """
    historical = (get_current_metrics() or {}).get('data_mode') == 'historical_db'
    cutoff = 0 if historical else int(time.time()) - (minutes * 60)
    history = []
    try:
        cursor = DATA_LAKE.conn.execute(
            """
            SELECT
                timestamp,
                MAX(COALESCE(latency_avg_us, latency_us, 0)) / 1000.0 AS max_latency_ms,
                AVG(COALESCE(throughput_kbps, 0)) / 1000.0 AS avg_throughput_mbps,
                COUNT(*) AS active_vehicles
            FROM ue_metrics
            WHERE device_type = 'vehicle' AND timestamp >= ?
            GROUP BY timestamp
            ORDER BY timestamp ASC
            LIMIT ?
            """,
            (cutoff, limit),
        )
        for row in cursor.fetchall():
            history.append(
                {
                    'timestamp': int(row['timestamp'] or 0),
                    'label': datetime.fromtimestamp(int(row['timestamp'] or 0)).strftime('%H:%M:%S'),
                    'max_latency_ms': round(float(row['max_latency_ms'] or 0.0), 3),
                    'avg_throughput_mbps': round(float(row['avg_throughput_mbps'] or 0.0), 3),
                    'active_vehicles': int(row['active_vehicles'] or 0),
                }
            )
        if history:
            return history

        cursor = DATA_LAKE.conn.execute(
            """
            SELECT
                timestamp,
                total_vehicles,
                max_latency_ms,
                max_packet_loss_percent,
                high_risk_vehicles,
                degraded_autonomy_vehicles
            FROM app3_snapshots
            WHERE timestamp >= ?
            ORDER BY timestamp ASC
            LIMIT ?
            """,
            (cutoff, limit),
        )
        for row in cursor.fetchall():
            history.append(
                {
                    'timestamp': int(row['timestamp'] or 0),
                    'label': datetime.fromtimestamp(int(row['timestamp'] or 0)).strftime('%H:%M:%S'),
                    'max_latency_ms': round(float(row['max_latency_ms'] or 0.0), 3),
                    'avg_throughput_mbps': 0.0,
                    'active_vehicles': int(row['total_vehicles'] or 0),
                    'high_risk_vehicles': int(row['high_risk_vehicles'] or 0),
                    'degraded_autonomy_vehicles': int(row['degraded_autonomy_vehicles'] or 0),
                    'max_packet_loss_percent': round(float(row['max_packet_loss_percent'] or 0.0), 3),
                }
            )
    except Exception as e:
        print(f"Erro ao obter histórico veicular: {e}")
    return history


@app.route('/')
def index():
    """Dashboard principal."""
    metrics = get_current_metrics()
    xapp_status = get_xapp_status()
    policy_status = get_policy_status()
    app1_monitoring = get_app1_monitoring()
    app2_monitoring = get_app2_monitoring()
    app3_monitoring = get_app3_monitoring()
    decision_stats = get_decision_stats()
    pattern_summary = PATTERN_ENGINE.get_summary()
    recent_alerts = ALERT_MANAGER.get_recent_alerts(5)
    vehicle_history = get_vehicle_history(60, limit=50)
    scenario_counts = get_scenario_actor_counts()
    fixed_scenario = get_fixed_scenario_metadata()
    
    # Métricas para gráficos
    recent = get_recent_metrics(120)  # 2 horas para incluir dados antigos
    if not recent and isinstance(metrics, dict) and metrics.get('data_mode') == 'historical_db':
        recent = get_historical_metrics(120)
    latency_history = [m['latency_us'] / 1000 for m in recent]  # ms
    cameras_history = [m['cameras_active'] for m in recent]
    
    # Obter métricas de coordenação rApp-xApps
    network_health = DATA_LAKE.get_network_health(window_minutes=5)
    latest_decision = get_latest_decision_snapshot()
    if isinstance(metrics, dict) and metrics.get('data_mode') == 'historical_db':
        historical_global = metrics.get('global_metrics', {}) or {}
        network_health = dict(network_health or {})
        network_health.update({
            'cvar_us': float(historical_global.get('cvar_per_ue_us', 0.0) or 0.0),
            'p95_us': float(historical_global.get('latency_p95_us', 0.0) or 0.0),
            'window_scope': 'run',
        })
    if latest_decision:
        network_health = dict(network_health or {})
        for field in (
            'network_improvement_pct',
            'cvar_improvement_pct',
            'p95_improvement_pct',
            'baseline_cvar_us',
            'baseline_p95_us',
            'improvement_source',
            'improvement_valid',
        ):
            if field in latest_decision:
                network_health[field] = latest_decision[field]
    if network_health is not None:
        # chaves consumidas por templates/dashboard.html; ausentes quando a
        # janela de 5 min não tem amostras per-UE ou agregadas
        network_health.setdefault('cvar_us', 0.0)
        network_health.setdefault('p95_us', 0.0)
    
    # Obter trend analysis (CORRETO!)
    from rapp_trend_analysis import TrendAnalysis
    trend_analyzer = TrendAnalysis(DATA_LAKE)
    trend_analysis = trend_analyzer.calculate_latency_slope(window_minutes=5)
    if isinstance(metrics, dict) and metrics.get('data_mode') == 'historical_db':
        trend_analysis = dict(trend_analysis or {})
        trend_analysis['scope'] = 'run'
    
    # Obter estado dos xApps
    slicer_state = xapp_status.get('SLICER', {}).get('status', 'UNKNOWN')
    energy_saver = 'UNKNOWN'  # Será atualizado com decisões reais
    
    # Obter última decisão
    try:
        if latest_decision:
            energy_saver = latest_decision.get('decision') or 'UNKNOWN'
    except:
        pass
    
    # NOVO: Calcular estatísticas por período
    period_stats = get_period_stats()
    
    # NOVO: Obter proteção das câmeras
    camera_protection = get_camera_protection()
    service_slas = get_service_sla_status()
    resource_summary = get_resource_summary()
    
    # NOVO: Obter histórico de CVaR para gráfico
    cvar_history = get_cvar_history(50)
    # O resumo normalizado também alimenta a primeira pintura da home; o
    # navegador passa a atualizá-lo pelo mesmo endpoint a cada 2 segundos.
    live_snapshot = build_live_collection_snapshot()
    # A home não precisa carregar referências de filesystem no HTML inicial.
    # Elas continuam disponíveis no endpoint técnico para diagnóstico.
    home_snapshot = dict(live_snapshot or {})
    home_snapshot.pop('run_dir', None)
    home_snapshot.pop('database', None)
    if isinstance(home_snapshot.get('training'), dict):
        home_snapshot['training'] = dict(home_snapshot['training'])
        home_snapshot['training'].pop('trace_jsonl', None)
    
    return render_template(
        'dashboard.html',
        metrics=metrics,
        xapp_status=xapp_status,
        policy_status=policy_status,
        decision_stats=decision_stats,
        pattern_summary=pattern_summary,
        recent_alerts=recent_alerts,
        latency_history=latency_history[-20:],
        cameras_history=cameras_history[-20:],
        cvar_history=cvar_history,
        timestamp=datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        # Novos dados para coordenação rApp-xApps
        network_health=network_health,
        trend_analysis=trend_analysis,
        slicer_state=slicer_state,
        energy_saver=energy_saver,
        # Dados de períodos
        current_period=period_stats['current_period'],
        current_period_name=period_stats['current_period_name'],
        current_cvar=period_stats['current_cvar'],
        period1_stats=period_stats['period1'],
        period2_stats=period_stats['period2'],
        # Dados de proteção das câmeras
        camera_protection=camera_protection,
        app1_monitoring=app1_monitoring,
        app2_monitoring=app2_monitoring,
        app3_monitoring=app3_monitoring,
        vehicle_history=vehicle_history,
        scenario_counts=scenario_counts,
        service_slas=service_slas,
        resource_summary=resource_summary,
        fixed_scenario=fixed_scenario,
        live_snapshot=home_snapshot,
    )


@app.route('/metrics')
def metrics_page():
    """Página de métricas detalhadas."""
    metrics = get_current_metrics()
    historical = isinstance(metrics, dict) and metrics.get('data_mode') == 'historical_db'
    extended = PATTERN_ENGINE.analyze_extended_metrics(30, include_historical=historical)
    link = PATTERN_ENGINE.analyze_link_quality(30, include_historical=historical)
    snapshot = metrics.get('global_metrics', {}) if isinstance(metrics, dict) else {}
    snapshot_info = {
        'mode': 'HISTÓRICO' if historical else 'RUNTIME',
        'label': 'último snapshot congelado do run' if historical else 'métricas do runtime',
        'datetime': metrics.get('snapshot_datetime') or metrics.get('datetime', '') if isinstance(metrics, dict) else '',
        'source': metrics.get('data_source', METRICS_FILE) if isinstance(metrics, dict) else METRICS_FILE,
        'p95_ms': float(snapshot.get('latency_p95_us', 0.0) or 0.0) / 1000.0,
        'cvar_ms': float(snapshot.get('cvar_per_ue_us', 0.0) or 0.0) / 1000.0,
        'pdcp': 'REAL' if int(snapshot.get('real_latency_sample_count', 0) or 0) > 0 else ('PROXY' if int(snapshot.get('proxy_latency_sample_count', 0) or 0) > 0 else 'INDISPONÍVEL'),
        'pdcp_samples': int(snapshot.get('real_latency_sample_count', 0) or 0),
        'throughput_mbps': float(snapshot.get('throughput_kbps', 0.0) or 0.0) / 1000.0,
    }
    
    return render_template(
        'metrics.html',
        metrics=metrics,
        extended=extended,
        link=link,
        snapshot_info=snapshot_info,
        timestamp=datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    )


@app.route('/decisions')
def decisions_page():
    """Página de histórico de decisões."""
    metrics = get_current_metrics() or {}
    decision_stats = get_decision_stats()
    recent_decisions = get_recent_decisions(60, limit=60)
    latest_decision = get_latest_decision_snapshot()
    historical = metrics.get('data_mode') == 'historical_db'
    
    return render_template(
        'decisions.html',
        decision_stats=decision_stats,
        recent_decisions=recent_decisions,
        latest_decision=latest_decision,
        historical=historical,
        timestamp=datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    )


@app.route('/conflicts')
def conflicts_page():
    """Página de gestão de conflitos O-RAN."""
    historical = (get_current_metrics() or {}).get('data_mode') == 'historical_db'
    conflict_end = _historical_conflict_end_timestamp()
    conflict_stats = DATA_LAKE.get_conflict_stats(24, end_timestamp=conflict_end)
    conflict_stats['scope'] = 'run' if historical else '24h'
    recent_conflicts = get_recent_conflicts(60)
    learned_report, learned_adjacency = get_learned_conflict_assets()
    service_slas = get_service_sla_status()

    return render_template(
        'conflicts.html',
        conflict_stats=conflict_stats,
        recent_conflicts=recent_conflicts,
        learned_report=learned_report,
        learned_adjacency=learned_adjacency,
        service_slas=service_slas,
        historical=historical,
        timestamp=datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    )


@app.route('/pattern')
def pattern_page():
    """Página de análise de padrões."""
    historical = (get_current_metrics() or {}).get('data_mode') == 'historical_db'
    summary = PATTERN_ENGINE.get_summary()
    # A coleta nativa persiste os padrões em extended_metrics e pode ser um
    # run congelado. Recalcula a leitura principal no escopo correto para não
    # apresentar o relógio atual como se fosse o estado do experimento.
    summary['current_analysis'] = PATTERN_ENGINE.analyze_current(
        include_historical=historical
    )
    hourly = PATTERN_ENGINE.detect_seasonal_patterns(
        7, include_historical=historical
    )
    daily = PATTERN_ENGINE.detect_day_of_week_pattern(
        7, include_historical=historical
    )
    window = PATTERN_ENGINE.calculate_energy_window(
        7, include_historical=historical
    )
    
    return render_template(
        'pattern.html',
        summary=summary,
        hourly=hourly,
        daily=daily,
        window=window,
        historical=historical,
        timestamp=datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    )


@app.route('/xapps')
def xapps_page():
    """Página de status dos xApps."""
    historical = (get_current_metrics() or {}).get('data_mode') == 'historical_db'
    metrics = get_current_metrics() or {}
    xapp_status = get_xapp_status()
    policy_status = get_policy_status()
    app1_monitoring = get_app1_monitoring()
    app2_monitoring = get_app2_monitoring()
    app3_monitoring = get_app3_monitoring()
    ack_stats = PATTERN_ENGINE.dl.conn.execute(
        "SELECT COUNT(*) FROM decisions_history WHERE datetime >= datetime('now', '-1 hour')"
    ).fetchone()[0]

    return render_template(
        'xapps.html',
        xapp_status=xapp_status,
        policy_status=policy_status,
        app1_monitoring=app1_monitoring,
        app2_monitoring=app2_monitoring,
        app3_monitoring=app3_monitoring,
        ack_stats=ack_stats,
        historical=historical,
        snapshot_datetime=metrics.get('snapshot_datetime') or metrics.get('datetime') or '',
        grafana_url=f"http://localhost:{RUNTIME_CONFIG['monitoring']['grafana_port']}",
        app1_url="http://localhost:5100",
        app3_url="http://localhost:5300",
        timestamp=datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    )


@app.route('/ml')
def ml_page():
    # ML permanece disponível no backend para análise de pesquisa, mas não é
    # uma superfície operacional independente da dashboard.
    return redirect('/decisions')

    # Código legado mantido abaixo para não perder o painel de pesquisa sem
    # necessidade; a rota pública não o apresenta mais.
    """Página de Machine Learning."""
    # Load ML status
    ml_status = {
        'loaded': False,
        'model_type': 'Random Forest',
        'accuracy': 0.0,
        'cv_mean': 0.0,
        'cv_std': 0.0,
        'classes': [],
        'n_features': 0
    }

    # Try to load training report
    report_path = str(Path(os.environ.get("GREENRAN_MODELS_DIR", Path(PROJECT_DIR) / "models")) / "training_report.json")
    if os.path.exists(report_path):
        try:
            with open(report_path, 'r') as f:
                report = json.load(f)
                ml_status = {
                    'loaded': True,
                    'model_type': 'Random Forest + XGBoost',
                    'accuracy': report.get('classifier', {}).get('random_forest_accuracy', 0),
                    'cv_mean': report.get('classifier', {}).get('cross_validation_mean', 0),
                    'cv_std': report.get('classifier', {}).get('cross_validation_std', 0),
                    'classes': report.get('classifier', {}).get('classes', []),
                    'n_features': len(report.get('features', []))
                }
        except Exception:
            pass

    # Get last ML prediction from decisions
    last_prediction = {'decision': 'N/A', 'confidence': 0, 'predicted_cvar_ms': 0}
    try:
        cursor = PATTERN_ENGINE.dl.conn.execute(
            """SELECT ml_decision, ml_confidence, ml_predicted_cvar_ms, decision
               FROM decisions_history
               WHERE ml_decision IS NOT NULL AND ml_decision != ''
               ORDER BY timestamp DESC LIMIT 1"""
        )
        row = cursor.fetchone()
        if row:
            last_prediction['decision'] = row[0] or 'N/A'
            last_prediction['confidence'] = row[1] or 0
            last_prediction['predicted_cvar_ms'] = row[2] or 0
    except Exception:
        pass

    # Get prediction history with ML data
    prediction_history = []
    try:
        cursor = PATTERN_ENGINE.dl.conn.execute(
            """SELECT timestamp, ml_decision, decision, ml_confidence,
                      ml_predicted_cvar_ms, ml_influenced
               FROM decisions_history
               WHERE ml_decision IS NOT NULL AND ml_decision != ''
               ORDER BY timestamp DESC LIMIT 20"""
        )
        for row in cursor.fetchall():
            ts = row[0] or 0
            # Convert Unix timestamp to readable format
            try:
                dt_str = datetime.fromtimestamp(ts).strftime('%Y-%m-%d %H:%M:%S')
            except:
                dt_str = str(ts)
            
            ml_dec = row[1] or 'N/A'
            rule_dec = row[2] or 'UNKNOWN'
            ml_conf = row[3] or 0
            ml_cvar = row[4] or 0
            influenced = row[5] or 0

            # Calculate concordance
            concordance = (ml_dec == rule_dec) if ml_dec not in ('N/A', 'NONE', '') else False

            prediction_history.append({
                'timestamp': dt_str,
                'ml_decision': ml_dec,
                'rule_decision': rule_dec,
                'confidence': ml_conf,
                'predicted_cvar_ms': ml_cvar,
                'ml_influenced': bool(influenced),
                'concordance': concordance
            })
    except Exception as e:
        print(f"Erro ao buscar histórico ML: {e}")

    # Calculate concordance percentage
    concordance_pct = 85.0  # Default
    if prediction_history:
        concordant = sum(1 for p in prediction_history if p.get('concordance', False))
        total = len([p for p in prediction_history if p['ml_decision'] != 'N/A'])
        if total > 0:
            concordance_pct = round(concordant / total * 100, 1)

    # Get feature importance
    feature_importance = {}
    if os.path.exists(report_path):
        try:
            with open(report_path, 'r') as f:
                report = json.load(f)
                fi = report.get('feature_importance', {})
                # Get top 5 features
                sorted_fi = sorted(fi.items(), key=lambda x: x[1], reverse=True)[:5]
                feature_importance = {k: round(v, 4) for k, v in sorted_fi}
        except Exception:
            pass

    if not feature_importance:
        feature_importance = {
            'cvar_ms': 0.25,
            'slope': 0.20,
            'cameras': 0.15,
            'hour': 0.10,
            'ues': 0.08
        }

    # Get retrain info
    retrain_count = 0
    next_retrain = "N/A"
    try:
        # Try to read from orchestrator stats (if available)
        pass
    except Exception:
        pass

    return render_template(
        'ml.html',
        ml_status=ml_status,
        last_prediction=last_prediction,
        prediction_history=prediction_history,
        concordance_pct=concordance_pct,
        feature_importance=feature_importance,
        retrain_count=retrain_count,
        next_retrain=next_retrain,
        now=datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    )


@app.route('/ops')
def ops_mobile_page():
    """Página móvel de operação do cenário real."""
    snapshot = build_mobile_ops_snapshot()
    return render_template(
        'ops_mobile.html',
        snapshot=snapshot,
        timestamp=datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    )


@app.route('/api/metrics')
def api_metrics():
    """API: Métricas atuais."""
    metrics = get_current_metrics()
    return jsonify(metrics or {})


@app.route('/api/ops')
def api_ops():
    """API: Resumo curto para operação móvel."""
    return jsonify(build_mobile_ops_snapshot())


@app.route('/api/collection/live')
def api_collection_live():
    """API: visão ao vivo da coleta online e do treinador TA-SAM."""
    response = jsonify(build_live_collection_snapshot())
    response.headers['Cache-Control'] = 'no-store, max-age=0'
    return response


@app.route('/api/extended')
def api_extended():
    """API: Métricas estendidas."""
    metrics = get_current_metrics() or {}
    extended = PATTERN_ENGINE.analyze_extended_metrics(
        30, include_historical=metrics.get('data_mode') == 'historical_db'
    )
    return jsonify(extended)


@app.route('/api/link')
def api_link():
    """API: Qualidade do enlace."""
    metrics = get_current_metrics() or {}
    link = PATTERN_ENGINE.analyze_link_quality(
        30, include_historical=metrics.get('data_mode') == 'historical_db'
    )
    return jsonify(link)


@app.route('/api/decisions')
def api_decisions():
    """API: Estatísticas de decisões."""
    stats = get_decision_stats()
    return jsonify(stats)


@app.route('/api/drl')
def api_drl():
    """API: Estatisticas do DRL no runtime."""
    stats = get_drl_stats()
    return jsonify(stats)


@app.route('/drl')
def drl_page():
    """Página: Visualização DRL."""
    drl = get_drl_stats()
    metrics = get_current_metrics() or {}
    return render_template('drl_dashboard.html', 
                        predictions=drl.get('recent', []),
                        stats=drl.get('stats', {}),
                        runtime_status=drl.get('runtime_status', {}),
                        historical=metrics.get('data_mode') == 'historical_db',
                        snapshot_datetime=metrics.get('snapshot_datetime') or metrics.get('datetime') or '')


@app.route('/api/history/<int:minutes>')
def api_history(minutes):
    """API: Histórico de métricas."""
    history = get_recent_metrics(minutes)
    return jsonify(history)


@app.route('/api/vehicle-history/<int:minutes>')
def api_vehicle_history(minutes):
    """API: Histórico agregado dos veículos."""
    return jsonify(get_vehicle_history(minutes, limit=120))


@app.route('/api/health')
def api_health():
    """API: Health dos xApps."""
    return jsonify(get_xapp_status())


@app.route('/api/app1')
def api_app1():
    """API: Snapshot da App1-Vigilancia."""
    return jsonify(get_app1_monitoring())


@app.route('/api/app2')
def api_app2():
    """API: Snapshot da App2-Monitoramento."""
    return jsonify(get_app2_monitoring())


@app.route('/api/app3')
def api_app3():
    """API: Snapshot da App3-Veicular."""
    return jsonify(get_app3_monitoring())


@app.route('/api/service-slas')
def api_service_slas():
    """API: Resumo consolidado dos SLAs de App1/câmeras, App3/veículos e App2/sensores."""
    return jsonify(get_service_sla_status())


@app.route('/api/alerts')
def api_alerts():
    """API: Alertas recentes."""
    alerts = ALERT_MANAGER.get_recent_alerts(20)
    return jsonify({'alerts': alerts})


@app.route('/api/pattern/summary')
def api_pattern_summary():
    """API: Resumo de padrões."""
    summary = PATTERN_ENGINE.get_summary()
    return jsonify(summary)


@app.route('/api/efficiency')
def api_efficiency():
    """API: Eficiência da rede."""
    efficiency = PATTERN_ENGINE.calculate_network_efficiency(30)
    return jsonify(efficiency)


@app.route('/api/energy')
def api_energy():
    """API: Estatísticas de energia."""
    stats = DATA_LAKE.get_energy_stats(24)
    return jsonify(stats)


@app.route('/api/resources')
def api_resources():
    """API: alocação e utilização de recursos separadas da energia."""
    return jsonify(get_resource_summary())


@app.route('/api/energy/current')
def api_energy_current():
    """API: Estado atual de energia."""
    import os
    historical = (get_current_metrics() or {}).get('data_mode') == 'historical_db'
    if historical:
        return jsonify({
            'action': 'UNKNOWN',
            'power_percent': None,
            'savings_percent': None,
            'model_power_w': None,
            'status_label': 'SEM COMANDO ATUAL',
            'data_mode': 'historical',
            'energy_metric_kind': 'calibrated_ru_mmwave_power_model',
            'physical_meter_available': False,
        })
    energy_file = as_str(XAPP_INTENTS_DIR / "energy_command.json")
    if os.path.exists(energy_file):
        try:
            with open(energy_file, 'r') as f:
                cmd = json.load(f)
                power = cmd.get('power_level', 100)
                savings = 100 - power
                action = cmd.get('action', 'UNKNOWN')
                try:
                    calibration = load_calibration()
                    model_power_w = state_power_w(
                        calibration,
                        cmd.get('ru_count', 1),
                        cmd.get('mmwave_count', 1),
                        power,
                    )
                    calibration_version = calibration.get('calibration_version', '')
                except ValueError:
                    model_power_w = None
                    calibration_version = ''
                return jsonify({
                    'action': action,
                    'power_percent': power,
                    'savings_percent': savings,
                    'timestamp': cmd.get('timestamp'),
                    'model_power_w': model_power_w,
                    'energy_metric_kind': 'calibrated_ru_mmwave_power_model',
                    'calibration_version': calibration_version,
                    'physical_meter_available': False,
                    'data_mode': 'historical' if historical else 'runtime',
                })
        except:
            pass
    return jsonify({
        'action': 'UNKNOWN',
        'power_percent': 100,
        'savings_percent': None,
        'model_power_w': None,
        'status_label': 'SEM COMANDO ATUAL',
        'data_mode': 'historical' if historical else 'unavailable',
        'energy_metric_kind': 'calibrated_ru_mmwave_power_model',
        'physical_meter_available': False,
    })


def main():
    import argparse
    
    parser = argparse.ArgumentParser(description='GreenRAN rApp Dashboard')
    parser.add_argument('--host', default=RUNTIME_CONFIG["dashboard"]["host"], help='Host para bind')
    parser.add_argument('--port', type=int, default=int(RUNTIME_CONFIG["dashboard"]["port"]), help='Porta')
    parser.add_argument('--debug', action='store_true', help='Debug mode')
    args = parser.parse_args()
    
    print("=" * 60)
    print("       GreenRAN rApp Dashboard (Flask)")
    print("=" * 60)
    print(f"  Host: {args.host}")
    print(f"  Port: {args.port}")
    print(f"  URL: http://localhost:{args.port}")
    print("=" * 60)
    print()
    print("  Rotas:")
    print("    /           - Dashboard principal")
    print("    /metrics    - Métricas detalhadas")
    print("    /decisions  - Histórico de decisões")
    print("    /pattern    - Análise de padrões")
    print("    /xapps      - Status dos xApps")
    print("    /api/collection/live - Coleta online ao vivo")
    print("    /api/*      - API REST")
    print()
    print("  Pressione Ctrl+C para encerrar")
    print("=" * 60)
    
    app.run(host=args.host, port=args.port, debug=args.debug)


if __name__ == '__main__':
    main()
