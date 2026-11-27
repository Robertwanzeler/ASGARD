#!/usr/bin/env bash
# Executa o CMF "de acordo com o artigo" (Adamczyk & Kliks 2023) na seed 43,
# comparável ao baseline ref100 (120 s, janela 18-120 s, perfil drl_article_v1).
#
# Usa o script oficial da campanha do artigo:
#   scripts/run_tasam_operational_cmf_only_10m.sh
# que configura: GREENRAN_CMF_MODE=standalone, ARMD=off, advisor TA-SAM=0,
# manifest desabilitado (tasam_not_applied) e o caminho
# cmf_control_message.py + rapp_cr_agent.py + rapp_conflict_manager.py.
#
# Ajustes para comparabilidade com o baseline 19/11:
#   - GREENRAN_SIM_TIME=120 (em vez de 100000)
#   - perfil drl_article_v1 (em vez de conflict_forced_fast_v1)
#   - portas isoladas 36621/36622/38670
#   - SEM feeder de conflitos (CMF_CONFLICT_TEST=0): nao injeta intents sinteticas
#   - SEM checkpoint TA-SAM externo (manifest disabled pelo proprio script)
set -uo pipefail

export GREENRAN_STATE_DIR="/home/robert/orange_nuclear/runs_cmf_article_s43"
export GREENRAN_SIM_TIME=120
export GREENRAN_WALL_TIME_LIMIT_SECONDS=3600
export GREENRAN_COLLECTION_EVENT_PROFILE=drl_article_v1
export GREENRAN_E2_TERM_PORT=36621
export GREENRAN_E2_XAPP_PORT=36622
export GREENRAN_E2_LOCAL_PORT=38670
export GREENRAN_CMF_CONFLICT_TEST=0
# PATCH: desligar TODOS os overrides sintéticos (app1/app2/vehicle/network_health)
# para que o rApp use APENAS a latencia PDCP real, sem CVaR inflado.
export GREENRAN_COLLECTION_DISABLE_APP_OVERRIDES=1
export GREENRAN_CMF_MODE=standalone
export GREENRAN_CMF_STRATEGY=priority_service
export GREENRAN_REQUIRE_REAL_PDCP=0
export GREENRAN_REQUIRE_REAL_APP2_SENSORS=0
export GREENRAN_CARLA_MODE=mock
export GREENRAN_ENABLE_CARLA_STACK=0
export GREENRAN_ENABLE_MONITORING_STACK=0

cd /home/robert/orange_nuclear
bash results_cmf_campaign_20261118_e2fix/pdcp_real_experiment/run_tasam_operational_cmf_only_10m_no_overrides.sh 43 "$GREENRAN_STATE_DIR"
