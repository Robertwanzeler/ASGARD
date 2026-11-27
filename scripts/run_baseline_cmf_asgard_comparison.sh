#!/usr/bin/env bash
set -euo pipefail

echo "Comparação desativada: o braço CMF foi removido do caminho de execução." >&2
exit 64

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
SEED="${1:-46}"
RUN_ROOT="${2:-$PROJECT_ROOT/runs/baseline_cmf_asgard_seed${SEED}_$(date +%Y%m%d_%H%M%S)}"
RUN_ROOT="$(realpath -m "$RUN_ROOT")"

if [[ -e "$RUN_ROOT" ]]; then
  echo "diretório de comparação já existe: $RUN_ROOT" >&2
  exit 3
fi
mkdir -p "$RUN_ROOT"

# Freeze the simulator, E2 topology, actuator, event schedule and native
# telemetry requirements across all three sequential arms.
export GREENRAN_FIXED_SCENARIO_CONFIG="$PROJECT_ROOT/config/greenran_fixed_scenario.json"
export GREENRAN_WALL_TIME_LIMIT_SECONDS="${GREENRAN_WALL_TIME_LIMIT_SECONDS:-600}"
export GREENRAN_START_RIC="1"
export GREENRAN_TASAM_E2_CONTROL="1"
export GREENRAN_TASAM_REQUIRE_E2_READY_BEFORE_RAPP="1"
export GREENRAN_TASAM_E2_READY_TIMEOUT_S="${GREENRAN_TASAM_E2_READY_TIMEOUT_S:-120}"
export GREENRAN_NS3_E2_CONTROL_ENABLED="true"
export GREENRAN_NS3_E2DU_ENABLED="true"
export GREENRAN_NS3_E2NR_ENABLED="false"
export GREENRAN_NS3_E2CUUP_ENABLED="false"
export GREENRAN_NS3_E2CUCP_ENABLED="false"
export GREENRAN_NS3_USE_MC_UE_DEVICES="false"
export GREENRAN_E2_TERM_PORT="${GREENRAN_E2_TERM_PORT:-36521}"
export GREENRAN_E2_XAPP_PORT="${GREENRAN_E2_XAPP_PORT:-36522}"
export GREENRAN_E2_LOCAL_PORT="${GREENRAN_E2_LOCAL_PORT:-38570}"
export GREENRAN_NS3_RNG_RUN="$SEED"
export GREENRAN_CMF_MODE="disabled"

echo "Executando Baseline, CMF e ASGARD sequencialmente."
echo "seed=$SEED run_root=$RUN_ROOT"
echo "cada braço: ${GREENRAN_WALL_TIME_LIMIT_SECONDS}s; mesmo E2 executor e configuração"

run_arm() {
  local arm="$1"
  shift
  local status=0
  "$@" || status=$?
  printf '%s\t%s\n' "$arm" "$status" >> "$RUN_ROOT/arm_exit_status.tsv"
  echo "braço=$arm exit=$status"
  return 0
}

run_arm baseline bash "$SCRIPT_DIR/run_tasam_operational_baseline_10m.sh" \
  "$SEED" "$RUN_ROOT/baseline"

GREENRAN_CMF_MODE="standalone" run_arm cmf \
  bash "$SCRIPT_DIR/run_tasam_operational_cmf_only_10m.sh" \
  "$SEED" "$RUN_ROOT/cmf"

GREENRAN_CMF_MODE="disabled" run_arm asgard \
  bash "$SCRIPT_DIR/run_tasam_operational_assistant_only_10m.sh" \
  "$SEED" "$RUN_ROOT/asgard"

printf 'Comparação concluída. Resultados: %s\n' "$RUN_ROOT"
if grep -qv $'\t0$' "$RUN_ROOT/arm_exit_status.tsv"; then
  echo "um ou mais braços retornaram erro; consulte arm_exit_status.tsv e seus relatórios" >&2
  exit 1
fi
