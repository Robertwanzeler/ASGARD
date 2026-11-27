#!/bin/bash
# Monitora as 6 execuções paralelas e registra progresso periódico.
BASE=/home/robert/orange_nuclear
C=$BASE/results_cmf_campaign_20261118_e2fix
R=$BASE/runs_cmf_campaign_20261118_e2fix
LOG=$C/logs/progress.log
names="cmf_seed43 ref100_seed43 cmf_seed46 ref100_seed46 cmf_seed47 ref100_seed47"
while true; do
    echo "=== $(date -Is) ===" >> "$LOG"
    alive=0
    for n in $names; do
        f="$R/$n/energy/TasamControlObservations.csv"
        t=$(tail -1 "$f" 2>/dev/null | cut -d, -f1)
        p=$(ps aux | grep -F "Energy_saving_with_cell_utilization" | grep -v grep | grep -c "$n" 2>/dev/null || true)
        echo "  $n: sim_time=${t:-?}" >> "$LOG"
    done
    na=$(ps aux | grep -E "Energy_saving_with_cell_utilization_scenario-optimized" | grep -v grep | wc -l)
    echo "  ns3_processes=$na" >> "$LOG"
    [ "$na" -eq 0 ] && { echo "  DONE" >> "$LOG"; break; }
    sleep 120
done
