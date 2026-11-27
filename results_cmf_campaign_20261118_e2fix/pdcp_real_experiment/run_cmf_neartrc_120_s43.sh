#!/usr/bin/env bash
# CMF fiel ao artigo: CD/CR Agent no Near-RT RIC decide allow/modify/block sobre
# conflitos entre xApps. O rApp atua apenas como canal Non-RT -> Near-RT
# (fora do escopo CMF as decisoes por heuristica/SLA no Non-RT).
#
# Perfil drl_article_conflict_forced_v1 (binario ja buildado):
#   0-60s   baseline_healthy  -> ALLOWED (CR Agent)
#   60-120s camera_overload   -> BLOCKED (CR Agent, critical_service_priority)
# Feeder ligado injeta intents POWER_DOWN (xApp energy) para o CD Agent classificar.
set -uo pipefail

export GREENRAN_CMF_MODE="standalone"
export GREENRAN_CMF_STRATEGY="priority_service"
export GREENRAN_CMF_CONFLICT_TEST="1"
export GREENRAN_COLLECTION_DISABLE_APP_OVERRIDES="1"
export GREENRAN_SIM_TIME=120
export GREENRAN_WALL_TIME_LIMIT_SECONDS=3600
export GREENRAN_STOP_ON_DECISION_TARGET="0"
export GREENRAN_RAN_PRESSURE_PROFILE="drl_article_conflict_forced_v1"
export GREENRAN_RAN_PRESSURE_TIME_SOURCE="sim"
export GREENRAN_NS3_ENABLE_ENERGY_CSV="1"
export GREENRAN_NS3_ENABLE_TRACES="1"
export GREENRAN_NS3_BEARER_STATS_EPOCH_MS="100"
export GREENRAN_NS3_SINGLE_RUN="1"
export GREENRAN_TASAM_E2_CONTROL="1"
export GREENRAN_PDCP_STALE_SECONDS="600"
export GREENRAN_ARMD_MODE="off"
export GREENRAN_TASAM_ADVISOR_ENABLED="0"
export GREENRAN_E2_TERM_PORT="36621"
export GREENRAN_E2_XAPP_PORT="36622"
export GREENRAN_E2_LOCAL_PORT="38670"

cd /home/robert/orange_nuclear
bash results_cmf_campaign_20261118_e2fix/pdcp_real_experiment/run_tasam_cmf_direct_120.sh 43 /home/robert/orange_nuclear/runs_cmf_neartrc_direct_s43
