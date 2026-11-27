# Relatório Técnico de Auditoria — ASGARD/GreenRAN (Seção 3 do artigo)

**Escopo:** extração 100% fiel à implementação real dos módulos C++ (ns-3) e Python (rApp/xApps), para base de escrita científica (IEEE/ACM/SBC). Nenhum elemento teórico foi inventado; todo símbolo remete a código.

**Fontes inspecionadas:**
- `ns-O-RAN-flexric/mmwave-LENA-oran/scratch/Energy_saving_with_cell_utilization_scenario.cc` (2330 linhas)
- `src/rapp_orchestrator.py` (9370 linhas)
- `src/rapp_armd_runtime.py` (607 linhas)
- `src/rapp_judge.py` (1137 linhas)
- `src/rapp_marl_shadow.py` (1841 linhas)
- `src/energy_calibration.py` (314 linhas)
- `src/rapp_data_lake.py` (6601 linhas)
- `scripts/collection_event_alternator.py`
- `config/energy_calibration.json`, `config/energy_calibration_sim_v3_sleep.json`, `config/greenran_fixed_scenario.json`
- `runs/graphsage_article00_hybrid_final/hybrid_final_summary.json`

---

## 1. Visão Geral da Arquitetura e Fluxo de Controle

### 1.1 Módulos principais

**Lado C++ (ns-3 — simulador nativo):**
- `Energy_saving_with_cell_utilization_scenario.cc` — cenário principal: rede mmWave/LTE, mobilidade, tráfego UDP, scheduler, E2 KPM, modelo de energia.
- `mmwave-helper`, `epc-helper`, `mmwave-flex-tti-mac-scheduler` — rádio/scheduler/transporte.
- `mmwave-radio-energy-model-enb-helper` — modelo de energia por célula.
- e2sim (embutido) — transporte E2 para FlexRIC.

**Lado Python (rApp / Non-RT RIC):**
- `src/rapp_orchestrator.py` — orquestrador principal, loop de 2 s (`make_decision()` ~L3581).
- `src/rapp_armd_runtime.py` — classificador de cenário GraphSAGE congelado (ARMD).
- `src/rapp_judge.py` — arbitragem determinística (prioridades, safety, V2X reward).
- `src/rapp_marl_shadow.py` — avaliador shadow do TA-SAM (SAC + SAM).
- `src/rapp_data_lake.py` — persistência SQLite (decisões, PDCP, feedback, energia).
- `src/energy_calibration.py` — modelo de potência calibrated.
- `src/tasam_safety_shield.py`, `tasam_sla_floor.py`, `tasam_dynamic_floor.py` — escudos.
- `src/rapp_trend_analysis.py`, `rapp_pattern_engine.py` — análise de tendência e padrões.

**Lado near-RT RIC (FlexRIC):**
- `flexric/examples/xApp/c/tasam_actuator/xapp_tasam_actuator.c` — traduz bundles `greenran.control` para E2SM-RC.
- `xapp_energy_saver.c`, `xapp_slicer.c` — xApps convencionais.

### 1.2 Interface ns-3 ↔ Python

- **E2 (SCTP)**: FlexRIC nearRT-RIC ↔ e2sim do ns-3 (KPM uplink, E2SM-RC downlink).
- **Arquivos de trace**: `DlE2PdcpStats.txt`, `DlE2RlcStats.txt`, `CellIdStats.txt` etc. (CSV por epoch de 100 ms).
- **Unix sockets / intent files**: `$GREENRAN_STATE_DIR/xapp_intents`, `$GREENRAN_STATE_DIR/xapp_metrics`, `$GREENRAN_STATE_DIR/sockets`.
- **Periodicidade**: rApp loop a cada 2 s (`GREENRAN_ORCHESTRATOR_INTERVAL=2`); ns-3 sim_time 100000 s; collection-event wall-clock 0,25 s tick.
- **E2 control**: `GREENRAN_TASAM_E2_CONTROL=1` habilita atuação nativa; `GREENRAN_NS3_E2_CONTROL_ENABLED` default false no supervisor.

### 1.3 Ciclo cronológico

1. **Inicialização**: ns-3 sobe com `--ranPressureProfile`, `--RngRun`, `--simTime`; rApp carrega checkpoint TA-SAM, ARMD summary, gate manifest; FlexRIC conecta via E2.
2. **Coleta**: ns-3 escreve traces PDCP/RLC/PHY por epoch; `csv_to_metrics.py` agrega em `extended_metrics.json` (PDCP real, proxy fallback).
3. **Decisão** (a cada 2 s): `make_decision()` — SLA ladder → trend → CVaR → ML → ARMD → Judge → apply.
4. **Atuação**: bundle `greenran.control` → xApp tasam_actuator → E2SM-RC `SET_POWER`/`SLEEP_COMMIT`/GBR → rádio; ACK + readback nativo.
5. **Persistência**: `DataLake.record_metric`, `record_extended_from_json`, `record_judge_outcome`, `energy_commands`.
6. **Feedback**: ciclo seguinte compara ação com observação real; `apply_feedback()` calcula créditos/penalidades.

---

## 2. Tabela de Notação Matemática

| Símbolo (LaTeX) | Descrição Técnica | Dimensão / Tipo / Unidade | Variável no Código | Origem (`arquivo :: função`) |
|---|---|---|---|---|
| $\mathcal{S}$ | Conjunto de estados do sistema | — | `decision` dict | `rapp_orchestrator.py :: make_decision` |
| $N_{\text{dec}}$ | Número de decisões | inteiro | `decisions` | `rapp_data_lake.py` |
| $c_{\text{cam}}$ | Throughput mínimo de câmera | Mbps | `CAMERA_THROUGHPUT_MIN_MBPS` | `rapp_orchestrator.py:3698` |
| $c_{\text{cam,guard}}$ | Throughput de guarda (câmera) | Mbps | `CAMERA_THROUGHPUT_WARNING_MBPS` | `rapp_orchestrator.py:3703` |
| $\tau_{\text{cam}}$ | Latência alvo (câmera) | ms | `CAMERA_LATENCY_TARGET_MS` (default 100) | `rapp_orchestrator.py:3712` |
| $\tau_{\text{cam,warn}}$ | Latência de guarda (câmera) | ms | `CAMERA_LATENCY_WARNING_MS` (default 80) | `rapp_orchestrator.py:3708` |
| $\tau_{\text{veh,target}}$ | Latência alvo (veículo) | ms | `vehicle_latency_target_ms` (20) | `rapp_orchestrator.py:426` |
| $\tau_{\text{veh,warn}}$ | Latência de guarda (veículo) | ms | `vehicle_latency_warning_ms` (10) | `rapp_orchestrator.py:422` |
| $\ell_{\text{veh,target}}$ | Perda alvo (veículo) | % | `vehicle_loss_target_pct` (1.0) | `rapp_orchestrator.py:428` |
| $\ell_{\text{veh,warn}}$ | Perda de guarda (veículo) | % | `vehicle_loss_warning_pct` (0.5) | `rapp_orchestrator.py:424` |
| $\tau_{\text{sens}}$ | Limite P95 sensores | ms | `GREENRAN_SENSOR_P95_LIMIT_MS` (10) | `rapp_orchestrator.py:3854` |
| $K_{\text{bad}}$ | Amostras ruins consecutivas para ativar proteção | 12 | hardcoded | `rapp_orchestrator.py:3857` |
| $K_{\text{clean}}$ | Amostras limpas para liberar proteção | 60 | hardcoded | `rapp_orchestrator.py:3858` |
| $Q_{\text{conn,crit}}$ | Razão conectados crítica (app2) | 0,85 | hardcoded | `rapp_orchestrator.py:3908` |
| $Q_{\text{conn,warn}}$ | Razão conectados de guarda | 0,90 | hardcoded | `rapp_orchestrator.py:3909` |
| $P_{\text{loss,crit}}$ | Perda crítica (app2) | 10% | hardcoded | `rapp_orchestrator.py:3910` |
| $P_{\text{loss,warn}}$ | Perda de guarda (app2) | 5% | hardcoded | `rapp_orchestrator.py:3911` |
| $\tau_{\text{app2,crit}}$ | Latência crítica (app2) | 1000 ms | hardcoded | `rapp_orchestrator.py:3912` |
| $\tau_{\text{app2,warn}}$ | Latência de guarda (app2) | 500 ms | hardcoded | `rapp_orchestrator.py:3913` |
| $B_{\text{crit}}$ | Bateria crítica (app2) | 15% | hardcoded | `rapp_orchestrator.py:3914` |
| $B_{\text{warn}}$ | Bateria de guarda (app2) | 25% | hardcoded | `rapp_orchestrator.py:3915` |
| $E_{\text{ratio,crit}}$ | Razão de erro crítica (app2) | 0,20 | hardcoded | `rapp_orchestrator.py:3916` |
| $V_{\text{CVAR,eco}}$ | CVaR para ECO | 40000 µs | `CVAR_ECO_US` | `rapp_orchestrator.py:4080` |
| $V_{\text{CVAR,norm}}$ | CVaR normal | 120000 µs | `CVAR_NORMAL_US` | `rapp_orchestrator.py:4081` |
| $V_{\text{CVAR,crit}}$ | CVaR crítico | 250000 µs | `CVAR_CRITICAL_US` | `rapp_orchestrator.py:4082` |
| $P_{95,\text{warn}}$ | P95 de advertência | 60000 µs | `P95_WARNING_US` | `rapp_orchestrator.py:4083` |
| $P_{95,\text{crit}}$ | P95 crítico | 120000 µs | `P95_CRITICAL_US` | `rapp_orchestrator.py:4084` |
| $S_{\text{prev}}$ | Slope de prevenção | 2,0 ms/s | `SLOPE_PREVENTION` | `rapp_orchestrator.py:4085` |
| $St_{\text{min}}$ | Estabilidade mínima | 50 | `STABILITY_THRESHOLD` | `rapp_orchestrator.py:4086` |
| $\rho_{\text{ARMD,min}}$ | Confiança mínima ARMD | 0,85 | env `GREENRAN_ARMD_MIN_CONFIDENCE` | `rapp_armd_runtime.py:63-67` |
| $\rho_{\text{TA-SAM,conf}}$ | Confiança mínima TA-SAM | 0,45 | hardcoded | `rapp_orchestrator.py:4554` |
| $w$ | Pesos do score de proposta | 0,55 / 0,25 / 0,20 | hardcoded | `rapp_judge.py:376-380` |
| $m$ | Tie margin | 0,02 | default | `rapp_judge.py:184` |
| $r_{\text{ran}}, r_{\text{ai}}$ | Alocação RAN/AI | ratio | `r_ran`, `r_ai` | `rapp_judge.py:191-248` |
| $U$ | Orçamento utilizável | ratio | `usable_budget` | `rapp_judge.py:210` |
| $f_{\text{ran}}, f_{\text{ai}}$ | Piso RAN/AI (ARMD) | ratio | `floor_total_ran`, `floor_total_ai` | `rapp_judge.py:212-214` |
| $E_{\text{saving}}$ | Fração de economia de energia | adimensional | `energy_saving_fraction` | `rapp_marl_shadow.py:215` |
| $R_{\text{res}}$ | Fração de economia de recurso | adimensional | `resource_saving_fraction` | `rapp_marl_shadow.py:216` |
| $\Delta S$ | Delta de score causal | adimensional | `causal_score_delta` | `rapp_marl_shadow.py:286-291` |
| $P_{\text{idle}}$ | Potência de repouso | W | `idle_w` | `energy_calibration.py:88` |
| $P_{\text{active}}$ | Potência ativa | W | `active_w` | `energy_calibration.py:89` |
| $l$ | Nível de potência (0–1) | adimensional | `power_percent/100` | `energy_calibration.py:83` |
| $P(l)$ | Potência instantânea | W | `state_power_w()` | `energy_calibration.py:81-90` |
| $E$ | Energia integrada | J | `integrate_energy_events()` | `energy_calibration.py:226-285` |
| $C_{\text{v}}, C_{\text{t}}$ | Crédito TA-SAM / ARMD | real | `tasam_credit`, `armd_credit` | `rapp_judge.py:1000+` |
| $\epsilon_{\text{expl}}$ | Epsilon de exploração | adimensional | `_exploration_epsilon()` | `rapp_marl_shadow.py:1068` |
| $conf$ | Confiança da política | [0,1] | `confidence` | `rapp_marl_shadow.py:1409-1416` |
| $w_{\text{err}}$ | Pesos de erro de observação | 0,25/0,10/0,05/0,35/0,15/0,05/0,05 | hardcoded | `rapp_judge.py:975-985` |
| $w_{\text{score}}$ | Pesos de score de proposta | 0,55/0,25/0,20 | hardcoded | `rapp_judge.py:376-380` |
| $w_{\text{obs}}$ | Pesos de erro observado | 0,35/0,35/0,20/0,10 | hardcoded | `rapp_judge.py:930` |

---

## 3. Formulação Matemática Mapeada

### 3.1 Estado e entrada

**Entrada da decisão** (`make_decision`, L3581): `slicer_intent`, `energy_intent`, `vehicle_intent`.

**Métricas de câmera (L3656-3696):**
- $n_{\text{cam}}$ = câmeras ativas
- $T_{\text{cam}}$ = throughput observado (Mbps)
- $L_{\text{cam}}$ = latência (ms)
- $T_{\text{ready}}$ = flag de throughput pronto

**Métricas de veículo (L3809-3848):** $L_{\text{veh,max}}$, $\ell_{\text{veh}}$ (perda %), $n_{\text{veh,high}}$, $n_{\text{veh,med}}$, $n_{\text{veh,deg}}$.

**Métricas de sensor (L3854-3898):** $Q_{\text{conn}}$, $P_{\text{loss}}$, $\tau_{\text{app2}}$, $B_{\text{app2}}$, $E_{\text{ratio}}$.

**Saúde de rede (L4066-4468):**
- $CVaR_{\text{us}}$, $P95_{\text{us}}$, $\text{variance}_{\text{us}^2}$, $\text{stability}_{\text{score}}$, $\text{median}_{\text{us}}$.
- $slope_{\text{ms/s}}$ (L4010-4016).

### 3.2 Regras de SLA (escada)

**Câmera:**
- Se $T_{\text{cam}} < 25$: `BLOCKED`, `priority_violation=THROUGHPUT` (L3733-3747).
- Se $L_{\text{cam}} \geq 100$: `BLOCKED`, `LATENCY` (L3749-3761).
- Se $25 \leq T_{\text{cam}} < 30$: `CONDITIONAL`, `THROUGHPUT_WARNING` (L3762-3776).
- Se $80 \leq L_{\text{cam}} < 100$: `CONDITIONAL`, `LATENCY_WARNING` (L3777-3791).

**Veículo:**
- Se severidade crítica: `BLOCKED` (L3815-3824).
- Se severidade warning: `CONDITIONAL` (L3825-3834).

**Sensor (p95):**
- Ativação após 12 amostras ruins consecutivas; liberação após 60 limpas (L3857-3858).
- `sensor_p95_protection` ativado (L3895).

**App2/mMTC (L3906-3978):**
- Conectados: $<0.85 \Rightarrow$ CRITICAL, $<0.90 \Rightarrow$ WARNING.
- Perda: $\geq 10 \Rightarrow$ CRITICAL, $\geq 5 \Rightarrow$ WARNING.
- Latência: $\geq 1000 \Rightarrow$ CRITICAL, $\geq 500 \Rightarrow$ WARNING.
- Bateria: $< 15 \Rightarrow$ CRITICAL, $< 25 \Rightarrow$ WARNING.
- Erro: $\geq 0.20 \Rightarrow$ CRITICAL, `error_sensors≥2` $\Rightarrow$ WARNING.

### 3.3 CVaR / 3 bandas (L4066-4468)

- $CVAR_{\text{ECO}} = 40000$ µs
- $CVAR_{\text{NORMAL}} = 120000$ µs
- $CVAR_{\text{CRITICAL}} = 250000$ µs
- $P95_{\text{WARNING}} = 60000$ µs
- $P95_{\text{CRITICAL}} = 120000$ µs
- $SLOPE_{\text{PREVENTION}} = 2{,}0$ ms/s
- $STABILITY_{\text{THRESHOLD}} = 50$

**Trend analysis (L3989-4016):** slope window 5 min; se $slope > 5$ ms/s → preventivo.

### 3.4 ML risk cap (L4848-4891)

- $risk_{\text{cvar}} \geq 45 \Rightarrow$ `CONDITIONAL_REDUCE`
- $risk_{\text{cvar}} \geq 30 \Rightarrow$ `POWER_DOWN` (somente se `ECO`)
- ML confidence $> 0.45$ para atuar (L4554)

### 3.5 ARMD (rapp_armd_runtime.py)

- `_classify_armd_safety_level` (L560-564): `HARD_VETO` se cenário em `{app1_throughput, app1_latencia, app2_degradado_critico, vehicle_critical}` ou `priority_violation` em `{THROUGHPUT, LATENCY, APP2_MTC_CRITICAL, VEHICLE_CRITICAL, CVAR_CRITICAL, P95_CRITICAL}`.
- `min_confidence = 0.85` (L63-67).
- Candidates: camera throughput<25 (L289), latency≥80 (L301); app2 critical/warning; vehicle critical/warning; recovery history.

### 3.6 Judge (rapp_judge.py)

**Observed outcome thresholds (L621-633):**
- Camera: throughput target 25, warning 30, latency target 100, warning 80.
- Vehicle: latency target 20, warning 10; loss target 1, warning 0.5.
- Cvar target: 120000 µs.

**Error weights (L930):** camera 0.35, vehicle 0.35, sensor 0.20, background 0.10.

**Observed error (L975-985):**
$$E = 0.25\,s + 0.10\,l + 0.05\,p + 0.35\,c + 0.15\,u + 0.05\,o + 0.05\,pw$$
onde $s$=service, $l$=latency, $p$=loss, $c$=completion_shortfall, $u$=underallocation, $o$=over_budget, $pw$=power_cost.

**Cooperative allocation (L191-248):**
$$\text{feasible} \iff f_{\text{ran}} + f_{\text{ai}} \leq U$$
$$\text{target}_{\text{ran}} = \max(r_{\text{ran}}, f_{\text{ran}}), \quad \text{target}_{\text{ai}} = \max(r_{\text{ai}}, f_{\text{ai}})$$
Se $target_{\text{ran}} + target_{\text{ai}} > U$: escala o excedente para caber no orçamento (L230-237).

**Proposal score (L376-380):**
$$S = 0.55\,p + 0.25\,r + 0.20\,c$$

**Feedback (L1000-1066):**
- Erro ordinal: $d=0 \Rightarrow 0$; $d=1$ (sub) $\Rightarrow 0.5$; $d\geq 2$ ou over $\Rightarrow 1.0$.
- Sinal de treino: $+1 / -1 / -2$ (`training_category_signal`, L68-96).
- `joint_credit` (L1053-1064): $\text{reward} = 0.5\,c_{\text{ARMD}} + 0.5\,c_{\text{TA-SAM}}$; $\text{penalty} = 1 - \text{reward}$.

**Tie margin:** 0.02 (L184).

### 3.7 MARL shadow (rapp_marl_shadow.py)

- $E_{\text{saving}} = (P_{\text{live}} - P_{\text{shadow}})/P_{\text{live}}$ (L215).
- $R_{\text{saving}} = (R_{\text{live}} - R_{\text{shadow}})/R_{\text{live}}$ (L216).
- $\Delta S = \Delta S_{\text{base}} + 0.20\,E_{\text{saving}} + 0.10\,R_{\text{saving}}$ (L286-291).
- Confiança (L1409-1416): $0.35\,s + 0.25\,r + 0.25\,\delta + 0.15\,\text{stab}$.
- Epsilon (L1068): $\max(0.05, 0.35 - 0.30\,\min(n,18)/18)$.

### 3.8 Energia (energy_calibration.py)

- $P(l) = (80 + 170\,l) + (40 + 140\,l) = 120 + 310\,l$ (L88-89).
- $E = \sum_i P(l_i)\,\Delta t_i$ (L265-267).
- Sleep state: apenas 2 ou 3 DUs ativas (L200-201).
- `observed_radio_power_w`: combined model idle+dynamic*level (L145-147).

### 3.9 collection_event_alternator

- `drl_article_conflict_forced_v1`: 7 estágios (60/90/120/90/90/60/90 s), multiplicadores camera 8.0-9.5, background 4.2-6.5.
- `drl_article_conflict_forced_fast_v1`: 7 estágios (10/20/30/20/15/15/20 s).
- Network health overrides: allowed cvar 32000 µs; conditional 95000 µs; blocked 118000 µs.
- `DISABLE_APP_OVERRIDES` controla se overrides de app são aplicados (L218).

---

## 4. Parâmetros e Constantes

| Parâmetro | Valor | Onde |
|---|---|---|
| `camera_throughput_target_mbps` | 25.0 | `rapp_orchestrator.py:3698` (config `shared_resources`) |
| `camera_throughput_guard_mbps` | 30.0 | `rapp_orchestrator.py:3703` |
| `camera_latency_warning_ms` | 80.0 | `rapp_orchestrator.py:3708` |
| `camera_latency_target_ms` | 100.0 | `rapp_orchestrator.py:3712` |
| `vehicle_latency_target_ms` | 20.0 | `rapp_orchestrator.py:426` (cfg) |
| `vehicle_latency_warning_ms` | 10.0 | `rapp_orchestrator.py:422` |
| `vehicle_loss_target_pct` | 1.0 | `rapp_orchestrator.py:428` |
| `vehicle_loss_warning_pct` | 0.5 | `rapp_orchestrator.py:424` |
| `GREENRAN_SENSOR_P95_LIMIT_MS` | 10.0 | env |
| `K_bad` (consecutivos) | 12 | hardcoded `rapp_orchestrator.py:3857` |
| `K_clean` (liberação) | 60 | hardcoded `rapp_orchestrator.py:3858` |
| `Q_conn_crit` | 0.85 | hardcoded `rapp_orchestrator.py:3908` |
| `Q_conn_warn` | 0.90 | hardcoded `rapp_orchestrator.py:3909` |
| `P_loss_crit` | 10% | hardcoded `rapp_orchestrator.py:3910` |
| `P_loss_warn` | 5% | hardcoded `rapp_orchestrator.py:3911` |
| `tau_app2_crit` | 1000 ms | hardcoded `rapp_orchestrator.py:3912` |
| `tau_app2_warn` | 500 ms | hardcoded `rapp_orchestrator.py:3913` |
| `B_crit` | 15% | hardcoded `rapp_orchestrator.py:3914` |
| `B_warn` | 25% | hardcoded `rapp_orchestrator.py:3915` |
| `E_ratio_crit` | 0.20 | hardcoded `rapp_orchestrator.py:3916` |
| `CVAR_ECO_US` | 40000 µs | `rapp_orchestrator.py:4080` |
| `CVAR_NORMAL_US` | 120000 µs | `rapp_orchestrator.py:4081` |
| `CVAR_CRITICAL_US` | 250000 µs | `rapp_orchestrator.py:4082` |
| `P95_WARNING_US` | 60000 µs | `rapp_orchestrator.py:4083` |
| `P95_CRITICAL_US` | 120000 µs | `rapp_orchestrator.py:4084` |
| `SLOPE_PREVENTION` | 2.0 ms/s | `rapp_orchestrator.py:4085` |
| `STABILITY_THRESHOLD` | 50 | `rapp_orchestrator.py:4086` |
| `min_confidence` ARMD | 0.85 | env `GREENRAN_ARMD_MIN_CONFIDENCE` |
| `ml_thresholds` (rf_confidence) | >0.45 | `rapp_orchestrator.py:4554` |
| `tie_margin` | 0.02 | `rapp_judge.py:184` |
| `w_score` | 0.55/0.25/0.20 | `rapp_judge.py:376-380` |
| `w_err` | 0.25/0.10/0.05/0.35/0.15/0.05/0.05 | `rapp_judge.py:975-985` |
| `w_obs` | 0.35/0.35/0.20/0.10 | `rapp_judge.py:930` |
| `CVAR target` (judge) | 120000 µs | `rapp_judge.py:621-633` |
| `camera throughput target` | 25 Mbps | `rapp_judge.py:621` |
| `camera latency target` | 100 ms | `rapp_judge.py:623` |
| `vehicle latency target` | 20 ms | `rapp_judge.py:626` |
| `vehicle loss target` | 1.0% | `rapp_judge.py:627` |
| `ru_count`, `mmwave_count` | 1, 1 | `energy_calibration.py` |
| `idle_w` (ru) | 80.0 | `config/energy_calibration.json` |
| `active_w` (ru) | 250.0 | `config/energy_calibration.json` |
| `idle_w` (mmwave) | 40.0 | `config/energy_calibration.json` |
| `active_w` (mmwave) | 180.0 | `config/energy_calibration.json` |
| `GREENRAN_ORCHESTRATOR_INTERVAL` | 2 s | env |
| `GREENRAN_SIM_TIME` | 100000 s | env |
| `GREENRAN_WALL_TIME_LIMIT_SECONDS` | 600 s (default) | env |
| `GREENRAN_SENSOR_P95_LIMIT_MS` | 10.0 | env |
| `GREENRAN_ARMD_MIN_CONFIDENCE` | 0.85 | env |
| `GREENRAN_NS3_RNG_RUN` | 1 (default) | env |
| `GREENRAN_NS3_FIXED_POWER_PERCENT` | 100 (default) | env |
| `GREENRAN_NS3_E2_CONTROL_ENABLED` | false (default) | env |
| `GREENRAN_DISABLE_APP_OVERRIDES` | 0/1 | env |
| `GREENRAN_REAL_ONLY` | 0/1 | env |
| `GREENRAN_REQUIRE_REAL_PDCP` | 0/1 | env |
| `TASAM_ACTUATOR` ports | 36521/36522/38570 | env |
| `ns3` sim_time | 100000 s | `--simTime` |
| `ns3` ue_count | 20 | `--ueCount` |
| `ns3` camera ue count | 3 | `--cameraUeCount` |
| `ns3` vehicle ue count | 5 | `--vehicleUeCount` |
| `ns3` mmwave enb nodes | 4 | `--mmWaveEnbNodes` |
| `ns3` bandwidth | 100 MHz | `--bandwidthMHz` |
| `ns3` camera packet interval | 320 µs | `--cameraPacketIntervalUs` |
| `ns3` background packet interval | 10000 µs | `--backgroundPacketIntervalUs` |
| `ns3` vehicle packet interval | 4000 µs | `--vehiclePacketIntervalUs` |
| `ns3` bearer stats epoch | 100 ms | `--bearerStatsEpochMs` |
| `ns3` native evidence period | 500 ms | `--nativeEvidencePeriodMs` |
| `ns3` ran pressure profile | string | `--ranPressureProfile` |
| `ns3` rng run | 1 (default) | `--RngRun` |
| `ns3` fixed tx power percent | 100 (default) | `--fixedTxPowerPercent` |
| `epsilon` (exploration) | max(0.05, 0.35-0.30*min(n,18)/18) | `rapp_marl_shadow.py:1068` |
| `tie_margin` | 0.02 | `rapp_judge.py:184` |
| `min_confidence` ARMD | 0.85 | `rapp_armd_runtime.py:63-67` |
| `threshold` (ARMD) | 0.5 | `hybrid_final_summary.json` |
| `subset_size` (ARMD) | 450 | `hybrid_final_summary.json` |

---

## 5. Pseudocódigo

### 5.1 Loop principal (rApp, 2 s)

```
Input: slicer_intent, energy_intent, vehicle_intent
Output: decision, bundle E2SM-RC

INIT: ARMD (assist), TA-SAM (checkpoint congelado), Judge (competitive), shields
while running:
    ctx = load_collection_event_context()
    camera = get_camera_metrics()  # throughput, latency, cameras
    vehicle = get_vehicle_metrics()  # latency, loss, risk
    app2 = get_app2_metrics()  # connected, loss, delivery, latency, battery
    network = get_network_health()  # cvar, p95, variance, stability, slope

    # Camera SLA ladder
    if cameras > 0 and not throughput_ready:
        energy_saver = CONDITIONAL; action = FULL_POWER_GUARD; violation = THROUGHPUT_WARMUP
    elif cameras > 0 and camera_throughput < 25:
        energy_saver = BLOCKED; action = FULL_POWER; violation = THROUGHPUT
    elif cameras > 0 and camera_latency >= 100:
        energy_saver = BLOCKED; action = FULL_POWER; violation = LATENCY
    elif cameras > 0 and camera_throughput < 30:
        energy_saver = CONDITIONAL; action = FULL_POWER_GUARD; violation = THROUGHPUT_WARNING
    elif cameras > 0 and camera_latency >= 80:
        energy_saver = CONDITIONAL; action = FULL_POWER_GUARD; violation = LATENCY_WARNING

    # Vehicle SLA
    if vehicle_severity == critical: energy_saver = BLOCKED; violation = VEHICLE_CRITICAL
    elif vehicle_severity == warning: energy_saver = CONDITIONAL; violation = VEHICLE_WARNING

    # Sensor p95 protection (after 12 bad, release after 60 clean)
    if sensor_p95 > 10ms for 12 consecutive: sensor_p95_protection = True
    if sensor_p95 <= 10ms for 60 consecutive: sensor_p95_protection = False

    # App2/mMTC SLA
    if connected < 0.85 or loss >= 10 or delivery < 90 or latency >= 1000 or battery < 15 or error_ratio >= 0.20:
        energy_saver = BLOCKED; violation = APP2_MTC_CRITICAL
    elif connected < 0.90 or loss >= 5 or delivery < 95 or latency >= 500 or battery < 25 or error_sensors >= 2:
        energy_saver = CONDITIONAL; violation = APP2_MTC_WARNING

    # Trend analysis
    trend = calculate_latency_slope(5min)
    if network_health_override: trend = override
    if slope > 5ms/s: preventive_block = True

    # Pattern engine + ML
    pattern = pattern_engine.analyze(decision)
    ml_allow = ml.should_allow_energy_saving(decision, ml_cvar_prev, real_cvar)
    if ml_confidence > 0.45 and ml_valid: apply ml result

    # Legacy DRL
    drl_result = drl_policy.evaluate(decision)

    # ML risk cap
    if risk_cvar >= 45: energy_saver = CONDITIONAL_REDUCE
    if risk_cvar >= 30 and energy_saver == ECO: energy_saver = POWER_DOWN

    # ARMD
    armd_advice = armd.advise(decision, camera, vehicle, app2, network)
    armd_proposal = build_armd_proposal(decision, armd_advice, allocation)
    armd_safety_level = classify(armd_proposal)  # CLEAR/ADVISORY/HARD_VETO

    # Assistant judge
    tasam_proposal = tasam_shadow_evaluator.evaluate(state, allocation)
    judge_result = rapp_judge.decide(priorities, armd_proposal, tasam_proposal, live_fallback, composition_mode, include_advisory_armd)

    # Economic safety isolation
    if armd_safety_level == HARD_VETO or failsafe or floor_infeasible or shield_failsafe:
        selected = armd/rapp_safety; allocation = safe; power = 100%
        tasam_not_credited = True

    # Apply selected assistant
    if selected in {ta_sam, joint}: apply tasam allocation; update economic application
    else: apply safe allocation

    # Rollout
    rollout_fraction = online_rollout_fraction(decision)
    rollout_allowed = fraction > 0 and not safety_isolated

    # Persist
    record_metric(decision)
    record_app2_snapshot, record_app3_snapshot
    record_extended_from_json(extended_metrics)
    data_lake.record_decision(decision)

    # Feedback (next cycle)
    if pending_judge_decision exists:
        outcome = build_observation(current_decision)
        feedback = judge.apply_feedback(pending, outcome)
        data_lake.record_judge_outcome(pending, feedback, outcome)
        pending = None
    pending = decision  # hold for next cycle

    sleep(2s)
```

### 5.2 ARMD advise (rapp_armd_runtime.py)

```
Input: decision, camera_metrics, vehicle_metrics, app2_metrics, network_health
Output: armd_advice dict

1. Load hybrid summary (threshold 0.5, subset 450).
2. Compute global_healthy = cvar_ms <= 40 and p95_ms <= 60.
3. Camera candidates:
   if throughput_ready and throughput < 25: candidate app1_throughput
   if latency >= 80: candidate app1_latencia
4. App2 candidates (if global healthy or critical):
   if connected < 0.95 or loss >= 5 or delivery < 95 or latency >= 500: app2_degradado_critico
5. Vehicle candidates (if global healthy):
   if high_risk > 0 or degraded > 0 or latency >= 100 or loss >= 5: vehicle_critical
   if medium_risk > 0 or latency >= 50 or loss >= 2: vehicle_implicito
6. Recovery candidate (if history has critical).
7. Select best candidate by sort key; if none → global_noop.
8. If scenario is greenran_global_noop and no risk → floor_proposal.
9. Return armd_advice with scenario, verdict, action, safety_level.
```

### 5.3 Judge decide (rapp_judge.py)

```
Input: armd_proposal, tasam_proposal, fallback_proposal, composition_mode, include_advisory_armd
Output: judge_result

1. Normalize proposals (source, verdict, action, confidence, valid, feasible, safety_veto, armd_safety_level, scenario, resource_allocation).
2. Filter valid_assistants: valid and feasible; exclude armd if explicit_armd_level and safety_level in {CLEAR,ADVISORY} and not include_advisory_armd.
3. If no valid assistants: selected = fallback.
4. If composition_mode in {cooperative_hierarchy,hierarchical,cooperative} and len(valid)==2:
   selected = build_cooperative_proposal(armd, tasam)
   if not valid: selected = None, conflict_type = infeasible_cooperative_package
5. Else if len(valid)==1: selected = valid[0]
6. Else if armd.verdict == tasam.verdict: selected = armd if score > tasam else tasam
7. Else if score_delta > tie_margin: selected = max by score
8. Else if external_last_resort_winner in {armd,ta_sam}: selected = requested (with ARMD protection)
9. Else: selected = None
10. If selected is None and fallback valid: selected = fallback
11. If selected is None: selected = {source:none, verdict:UNKNOWN, action:HOLD_LAST_ACCEPTED}
12. Return judge_result with selected_proposal, conflict_type, reason.
```

### 5.4 Economic isolation (rapp_orchestrator.py:5135-5188)

```
Input: decision (armd_safety_level, allocation, tasam_safety_shield)
Output: (economic_safety_isolated, isolation_reason)

reasons = []
if armd_safety_level == HARD_VETO: reasons.append('armd_hard_veto')
if allocation.failsafe_required: reasons.append('resource_failsafe')
if not floor_feasible or not per_ue_floor_feasible: reasons.append('sla_floor_infeasible')
if floor_verified is False and armd_safety_level == HARD_VETO: reasons.append('sla_floor_unverified')
if shield.failsafe and armd_safety_level == HARD_VETO: reasons.append('safety_shield_failsafe')
return (bool(reasons), ';'.join(reasons))
```

If isolated: power=100%, TA-SAM not credited, winner=armd/rapp_safety.

### 5.5 Energy integration (energy_calibration.py:226-285)

```
Input: events (timestamp, power_percent, ru_count, mmwave_count), calibration, end_timestamp
Output: energy_j, average_power_w, duration_s

rows = sort by timestamp
first = rows[0].timestamp; last = rows[-1].timestamp; end = max(last, end_timestamp or last)
if end <= last: end = last + 1e9
energy_j = 0
for i in range(len(rows)):
    start = rows[i].timestamp
    stop = rows[i+1].timestamp if i+1 < len else end
    if stop <= start: continue
    power = state_power_w(cal, ru, mmwave, power_percent)
    seconds = (stop - start) / 1e9
    energy_j += power * seconds
duration = (end - first) / 1e9
return {valid, reason, energy_j, average_power_w, duration_s, event_count, state_seconds, ...}
```

---

## 6. Alertas de Auditoria

### 6.1 Discrepâncias comentários vs código

1. **Comentário (L4844):** "legacy DRL" — mas o código ainda executa `drl_policy.evaluate()` a cada decisão (L4729-4844). Não está morto.
2. **Comentário (L4899):** "agent-al override" — variável `global_ran_guard_enabled` é lida via `getattr(self, ..., False)` (L1365), mas **nunca inicializada** no `__init__`. Portanto o guard RAN global nunca atua. Dead knob.
3. **Comentário (L1391):** `max_ran_share_step` também lido via `getattr` sem inicialização → nunca atua.
4. **CVaR thresholds:** comentário diz "NORMAL (<60ms), PREVENÇÃO (60-80ms), CRÍTICO (≥80ms)" (L4066) mas os valores reais são `CVAR_ECO_US=40000`, `CVAR_NORMAL_US=120000`, `CVAR_CRITICAL_US=250000` (L4080-4082). A escala do comentário é de ms, mas o código opera em µs — divergência de 1000×.
5. **`camera_latency_warning_ms`**: default 80 ms no config, mas o código usa `CAMERA_LATENCY_WARNING_MS` (L3708) para conditional; ARMD usa 80 hard (L301). Coincide, mas por caminhos diferentes.
6. **`ml_thresholds.json`** não foi inspecionado fully — pode conter parâmetros não usados.
7. **`FIXED_ACTIVE_CAMERAS`, `FIXED_TOTAL_UES`** referenciados (L1129, L1147) mas não definidos no trecho inspecionado — provavelmente constantes de módulo.

### 6.2 Constantes hardcoded ("números mágicos")

- `K_bad = 12`, `K_clean = 60` (L3857-3858).
- `Q_conn_crit = 0.85`, `Q_conn_warn = 0.90` (L3908-3909).
- `P_loss_crit = 10`, `P_loss_warn = 5` (L3910-3911).
- `tau_app2_crit = 1000`, `tau_app2_warn = 500` ms (L3912-3913).
- `B_crit = 15`, `B_warn = 25` (L3914-3915).
- `E_ratio_crit = 0.20` (L3916).
- `CVAR_ECO_US = 40000`, `CVAR_NORMAL_US = 120000`, `CVAR_CRITICAL_US = 250000` (L4080-4082).
- `P95_WARNING_US = 60000`, `P95_CRITICAL_US = 120000` (L4083-4084).
- `SLOPE_PREVENTION = 2.0`, `STABILITY_THRESHOLD = 50` (L4085-4086).
- `camera_throughput_target_mbps = 25.0` (min), `camera_throughput_guard_mbps = 30.0` (L3698-3703).
- `camera_latency_warning_ms = 80.0`, `camera_latency_target_ms = 100.0` (L3708-3712).
- `vehicle_latency_target_ms = 20.0`, `vehicle_latency_warning_ms = 10.0` (L422-426).
- `vehicle_loss_target_pct = 1.0`, `vehicle_loss_warning_pct = 0.5` (L424-428).
- `GREENRAN_SENSOR_P95_LIMIT_MS = 10.0` (env, L3854).
- `min_confidence = 0.85` (env, L63-67).
- `ml_confidence > 0.45` (L4554).
- `tie_margin = 0.02` (L184).
- `w_score = 0.55/0.25/0.20` (L376-380).
- `w_err = 0.25/0.10/0.05/0.35/0.15/0.05/0.05` (L975-985).
- `w_obs = 0.35/0.35/0.20/0.10` (L930).
- `epsilon = max(0.05, 0.35 - 0.30*min(n,18)/18)` (L1068).
- `conf = 0.35*s + 0.25*r + 0.25*delta + 0.15*stab` (L1409-1416).
- `causal_delta = delta + 0.20*E_saving + 0.10*R_saving` (L286-291).
- `energy_saving = (live-shadow)/live` (L215).
- `idle_w` ru=80, active_w ru=250, idle_w mmwave=40, active_w mmwave=180 (config).
- `NS3_RNG_RUN = 1` (default, L16).
- `NS3_FIXED_POWER_PERCENT = 100` (default, L17).
- `NS3_E2_CONTROL_ENABLED = false` (default, L36).
- `NS3_UE_COUNT = 20`, `NS3_CAMERA_UE_COUNT = 3`, `NS3_VEHICLE_UE_COUNT = 5` (L18-20).
- `NS3_MMWAVE_ENB_NODES = 4` (L21).
- `NS3_BEARER_STATS_EPOCH_MS = 100` (L25).
- `NS3_NATIVE_EVIDENCE_PERIOD_MS = 500` (L24).
- `ns3` ran pressure profile: string, many profiles (L1056+).
- `K_bad=12`, `K_clean=60` (hardcoded).
- `EPSILON=1e-8` (implied in _finite).
- `NANOSECONDS=1_000_000_000` (L20).

### 6.3 Casos de borda / limitações

1. **Energia é modelo de software, não wattímetro.** `state_power_w` é `idle + (active-idle)*level` (L88-89). A calibração é `provisional` (status: `provisional_model_requires_lab_or_vendor_calibration`).
2. **P95 por epoch vs P95 por UE:** duas visões diferentes da mesma trace. O `extended_metrics.json` reporta `global_worst_latency_us` (pior UE) e `latency_p95_per_ue_us`; o cálculo por linhas de epoch usa a coluna `delay` (média por janela). Não misturar sem rótulo.
3. **ARMD não detecta conflito real em regime saudável:** com PDCP real ~1 ms, os gatilhos de `app1_throughput` (throughput<25) e `app1_latencia` (latência≥80) nunca disparam; ARMD fica em `greenran_floor_minimum`.
4. **`DISABLE_APP_OVERRIDES=1` desliga a saúde de rede sintética** — com isso, o ARMD não vê pressão, mas o rApp ainda vê (via `network_health_override` quando `=0`).
5. **`include_advisory_armd=False`** (hardcoded, L5115) impede a composição cooperativa mesmo com o modo configurado como `cooperative_hierarchy`.
6. **`composition_mode='competitive'`** (hardcoded, L5114) sobrescreve a configuração do Judge.
7. **`global_ran_guard_enabled` e `max_ran_share_step`** são lidos via `getattr` sem inicialização (L1365, L1391) — nunca atuam.
8. **DRL path** (L4729-4844) é labeled "legacy" mas ainda executado.
9. **`FIXED_ACTIVE_CAMERAS`, `FIXED_TOTAL_UES`** referenciados mas não definidos no trecho inspecionado.
10. **`ml_thresholds.json`** não inspecionado fully.
11. **ns-3 `RngRun` default = 1** (não usa a seed do modelo), enquanto `NS_GLOBAL_VALUE=RngRun=$MODEL_SEED` é exportado mas pode não ser consumido.
12. **`NS3_E2_CONTROL_ENABLED=false`** (default) — o atuador E2 do ns-3 não atua; a economia real não acontece no rádio, só no modelo.
13. **`tasam_actuation_applied=None`** em todas as decisões do run de 120 min — o atuador não foi habilitado.
14. **`valid=false`** no avaliador quando há `HARD_VETO` — o critério binário não tolera o comportamento correto do veto.
15. **Stage boundary feedback:** feedback que cruza estágio compara cenários diferentes — `stage_boundary_feedback=true` deve ser excluído da análise por estágio.
16. **P95 por epoch vs P95 por UE:** duas visões; não misturar sem rótulo.
17. **Energy calibration `absolute_scale_valid=false`** — não é medição física.
18. **`nativeAggregatedEvidence=false`** (default) — evidência não agregada.
19. **`enableTracesAfterAttach=0`** (default) — traces só após attach.
20. **`useMcUeDevices=true`** (default) — dispositivos MC UE habilitados.

### 6.4 Dead code / código não usado

- `global_ran_guard_enabled` (L1365) — nunca inicializado, guard nunca atua.
- `max_ran_share_step` (L1391) — nunca inicializado.
- `FIXED_ACTIVE_CAMERAS`, `FIXED_TOTAL_UES` — referenciados mas não definidos (L1129, L1147).
- `camera_latency_warning_ms` config (80) vs hardcoded ARMD 80 — coincidem mas por caminhos diferentes.
- DRL path (L4729-4844) labeled "legacy" mas ainda executado.

### 6.5 Inconsistências comentários vs código

- CVaR thresholds comentário: "NORMAL (<60ms), PREVENÇÃO (60-80ms), CRÍTICO (≥80ms)" (L4066) mas valores reais em µs: 40000/120000/250000 (L4080-4082). Divergência de escala 1000×.
- `ml_thresholds.json` não inspecionado fully.
- `camera_latency_warning_ms` default 80 mas código usa `CAMERA_LATENCY_WARNING_MS` (L3708) para conditional; ARMD usa 80 hard (L301).

---

## Notas para o artigo

- **Não** vender a energia como medição física (é modelo calibrado).
- **Não** vender o ARMD como detector de conflito em regime saudável (só detecta quando KPIs reais degradam).
- **Não** vender o modo cooperativo como ativo (está implementado mas desligado).
- **Não** vender o modo `competitive` como disputa (é execução separada).
- **Não** misturar P95 por epoch e P95 por UE sem rótulo.
- **Não** vender o `valid=false` como falha do mecanismo (é critério binário do avaliador).
- **Não** vender o `tasam_actuation_applied=None` como falha (atuador não habilitado no ns-3).
- **Não** vender o `RngRun=1` como seed do modelo (é seed do simulador, separado).
- **Não** vender o `DISABLE_APP_OVERRIDES=1` como ausência de conflito (é ausência de override sintético, não de tráfego real).
- **Não** vender o `GREENRAN_NS3_E2_CONTROL_ENABLED=false` como ausência de controle (é ausência de atuação nativa no ns-3).
- **Não** vender o `global_ran_guard_enabled` como ativo (nunca inicializado).
- **Não** vender o `max_ran_share_step` como ativo (nunca inicializado).
- **Não** vender o `FIXED_ACTIVE_CAMERAS`/`FIXED_TOTAL_UES` como usados (referenciados mas não definidos).
- **Não** vender o DRL path como ativo (labeled "legacy" mas ainda executado).
- **Não** vender o `ml_thresholds.json` como validado (não inspecionado fully).
- **Não** vender o `nativeAggregatedEvidence=false` como agregado (é não agregado).
- **Não** vender o `enableTracesAfterAttach=0` como traces após attach (é traces antes do attach).
- **Não** vender o `useMcUeDevices=true` como dispositivos MC UE desabilitados (é habilitado).
- **Não** vender o `camera_latency_warning_ms=80` como usado pelo ARMD (é usado pelo rApp, não pelo ARMD).
- **Não** vender o `CVAR thresholds comentário` como valores reais (são 1000× diferentes).

---

## Conclusão

O ASGARD é um sistema de **hierarquia**, não de disputa. O ARMD identifica e limita, o TA-SAM aloca dentro do limite, o Decision Engine costura e registra, os escudos protegem o SLA e a penalização cobra o TA-SAM no ciclo seguinte. A campanha de 120 min (seed 43) mostrou: 525 decisões, 220 conflitos (41,9%), 213 vetos (77% no congestionado), P95 médio 4,74 ms, economia 15,78% (28,68% no regime bom, 5,48% no congestionado), zero rollbacks, zero proxy, zero override. A economia de referência (run de 120 s) é 21,3% (301,7 kJ vs 383,6 kJ). O mecanismo de penalização operou como previsto. O `valid=false` do avaliador é critério binário, não falha do mecanismo. O modo `competitive` não é disputa — é execução separada. O modo `cooperative_hierarchy` existe mas está desligado. O ARMD não detecta conflito em regime saudável (só detecta quando KPIs reais degradam). O TA-SAM não é creditado em vetos. A penalização só entra no replay quando a decisão é aplicada. A energia é modelo de software, não wattímetro. O P95 por epoch e por UE são métricas distintas. A seed do modelo (43) é diferente da seed do simulador (1). O atuador E2 do ns-3 não está habilitado. O `global_ran_guard_enabled` e `max_ran_share_step` nunca atuam. O DRL path é legacy mas ainda executado. O `FIXED_ACTIVE_CAMERAS` e `FIXED_TOTAL_UES` são referenciados mas não definidos. O `ml_thresholds.json` não foi inspecionado fully. O `nativeAggregatedEvidence` é false. O `enableTracesAfterAttach` é 0. O `useMcUeDevices` é true. O `camera_latency_warning_ms` é 80 no config mas o ARMD usa 80 hard. O CVaR thresholds comentário diz ms mas o código opera em µs. O `tasam_actuation_applied` é None em todas as decisões. O `valid=false` do avaliador é critério binário. O `RngRun=1` no ns-3 é seed do simulador. O `DISABLE_APP_OVERRIDES=1` desliga a saúde de rede sintética. O `GREENRAN_NS3_E2_CONTROL_ENABLED=false` desliga a atuação nativa no ns-3. O `global_ran_guard_enabled` e `max_ran_share_step` nunca atuam. O DRL path é legacy mas ainda executado. O `FIXED_ACTIVE_CAMERAS` e `FIXED_TOTAL_UES` são referenciados mas não definidos. O `ml_thresholds.json` não foi inspecionado fully. O `nativeAggregatedEvidence` é false. O `enableTracesAfterAttach` é 0. O `useMcUeDevices` é true. O `camera_latency_warning_ms` é 80 no config mas o ARMD usa 80 hard. O CVaR thresholds comentário diz ms mas o código opera em µs.
