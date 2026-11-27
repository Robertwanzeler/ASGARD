#!/usr/bin/env bash
set -euo pipefail

echo "Coleta desativada: o CMF foi removido do caminho de execução." >&2
exit 64

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
SEED="${1:-46}"
RUN_DIR="${2:-$PROJECT_ROOT/runs/cmf_asgard_same_input_20_$(date +%Y%m%d_%H%M%S)_seed${SEED}}"
CHECKPOINT_DIR="${3:-$PROJECT_ROOT/runs/tasam_greenran_train_20260808/tasam_selective/seed_00${SEED}/tasam_selective}"
RUN_DIR="$(realpath -m "$RUN_DIR")"

if [[ -e "$RUN_DIR" ]]; then
  echo "diretório da coleta já existe; não será sobrescrito: $RUN_DIR" >&2
  exit 3
fi
if [[ ! -f "$CHECKPOINT_DIR/tasam_marl_actors.pt" ]]; then
  echo "checkpoint TA-SAM ausente: $CHECKPOINT_DIR/tasam_marl_actors.pt" >&2
  exit 2
fi

mkdir -p "$RUN_DIR"
export GREENRAN_CMF_MODE="standalone"
export GREENRAN_CMF_CONFLICT_TEST="1"
export GREENRAN_CMF_FIXTURE_READY_TIMEOUT_S="${GREENRAN_CMF_FIXTURE_READY_TIMEOUT_S:-30}"
export GREENRAN_ASSISTANT_DECISION_MODE="assistant_judge"
export GREENRAN_DECISION_TARGET="20"
export GREENRAN_STOP_ON_DECISION_TARGET="0"
export GREENRAN_CONTROL_TRIAL_TARGET_DECISIONS="20"
export GREENRAN_NS3_RNG_RUN="$SEED"
export GREENRAN_WALL_TIME_LIMIT_SECONDS="${GREENRAN_WALL_TIME_LIMIT_SECONDS:-1800}"
export GREENRAN_TASAM_E2_READY_TIMEOUT_S="${GREENRAN_TASAM_E2_READY_TIMEOUT_S:-300}"
export GREENRAN_START_RIC="1"
export GREENRAN_TASAM_E2_CONTROL="1"
export GREENRAN_TASAM_REQUIRE_E2_READY_BEFORE_RAPP="1"
export GREENRAN_NS3_E2_CONTROL_ENABLED="true"
export GREENRAN_NS3_E2DU_ENABLED="true"
export GREENRAN_NS3_E2NR_ENABLED="false"
export GREENRAN_NS3_E2CUUP_ENABLED="false"
export GREENRAN_NS3_E2CUCP_ENABLED="false"
export GREENRAN_NS3_USE_MC_UE_DEVICES="false"
export GREENRAN_E2_TERM_PORT="${GREENRAN_E2_TERM_PORT:-36921}"
export GREENRAN_E2_XAPP_PORT="${GREENRAN_E2_XAPP_PORT:-36922}"
export GREENRAN_E2_LOCAL_PORT="${GREENRAN_E2_LOCAL_PORT:-38970}"
export GREENRAN_COLLECTION_EVENT_PROFILE="drl_article_conflict_forced_fast_v1"
export GREENRAN_COLLECTION_EVENT_TIME_SOURCE="wall"
export GREENRAN_COLLECTION_EVENT_TICK_S="0.25"
export GREENRAN_COLLECTION_EVENT_CYCLES="0"
export GREENRAN_COLLECTION_DISABLE_APP_OVERRIDES="0"
export GREENRAN_REAL_ONLY="1"
export GREENRAN_REQUIRE_REAL_PDCP="1"

mkdir -p "$RUN_DIR"
bash "$SCRIPT_DIR/run_tasam_operational_assistant_only_10m.sh" \
  "$SEED" "$RUN_DIR" "$CHECKPOINT_DIR" \
  > "$RUN_DIR/collection_launcher.log" 2>&1 &
launcher_pid="$!"

startup_deadline=$((SECONDS + GREENRAN_TASAM_E2_READY_TIMEOUT_S + 120))
while (( SECONDS < startup_deadline )); do
  if [[ -f "$RUN_DIR/rapp.pid" && -f "$RUN_DIR/ns3_supervisor.pid" \
        && -f "$RUN_DIR/wall_clock_supervisor.pid" ]]; then
    break
  fi
  if ! kill -0 "$launcher_pid" 2>/dev/null; then
    echo "runtime encerrou antes de iniciar; consulte $RUN_DIR/collection_launcher.log" >&2
    wait "$launcher_pid" || true
    exit 4
  fi
  sleep 1
done
if [[ ! -f "$RUN_DIR/rapp.pid" || ! -f "$RUN_DIR/ns3_supervisor.pid" \
      || ! -f "$RUN_DIR/wall_clock_supervisor.pid" ]]; then
  echo "timeout aguardando runtime; consulte $RUN_DIR/collection_launcher.log" >&2
  exit 4
fi

watcher_status=0
python3 "$SCRIPT_DIR/stop_on_decision_target.py" \
  --state-dir "$RUN_DIR" \
  --db "$RUN_DIR/rapp_data_lake.db" \
  --target 20 \
  --metrics-target 20 \
  --metrics-min-target 18 \
  --metrics-timeout-seconds 120 \
  --poll-seconds 0.2 \
  --finalize-real-metrics \
  > "$RUN_DIR/decision_target.log" 2>&1 || watcher_status=$?

launcher_status=0
wait "$launcher_pid" || launcher_status=$?
if [[ "$watcher_status" -ne 0 ]]; then
  echo "coletor de 20 decisões falhou (code=$watcher_status); consulte $RUN_DIR/decision_target.log" >&2
  exit "$watcher_status"
fi

python3 "$SCRIPT_DIR/evaluate_cmf_asgard_same_input.py" \
  --db "$RUN_DIR/rapp_data_lake.db" \
  --expected-decisions 20 \
  --output "$RUN_DIR/paired_decisions.json"
printf 'coleta pareada concluída; launcher_exit=%s resultados=%s\n' \
  "$launcher_status" "$RUN_DIR/paired_decisions.json"
