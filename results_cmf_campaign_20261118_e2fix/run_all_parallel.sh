#!/bin/bash
# Campanha CMF 2026-11-18 (correção E2SM-RC): 6 execuções paralelas.
# seeds 43/46/47 × (CMF com rApp/E2 corrigido | ref100 estático 100%).
# Parâmetros idênticos aos da campanha 2026-11-17.
# Cada braço tem STATE_DIR, sockets, portas E2/APP e logs isolados.
set -u
BASE=/home/robert/orange_nuclear
CAMPAIGN=$BASE/results_cmf_campaign_20261118_e2fix
RUNS=$BASE/runs_cmf_campaign_20261118_e2fix
LOG=$CAMPAIGN/logs
mkdir -p "$RUNS" "$LOG"

# Portas verificadas livres (E2 SCTP + APP TCP, sem colisão entre braços):
#   seed43 cmf      e2t=36421 e2x=36422 loc=38470 off=600
#   seed43 ref100   (sem RIC, sem ports E2) off=1000
#   seed46 cmf      e2t=36441 e2x=36442 loc=38670 off=1400
#   seed46 ref100   (sem RIC) off=1800
#   seed47 cmf      e2t=36461 e2x=36462 loc=38870 off=2200
#   seed47 ref100   (sem RIC) off=2600

NS3=$BASE/ns-O-RAN-flexric/mmwave-LENA-oran/build-v9-optimized/scratch/ns3.42-Energy_saving_with_cell_utilization_scenario-optimized

start_cmf() {
    local seed=$1 e2t=$2 e2x=$3 loc=$4 off=$5
    local name="cmf_seed${seed}"
    local state="$RUNS/$name"
    mkdir -p "$state"
    (
        export GREENRAN_STATE_DIR="$state"
        export GREENRAN_SIM_TIME=120
        export GREENRAN_CLEAN_SCOPE=instance
        export GREENRAN_INSTANCE_NAME="$name"
        export GREENRAN_ENABLE_MONITORING_STACK=0
        export GREENRAN_CARLA_MODE=mock
        export GREENRAN_ENABLE_CARLA_STACK=0
        export GREENRAN_REQUIRE_REAL_APP2_SENSORS=0
        export GREENRAN_RAN_PRESSURE_PROFILE=drl_article_v1
        export GREENRAN_NS3_ENABLE_TRACES=1
        export GREENRAN_XAPP_MODE=socket
        # Essenciais aos KPIs: RIC, ns-3, rApp, xApps, csv_to_metrics.
        # Não essenciais (desabilitados para paralelismo): CARLA, App1/2/3 HTTP,
        # dashboard, push Influx. O rApp lê métricas diretamente do
        # extended_metrics.json gerado pelo coletor — verificado em
        # rapp_orchestrator.py::_get_camera_sla_metrics().
        export GREENRAN_ENABLE_MONITORING_STACK=0
        export GREENRAN_ENABLE_CARLA_STACK=0
        export GREENRAN_SOCKET_DIR="/tmp/cmf_e2fix_s${seed}_cmf_sockets"
        export GREENRAN_E2_XAPP_PORT="$e2x"
        export GREENRAN_PORT_OFFSET="$off"
        export E2_TERM_PORT="$e2t"
        export E2_XAPP_PORT="$e2x"
        export E2_LOCAL_PORT="$loc"
        export CMF_CAMPAIGN_SEED="$seed"
        cd "$BASE" || exit 1
        bash "$CAMPAIGN/run_cmf_arm.sh" > "$LOG/${name}.log" 2>&1
        echo $? > "$LOG/${name}.exit"
    ) &
    echo $! > "$LOG/${name}.pid"
    echo "[orchestrator] CMF  seed=$seed pid=$(cat "$LOG/${name}.pid") e2t=$e2t e2x=$e2x"
}

start_ref100() {
    local seed=$1 off=$2
    local name="ref100_seed${seed}"
    local state="$RUNS/$name"
    mkdir -p "$state/energy"
    (
        cd "$BASE/ns-O-RAN-flexric/mmwave-LENA-oran" || exit 1
        setsid "$NS3" \
          --seed="$seed" --simTime=120 \
          --ueCount=20 --cameraUeCount=3 --vehicleUeCount=5 --mmWaveEnbNodes=3 \
          --fixedTxPowerPercent=100 --enableTraces=1 \
          --enableEnergyCsvDump=1 --energyOutputDir="$state/energy" \
          --e2TermIp=127.0.0.1 \
          --e2lteEnabled=false --e2nrEnabled=false \
          --e2du=false --e2cuUp=false --e2cuCp=false \
          > "$LOG/${name}.log" 2>&1
        echo $? > "$LOG/${name}.exit"
    ) &
    echo $! > "$LOG/${name}.pid"
    echo "[orchestrator] REF  seed=$seed pid=$(cat "$LOG/${name}.pid") (sem RIC, potência fixa 100%)"
}

start_cmf  43 36421 36422 38470 600
start_ref100 43 1000
start_cmf  46 36441 36442 38670 1400
start_ref100 46 1800
start_cmf  47 36461 36462 38870 2200
start_ref100 47 2600

echo "[orchestrator] 6 execuções em paralelo; aguardando conclusão..."
wait
echo "[orchestrator] conclusão:"
for name in cmf_seed43 ref100_seed43 cmf_seed46 ref100_seed46 cmf_seed47 ref100_seed47; do
    echo "  $name exit=$(cat "$LOG/${name}.exit" 2>/dev/null || echo '?')"
done
