#!/bin/bash
# Refaz os 3 braços CMF (seeds 43/46/47) com -x repassado ao energy_saver.
# Os braços ref100 já estão completos e não são reexecutados.
set -u
BASE=/home/robert/orange_nuclear
C=$BASE/results_cmf_campaign_20261118_e2fix
R=$BASE/runs_cmf_campaign_20261118_e2fix
LOG=$C/logs

# Novas portas para evitar qualquer resíduo das execuções anteriores
# seed43: e2t=36521 e2x=36522 loc=39470 off=600
# seed46: e2t=36541 e2x=36542 loc=39670 off=1400
# seed47: e2t=36561 e2x=36562 loc=39870 off=2200

run_arm() {
    local seed=$1 e2t=$2 e2x=$3 loc=$4 off=$5
    local name="cmf_seed${seed}"
    local state="$R/$name"
    # preservar evidência antiga deste braço em subdiretório
    [ -d "$state/energy" ] && mv "$state/energy" "$state/energy.failed_xorder_$(date +%H%M%S)"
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
        export GREENRAN_SOCKET_DIR="/tmp/cmf_e2fix2_s${seed}_sockets"
        export GREENRAN_E2_XAPP_PORT="$e2x"
        export GREENRAN_PORT_OFFSET="$off"
        export E2_TERM_PORT="$e2t"
        export E2_XAPP_PORT="$e2x"
        export E2_LOCAL_PORT="$loc"
        export CMF_CAMPAIGN_SEED="$seed"
        cd "$BASE" || exit 1
        bash "$C/run_cmf_arm.sh" > "$LOG/${name}.rerun.log" 2>&1
        echo $? > "$LOG/${name}.rerun.exit"
    ) &
    echo $! > "$LOG/${name}.rerun.pid"
    echo "[rerun] CMF seed=$seed pid=$(cat "$LOG/${name}.rerun.pid")"
}

run_arm 43 36521 36522 39470 600
run_arm 46 36541 36542 39670 1400
run_arm 47 36561 36562 39870 2200
echo "[rerun] 3 braços CMF relançados"
wait
echo "[rerun] conclusão"
