#!/bin/bash
# ASGARD / GreenRAN - Isolated ns-3.42 launcher (single Release/Optimized binary)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
NS3_DIR="${GREENRAN_NS3_DIR:-${PROJECT_DIR}/ns-O-RAN-flexric/mmwave-LENA-oran}"
NS3_BINARY="${GREENRAN_NS3_BINARY:-${NS3_DIR}/build-v10-release/scratch/ns3.42-Energy_saving_with_cell_utilization_scenario-optimized}"

SIM_TIME="${SIM_TIME:-600}"
SEED="${SEED:-100}"
E2_TERM_IP="${E2_TERM_IP:-127.0.0.1}"
E2_TERM_PORT="${E2_TERM_PORT:-36421}"
E2_LOCAL_PORT="${E2_LOCAL_PORT:-38470}"
E2_ENABLED="${E2_ENABLED:-true}"
E2_CONTROL="${E2_CONTROL:-true}"
VEHICLES="${VEHICLES:-0}"
PEDESTRIANS="${PEDESTRIANS:-0}"
PROFILE="${RAN_PRESSURE_PROFILE:-asgard_3phase_600s}"
ENERGY_PERIOD_MS="${ENERGY_SAMPLE_PERIOD_MS:-1000}"

RUN_ID="${ASGARD_RUN_ID:-ns3_s${SEED}_$$}"
WORK_DIR="${ASGARD_WORK_DIR:-${PROJECT_DIR}/runs/${RUN_ID}/ns3_work}"
ENERGY_DIR="${GREENRAN_NS3_ENERGY_OUTPUT_DIR:-${WORK_DIR}/ns3_energy}"

mkdir -p "${WORK_DIR}" "${ENERGY_DIR}"
cd "${WORK_DIR}"

exec "${NS3_BINARY}" \
  --e2TermIp="${E2_TERM_IP}" \
  --e2TermPort="${E2_TERM_PORT}" \
  --e2LocalPort="${E2_LOCAL_PORT}" \
  --e2lteEnabled="${E2_ENABLED}" \
  --e2nrEnabled="${E2_ENABLED}" \
  --e2ControlEnabled="${E2_CONTROL}" \
  --simTime="${SIM_TIME}" \
  --seed="${SEED}" \
  --mmWaveEnbNodes=3 \
  --activeCells=3 \
  --vehicles="${VEHICLES}" \
  --pedestrians="${PEDESTRIANS}" \
  --ranPressureProfile="${PROFILE}" \
  --energySamplePeriodMs="${ENERGY_PERIOD_MS}" \
  --enableTraces=true \
  --nativeAggregatedEvidence=true \
  --enableEnergyCsvDump=1 \
  --energyOutputDir="${ENERGY_DIR}" \
  "$@"
