#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
SEED="${1:-46}"
RUN_ROOT="${2:-$PROJECT_ROOT/runs/article_kpi_pair_seed${SEED}_60s}"
RUN_ROOT="$(realpath -m "$RUN_ROOT")"
BASELINE_DIR="$RUN_ROOT/baseline"

resume_baseline=0
if [[ -e "$RUN_ROOT" ]]; then
  if [[ -f "$BASELINE_DIR/baseline_summary.json" \
        && ! -e "$RUN_ROOT/cmf" \
        && ! -e "$RUN_ROOT/comparison" ]] \
      && python3 -c 'import json,sys; sys.exit(0 if json.load(open(sys.argv[1])).get("acceptance", {}).get("valid") is True else 1)' \
        "$BASELINE_DIR/baseline_summary.json"; then
    resume_baseline=1
  else
    echo "campaign output already exists and cannot be safely resumed: $RUN_ROOT" >&2
    exit 3
  fi
else
  mkdir -p "$RUN_ROOT"
fi

export GREENRAN_FIXED_SCENARIO_CONFIG="$PROJECT_ROOT/config/greenran_fixed_scenario.json"
export GREENRAN_SIM_TIME="${GREENRAN_SIM_TIME:-60}"
export GREENRAN_NS3_SINGLE_RUN="1"
export GREENRAN_WALL_TIME_LIMIT_SECONDS="${GREENRAN_WALL_TIME_LIMIT_SECONDS:-3600}"
export GREENRAN_WALL_KEEP_RIC="0"
export GREENRAN_CLEAN_SCOPE="instance"
export GREENRAN_COLLECTION_EVENT_PROFILE="drl_article_conflict_forced_fast_v1"
export GREENRAN_COLLECTION_EVENT_TIME_SOURCE="wall"
export GREENRAN_COLLECTION_EVENT_TICK_S="0.25"
export GREENRAN_COLLECTION_EVENT_CYCLES="0"
export GREENRAN_COLLECTION_DISABLE_APP_OVERRIDES="0"
export GREENRAN_REAL_ONLY="1"
export GREENRAN_REQUIRE_REAL_PDCP="1"
export GREENRAN_START_RIC="1"
export GREENRAN_ORCHESTRATOR_INTERVAL="2"
export GREENRAN_ARMD_MODE="off"
export GREENRAN_TASAM_ADVISOR_ENABLED="0"
unset GREENRAN_ASSISTANT_DECISION_MODE
export GREENRAN_TASAM_TRUE_ONLINE_ENABLED="0"
export GREENRAN_ML_RETRAIN_ENABLED="false"
export GREENRAN_TASAM_EXPORT_ALLOW_PROXY="0"
export GREENRAN_PDCP_STALE_SECONDS="600"
export GREENRAN_TASAM_E2_CONTROL="1"
export GREENRAN_TASAM_REQUIRE_E2_READY_BEFORE_RAPP="1"
export GREENRAN_NS3_E2_CONTROL_ENABLED="true"
export GREENRAN_NS3_E2DU_ENABLED="true"
export GREENRAN_NS3_E2NR_ENABLED="false"
export GREENRAN_NS3_E2CUUP_ENABLED="false"
export GREENRAN_NS3_E2CUCP_ENABLED="false"
export GREENRAN_NS3_USE_MC_UE_DEVICES="false"
export GREENRAN_NS3_UE_COUNT="20"
export GREENRAN_NS3_CAMERA_UE_COUNT="3"
export GREENRAN_NS3_VEHICLE_UE_COUNT="5"
export GREENRAN_NS3_MMWAVE_ENB_NODES="3"
export GREENRAN_NS3_RNG_RUN="$SEED"
export GREENRAN_E2_TERM_PORT="${GREENRAN_E2_TERM_PORT:-36521}"
export GREENRAN_E2_XAPP_PORT="${GREENRAN_E2_XAPP_PORT:-36522}"
export GREENRAN_E2_LOCAL_PORT="${GREENRAN_E2_LOCAL_PORT:-38570}"

baseline_feeder_pid=""
cleanup_baseline_feeder() {
  if [[ -n "$baseline_feeder_pid" ]] && kill -0 "$baseline_feeder_pid" 2>/dev/null; then
    kill -TERM "$baseline_feeder_pid" 2>/dev/null || true
    wait "$baseline_feeder_pid" 2>/dev/null || true
  fi
}
trap cleanup_baseline_feeder EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

if [[ "$resume_baseline" == "1" ]]; then
  echo "Resuming after validated baseline arm: $BASELINE_DIR"
else
  mkdir -p "$BASELINE_DIR"
  python3 "$SCRIPT_DIR/cmf_conflict_intent_feeder.py" \
    --state-dir "$BASELINE_DIR" \
    > "$BASELINE_DIR/cmf_conflict_intent_feeder.log" 2>&1 &
  baseline_feeder_pid="$!"
  GREENRAN_STATE_DIR="$BASELINE_DIR" \
  GREENRAN_CMF_MODE="disabled" \
  GREENRAN_CMF_STRATEGY="priority_service" \
    bash "$SCRIPT_DIR/run_tasam_operational_baseline_10m.sh" "$SEED" "$BASELINE_DIR"
  cleanup_baseline_feeder
  baseline_feeder_pid=""
fi

GREENRAN_CMF_MODE="standalone" \
GREENRAN_CMF_STRATEGY="priority_service" \
GREENRAN_CMF_CONFLICT_TEST="1" \
  bash "$SCRIPT_DIR/run_tasam_operational_cmf_only_10m.sh" "$SEED" "$RUN_ROOT/cmf"

python3 "$SCRIPT_DIR/compare_greenran_article_kpis.py" \
  --baseline-dir "$BASELINE_DIR" \
  --cmf-dir "$RUN_ROOT/cmf" \
  --output-dir "$RUN_ROOT/comparison" \
  --warmup-seconds 10 \
  --measurement-end-seconds 60

printf 'Paired KPI campaign complete: %s\n' "$RUN_ROOT"
