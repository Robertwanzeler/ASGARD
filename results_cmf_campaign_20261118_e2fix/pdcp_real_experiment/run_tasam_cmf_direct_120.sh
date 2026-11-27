#!/usr/bin/env bash
set -euo pipefail

# Independent CMF arm: baseline rApp rules plus conflict detection/resolution
# over conventional xApp intents; ARMD and TA-SAM policies are disabled.
# GREENRAN_CMF_MODE is overridable (shadow first, then standalone; the
# historical 2026-11-09 campaign used standalone).
SCRIPT_DIR="/home/robert/orange_nuclear/scripts"
PROJECT_ROOT="/home/robert/orange_nuclear"
MODEL_SEED="${1:-46}"
RUN_DIR="${2:-$PROJECT_ROOT/runs/tasam_operational_cmf_only_20261028_seed${MODEL_SEED}}"
RUN_DIR="$(realpath -m "$RUN_DIR")"
MANIFEST="$RUN_DIR/disabled_tasam_manifest.json"
CMF_FEEDER_PID=""

cleanup_cmf_feeder() {
  if [[ -n "$CMF_FEEDER_PID" ]] && kill -0 "$CMF_FEEDER_PID" 2>/dev/null; then
    kill "$CMF_FEEDER_PID" 2>/dev/null || true
    wait "$CMF_FEEDER_PID" 2>/dev/null || true
  fi
}
trap cleanup_cmf_feeder EXIT INT TERM

mkdir -p "$RUN_DIR"
for pid_file in "$RUN_DIR/rapp.pid" "$RUN_DIR/ns3.pid" "$RUN_DIR/ns3_supervisor.pid" "$RUN_DIR/wall_clock_supervisor.pid"; do
  if [[ -f "$pid_file" ]]; then
    pid="$(cat "$pid_file" 2>/dev/null || true)"
    if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
      echo "run_dir em uso: $RUN_DIR ($pid_file=$pid)" >&2
      exit 3
    fi
    rm -f "$pid_file"
  fi
done

python3 "$SCRIPT_DIR/prepare_tasam_ab_manifest.py" \
  --disabled --output "$MANIFEST" --label "cmf_only_seed_${MODEL_SEED}"

export GREENRAN_STATE_DIR="$RUN_DIR"
export GREENRAN_FIXED_SCENARIO_CONFIG="$PROJECT_ROOT/config/greenran_fixed_scenario.json"
export GREENRAN_SIM_TIME="${GREENRAN_SIM_TIME:-100000}"
export GREENRAN_WALL_TIME_LIMIT_SECONDS="${GREENRAN_WALL_TIME_LIMIT_SECONDS:-600}"
export GREENRAN_WALL_KEEP_RIC="0"
export GREENRAN_CLEAN_SCOPE="instance"
export GREENRAN_COLLECTION_EVENT_PROFILE="${GREENRAN_COLLECTION_EVENT_PROFILE:-drl_article_conflict_forced_fast_v1}"
export GREENRAN_COLLECTION_EVENT_TIME_SOURCE="${GREENRAN_COLLECTION_EVENT_TIME_SOURCE:-wall}"
export GREENRAN_COLLECTION_EVENT_TICK_S="0.25"
export GREENRAN_COLLECTION_EVENT_CYCLES="0"
export GREENRAN_COLLECTION_DISABLE_APP_OVERRIDES="1"
export GREENRAN_REAL_ONLY="1"
export GREENRAN_REQUIRE_REAL_PDCP="1"
export GREENRAN_START_RIC="${GREENRAN_START_RIC:-1}"
export GREENRAN_ORCHESTRATOR_INTERVAL="2"
export GREENRAN_TASAM_EXPORT_ALLOW_PROXY="0"
export GREENRAN_TASAM_TRUE_ONLINE_ENABLED="0"
export GREENRAN_ML_RETRAIN_ENABLED="false"
export GREENRAN_PDCP_STALE_SECONDS="600"
export GREENRAN_ARMD_MODE="off"
unset GREENRAN_ASSISTANT_DECISION_MODE
export GREENRAN_TASAM_ADVISOR_ENABLED="0"
export GREENRAN_TASAM_ADVISOR_MODE="shadow"
export GREENRAN_TASAM_EVAL_MANIFEST="$MANIFEST"
export GREENRAN_CONTROL_TRIAL_ENABLED="0"
export GREENRAN_CONTROL_TRIAL_STATE="$RUN_DIR/control_trial_state.json"
export GREENRAN_STOP_ON_DECISION_TARGET="0"
export GREENRAN_AB_MODE="operational_cmf_only"
export GREENRAN_AB_MODEL_SEED="$MODEL_SEED"
export GREENRAN_CMF_MODE="${GREENRAN_CMF_MODE:-standalone}"

if [[ "${GREENRAN_CMF_CONFLICT_TEST:-0}" == "1" ]]; then
  python3 "/home/robert/orange_nuclear/results_cmf_campaign_20261118_e2fix/pdcp_real_experiment/cmf_conflict_intent_feeder_direct.py" \
    --state-dir "$RUN_DIR" \
    > "$RUN_DIR/cmf_conflict_intent_feeder.log" 2>&1 &
  CMF_FEEDER_PID="$!"
  echo "$CMF_FEEDER_PID" > "$RUN_DIR/cmf_conflict_intent_feeder.pid"
fi

# Use the same native E2 executor for Baseline, CMF, and ASGARD. Only the
# decision policy changes between arms; this arm does not load assistant policies.
export GREENRAN_TASAM_E2_CONTROL="1"
export GREENRAN_TASAM_REQUIRE_E2_READY_BEFORE_RAPP="1"
export GREENRAN_NS3_E2_CONTROL_ENABLED="true"
export GREENRAN_NS3_E2DU_ENABLED="true"
export GREENRAN_NS3_E2NR_ENABLED="false"
export GREENRAN_NS3_E2CUUP_ENABLED="false"
export GREENRAN_NS3_E2CUCP_ENABLED="false"
export GREENRAN_NS3_USE_MC_UE_DEVICES="false"
export GREENRAN_E2_TERM_PORT="${GREENRAN_E2_TERM_PORT:-36521}"
export GREENRAN_E2_XAPP_PORT="${GREENRAN_E2_XAPP_PORT:-36522}"
export GREENRAN_E2_LOCAL_PORT="${GREENRAN_E2_LOCAL_PORT:-38570}"

export NS_GLOBAL_VALUE="RngRun=$MODEL_SEED"
run_status=0
bash "$SCRIPT_DIR/run_greenran_tasam_3du_wall10m.sh" || run_status=$?

wall_pid_file="$RUN_DIR/wall_clock_supervisor.pid"
if [[ -f "$wall_pid_file" ]]; then
  wall_pid="$(cat "$wall_pid_file" 2>/dev/null || true)"
  while [[ -n "$wall_pid" ]] && kill -0 "$wall_pid" 2>/dev/null; do
    sleep 2
  done
fi

if [[ -f "$RUN_DIR/rapp_data_lake.db" ]]; then
  python3 "$SCRIPT_DIR/evaluate_cmf_operational_run.py" \
    --run-dir "$RUN_DIR" \
    --output "$RUN_DIR/cmf_summary.json" || run_status=$?
else
  echo "[CMF] Data Lake ausente; não foi possível avaliar a alocação: $RUN_DIR/rapp_data_lake.db" >&2
  run_status="${run_status:-1}"
fi

exit "$run_status"
