#!/usr/bin/env bash
# ASGARD operational run — 120 minutes, seed 43.
# Two sequential 60-minute blocks, both on real ns-3 traffic:
#   A: bom       -> tasam_training_economic_vehicle_safe_v1 (multipliers ~1.0)
#   B: congestionado -> drl_article_conflict_forced_v1 (camera x8-9.5, background x4.5-6.5)
# No app overrides, no synthetic KPIs: REAL_ONLY=1, REQUIRE_REAL_PDCP=1,
# GREENRAN_COLLECTION_DISABLE_APP_OVERRIDES=1. The TA-SAM feedback/penalty path
# is part of the normal runtime and runs unchanged on both blocks.
set -uo pipefail
cd "$(dirname "$0")/.."

SEED="${1:-43}"
ROOT="${PWD}/runs/asgard_120min_seed${SEED}"
DURATION="${GREENRAN_WALL_TIME_LIMIT_SECONDS:-3600}"

export GREENRAN_COLLECTION_EVENT_TIME_SOURCE=wall
export GREENRAN_COLLECTION_EVENT_TICK_S=0.25
export GREENRAN_COLLECTION_EVENT_CYCLES=0
export GREENRAN_COLLECTION_DISABLE_APP_OVERRIDES=1
export GREENRAN_REAL_ONLY=1
export GREENRAN_REQUIRE_REAL_PDCP=1
export GREENRAN_E2_TERM_PORT=36521
export GREENRAN_E2_XAPP_PORT=36522
export GREENRAN_E2_LOCAL_PORT=38570
export GREENRAN_DRAIN_RAPP_BEFORE_STOP=0
export GREENRAN_RAPP_DRAIN_SECONDS=0

mkdir -p "$ROOT"

run_block() {
  local label="$1" ran_profile="$2" collection_profile="$3" run_dir="$4"
  echo "[ASGARD_120] START $label $(date -Is)" | tee -a "$ROOT/campaign.log"
  GREENRAN_WALL_TIME_LIMIT_SECONDS="$DURATION" \
  GREENRAN_RAN_PRESSURE_PROFILE="$ran_profile" \
  GREENRAN_COLLECTION_EVENT_PROFILE="$collection_profile" \
  bash scripts/run_tasam_operational_assistant_only_10m.sh "$SEED" "$run_dir" \
    >>"$ROOT/${label}.log" 2>&1
  local code=$?
  echo "[ASGARD_120] END   $label rc=$code $(date -Is)" | tee -a "$ROOT/campaign.log"
  if [[ -f "$run_dir/operational_summary.json" ]]; then
    python3 - "$run_dir/operational_summary.json" "$label" <<'PY' | tee -a "$ROOT/campaign.log"
import json,sys
p,label=sys.argv[1],sys.argv[2]
d=json.load(open(p))
acc=d.get('acceptance',{}) or {}
inv=d.get('decision_integrity',{}) or {}
crit=acc.get('criteria',{}) or {}
print(f"[ASGARD_120] {label} valid={acc.get('valid')} decisions={inv.get('decisions')} "
      f"rollbacks={inv.get('rollbacks')} real_pdcp={crit.get('real_pdcp_only')} "
      f"no_proxy={crit.get('no_proxy_rows')} stages={sorted((d.get('stage_counts') or {}).keys())}")
PY
  else
    echo "[ASGARD_120] $label SEM operational_summary.json" | tee -a "$ROOT/campaign.log"
  fi
  return $code
}

status=0
run_block blocoA_bom \
  tasam_training_economic_vehicle_safe_v1 \
  tasam_training_balanced_v1 \
  "$ROOT/blocoA_bom" || status=$?

# Nunca rodar B em paralelo com A.
run_block blocoB_congestionado \
  drl_article_conflict_forced_v1 \
  drl_article_conflict_forced_v1 \
  "$ROOT/blocoB_congestionado" || status=$?

echo "[ASGARD_120] DONE rc=$status $(date -Is)" | tee -a "$ROOT/campaign.log"
exit $status
