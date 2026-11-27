#!/usr/bin/env bash
# Roda o CMF de acordo com o artigo (standalone/priority_service), seed 43,
# alinhado ao baseline 19/11: 120 s sim, dump de energia ligado, sem sobrecarga.
set -uo pipefail

export GREENRAN_CMF_MODE="standalone"
export GREENRAN_CMF_STRATEGY="priority_service"
export GREENRAN_CMF_CONFLICT_TEST="0"
export GREENRAN_COLLECTION_DISABLE_APP_OVERRIDES="1"
export GREENRAN_SIM_TIME=60
export GREENRAN_WALL_TIME_LIMIT_SECONDS=3600
export GREENRAN_STOP_ON_DECISION_TARGET="0"
export GREENRAN_RAN_PRESSURE_PROFILE="drl_article_conflict_forced_fast_v1"
export GREENRAN_NS3_ENABLE_ENERGY_CSV="1"
export GREENRAN_NS3_ENABLE_TRACES="1"
export GREENRAN_RAN_PRESSURE_TIME_SOURCE="sim"
export GREENRAN_NS3_BEARER_STATS_EPOCH_MS=100
export GREENRAN_TASAM_E2_CONTROL="1"
export GREENRAN_PDCP_STALE_SECONDS="600"
export GREENRAN_ENABLE_ENERGY_CSV=1
export GREENRAN_NS3_ENABLE_TRACES=1

cd /home/robert/orange_nuclear
bash scripts/run_tasam_operational_cmf_only_10m.sh 43 /home/robert/orange_nuclear/runs_cmf_article_s43_energy
