# Relatório Técnico Completo — Projeto ASGARD (v3)

**Arquitetura, Implementação, Resultados Verificados (G0 → G3 v3) e Decisão Arquitetural para G4**  
**Data:** 2026-12-03  
**Status da Execução:** Gate G0, G1, G2 e G3 v1 **CONCLUÍDOS** | **Gate G3 v3 CONCLUÍDO** (`37/37` simulações `OK`, determinismo `3× OK` em `A3`, `pytest` `21 passed in 0.90s`) | Gate G4 (`test` 30 seeds + `reserve` 10 seeds) **SELADO (aguardando revisão dos dados)**

---

## 1. Visão Geral e Evolução Arquitetural (v1 → v3)

O **ASGARD (*Anticipatory Shadow-Gated O-RAN Conflict Mitigation*)** é um sistema de mitigação preventiva de conflitos entre múltiplas xApps no Near-RT RIC sobre simulação realista 5G mmWave em **ns-3.42** (`mmwave-LENA-oran`). O problema central abordado é que xApps concorrentes — controle de potência de transmissão (**ES-TxPower**), desligamento de células (**ES-CellSleep**) e fatiamento de recursos (**Slicer-PRB**) — operam em laço fechado sobre métricas compartilhadas (PRBs, interferência intercelular, atraso e energia), gerando conflitos diretos e indiretos que sistemas reativos tradicionais (**CMF** — *Conflict Mitigation Framework*) só detectam *após* a degradação de KPI.

### Por que evoluímos de G3 v1 para G3 v3?

O piloto inicial do Gate G3 (**v1**, 37/37 simulações em `runs/g3_pilot/g3_pilot_summary.json`) validou a segurança do sistema (100% de cumprimento de SLA nos braços com Shadow/Gate), mas revelou duas limitações científicas críticas:

1. **Degenerescência `A1 ≡ A3` (ambos com 270.930,46 J e 23,49% de economia):**
   - Em `src/asgard_candidates.py` (v1), `build_candidate_slots()` inseria `only_slicer`, `only_energy_saver` e `merged_all_proposals` **antes** de `cmf_resolved` e deduplicava pela primeira ocorrência. Como `cmf_resolved` coincidia com uma dessas combinações, era descartado silenciosamente (avaliado **0 vezes**).
   - O vetor de observação do TA-SAM não possuía features do ARMD/CMF, tornando `A1` (sem ARMD) e `A3` (completo) indistinguíveis na prática.
2. **Por que `A4` (29,52% de economia) vencia `A3` (23,49%) na v1:**
   - O TA-SAM v1 era um *contextual bandit* com **`gamma = 0`**, cabeça Gaussiana contínua seguida de `softmax` (pesos convexos) e arredondamento conservador em passos de 5% (`convex_quantize`), treinado **sem** a máscara do *Fail-Closed Gate*.
   - Sem horizonte temporal (`gamma = 0`), o RL apenas tentava aproximar por amostragem o mesmo problema de 1 passo que o `A4` (`argmin` no Shadow + Gate) resolve de forma exata. Além disso, o medo de violações de `CellSleep` no treino sem máscara prendia a política em `keep_current` (peso médio 0,60–0,82).

### Correções Estruturais na v3

| Eixo | Implementação G3 v1 | Implementação G3 v3 |
| :--- | :--- | :--- |
| **Acoplamento temporal no ns-3** | Trocas de estado sem custo físico de transição/oscilação | `--sleepTransitionEnergyJ=180.0`, `--sleepWakeDelayMs=200`, `--reconfigSwitchEnergyJ=45.0`, `--pingPongPenaltyEnergyJ=60.0` |
| **Deduplicação de candidatos** | `cmf_resolved` descartado após `only_*`/`merged_*` | `CAND_LABELS[2] = "cmf_resolved"` prioritário; flag `is_cmf_resolved` computada antes da deduplicação |
| **Observabilidade ARMD/CMF + Tempo** | Cego a ARMD/CMF e histórico de trocas | `CTX_DIM=15` com `armd_icd_count_norm`, `ledger_blocked_flag`, `armd_groups_norm`, `prev_tx_delta_norm`, `steps_since_switch_norm` |
| **Política do TA-SAM** | Gaussiana + `softmax` + mistura convexa + `veto_head` | **`Categorical(logits)`** discreto sobre 7 slots, máscara do **Fail-Closed Gate** ativa no treino e na inferência, sem `veto_head` |
| **Aprendizado sequencial** | `gamma = 0` (bandit de 1 passo) | **PPO sequencial com GAE (`gamma = 0.95`, `gae_lambda = 0.95`)** sobre episódios `(seed, arm, cell, t_ms)` |

---

## 2. Arquitetura e Implementação Detalhada (Camada por Camada)

### 2.1 Camada 1 — Simulador ns-3.42, Cenário e Acoplamento Temporal

- **Cenário C++:** `ns-O-RAN-flexric/mmwave-LENA-oran/scratch/Energy_saving_with_cell_utilization_scenario.cc`
- **Configuração:** `config/asgard_scenario.json` e `config/asgard_seeds.json`
- **Topologia:** 1 célula LTE âncora (4G) + 7 células gNB mmWave 5G (`cell_id` 2..8, **3 setores/células** ativos no controle RIC); 21 UEs móveis com tráfego misto eMBB/URLLC/IoT e 8 pedestres configurados no benchmark; duração padrão **120 s** de tempo simulado (`t_sim_ms`), passo de decisão `delta_t_ms = 2000 ms` (**60 passos/episódio**, ~180 decisões célula-passo por episódio após *warmup*).
- **SLAs monitorados:**
  - Vazão mínima: `thr >= 25.0 Mbps`
  - Latência p95 máxima: `p95 <= 100.0 ms`
  - Sensibilidade/cobertura: `sens >= 0.95`
- **Acoplamento Temporal Físico (v3):**
  - `sleepTransitionEnergyJ = 180.0 J` por transição para/de `CellSleep`
  - `sleepWakeDelayMs = 200 ms` de atraso de despertar da célula
  - `reconfigSwitchEnergyJ = 45.0 J` por reconfiguração de parâmetros
  - `pingPongPenaltyEnergyJ = 60.0 J` por oscilação de decisão em passos consecutivos (`ping_pong`)
- **Ponte Síncrona:** Socket Unix síncrono controlado exclusivamente pelo relógio simulado (`t_sim_ms`). O tempo de parede de inferência é medido separadamente em `inference_wall_ms.csv`, garantindo **0 viés de tempo real**.
- **Blindagem de Dados (Zero Leakage):** Partições disjuntas por SHA-256 em `config/asgard_seeds.json`: `train` (20 seeds), `val` (10 seeds), `test` (30 seeds, selado) e `reserve` (10 seeds, selado).

### 2.2 Camada 2 — xApps Heurísticas e CMF Fiel (*Conflict Mitigation Framework*)

- **xApps Base:**
  1. `es_txpower`: ajusta `tx_power_delta_db` conforme utilização/carga.
  2. `es_cell_sleep`: propõe `cell_sleep` em baixa carga.
  3. `slicer_prb`: ajusta alocação de PRBs entre fatias (`slicer_prb_ratio`).
- **ControlLedger e `FaithfulCMF`** (`src/asgard_cmf.py`):
  - Implementa detecção direta (DCD) via parâmetros sobrepostos no `ControlLedger` e mitigação baseada em histórico recente e grupos de parâmetros (PG).
  - Suporta modos `complete` (conhecimento total das regras de grupo) e `incomplete` (70% completo / 30% incompleto nos episódios de treino para simular lacunas realistas de modelagem de conflitos indiretos).

### 2.3 Camada 3 — ARMD (`ARMDGraphSAGE`) e Shadow Ensemble (`ShadowEnsemble`)

- **ARMD (`models/armd_graphsage.pt`):** Rede **GraphSAGE** treinada sobre o grafo de dependências células × parâmetros × KPIs para antecipar **conflitos indiretos (ICD)** entre xApps antes da atuação.
- **Shadow Ensemble (`models/shadow_predictor.pt`):** Ensemble de **M = 5 MLPs** que prediz, para qualquer tupla `(estado_atual, ação_candidata)`, a distribuição esperada de violação de SLA (`prob_violacao`, `z_margin = 0.0`) e energia esperada normalizada por `e_ref_j = 952.125 J`.
- **Fail-Closed Gate (`FailClosedGate`):** Filtro determinístico de segurança. Bloqueia qualquer candidato cujo risco de SLA exceda o limiar calibrado pelo `ShadowEnsemble`. Caso todos os candidatos ativos falhem no Gate, aciona o *fallback* seguro **`keep_current`**, contabilizado separadamente em `gate_fallback_rate`.

### 2.4 Camada 4 — Espaço de Ações Discreto e Árbitro TA-SAM v3

- **Geração dos 7 Slots Candidatos (`src/asgard_candidates.py`):**
  - `CAND_LABELS` ordenados com prioridade explícita para **`cmf_resolved` no slot 2** (antes de `only_*` e `merged_all_proposals`).
  - Flag `is_cmf_resolved` calculada **antes** da deduplicação. Slots inválidos ou duplicados recebem máscara booleana `False`.
- **Arquitetura do TA-SAM v3 (`src/asgard_tasam.py`, `schema="asgard.tasam.v3"`):**
  - **Entrada por slot (`SLOT_DIM = 21`):** proposta normalizada, deltas físicos, predições do `ShadowEnsemble` (energia, probabilidade de SLA, incerteza), flags de origem (`is_cmf_resolved`, `is_keep_current`, etc.).
  - **Contexto global (`CTX_DIM = 15`):** estado de tráfego/célula + sinais ARMD/CMF (`armd_icd_count_norm`, `ledger_blocked_flag`, `armd_groups_norm`) + estado temporal (`prev_tx_delta_norm`, `steps_since_switch_norm`).
  - **Cabeça de Política:** **`Categorical(logits)`** sobre os 7 slots com mascaramento `-inf` nos slots inválidos/duplicados ou bloqueados pelo `Fail-Closed Gate`, **idêntico no treino e na inferência**. A antiga cabeça `veto_head` foi removida.
  - **Otimização:** PPO sequencial com GAE (`gamma = 0.95`, `gae_lambda = 0.95`) em `src/asgard_tasam_env.py` e `scripts/train_tasam.py`.

### 2.5 Matriz de Braços Experimentais (7 Braços no Piloto G3)

| Braço | Descrição Funcional |
| :--- | :--- |
| **B0** | Baseline sem controle xApp (referência absoluta de energia e SLA) |
| **B1** | xApps atuando diretamente sem CMF, sem ARMD, sem Shadow/Gate |
| **B3** | CMF tradicional reativo (com `ControlLedger`, sem Shadow/Gate/TA-SAM) |
| **A1** | Ablação: Gate + Shadow + TA-SAM **sem** ARMD (`cmf_resolved` e features ARMD desativados) |
| **A2** | Ablação: CMF + ARMD + Shadow + Gate (sem política RL sequencial) |
| **A3** | **ASGARD Completo:** CMF + ARMD + Shadow + Fail-Closed Gate + **TA-SAM v3 (PPO sequencial)** |
| **A4** | **Oráculo/Regra Míope (`argmin`):** CMF + ARMD + Shadow + Fail-Closed Gate + escolha gulosa de menor energia em 1 passo |

---

## 3. Resultados Verificados até o Momento

### 3.1 Gate G0 — Benchmark, Determinismo e Calibração de Simulação
- Fonte: `runs/g0_benchmark/g0_benchmark_summary.json`
- **CRN (*Common Random Numbers*):** Distinção estatística entre seeds confirmada; **4× determinismo exato** verificado para mesma seed.
- **Tempos de referência:** S1 = `421 s`, S4 = `540 s`, S6 = `620 s`; `--pedestrians=8` adicionou `+87,1%` de custo de parede.

### 3.2 Gate G1 — Validação das xApps e CMF Fiel
- Fonte: `runs/g1_validation/g1_validation_summary.json`
- **12/12 execuções OK**; **3× determinismo exato** em `B3`.
- Contagem de rótulos de verdade offline (*truth labeler*): `189` / `424` / `176` eventos por categoria, validando a diferença entre CMF completo e incompleto.

### 3.3 Gate G2 — Treinamento e Validação de ARMD + Shadow Ensemble
- Fontes: `runs/g2_train_interventions/g2_train_summary.json`, `g2_val_summary.json`, `models/g2_training_report.json`, `runs/g2_validation/g2_validation_summary.json`
- **Dataset:** `6.120` transições em `train` e `2.754` transições em `val`.
- **ARMD (`ARMDGraphSAGE`):** `Edge AUROC = 0.978`, `F1 = 0.9744`, *recall* de conflitos indiretos entre grupos omitidos = `0.8519`.
- **Shadow Ensemble (`M = 5`):** `SLA AUROC = 0.9416`, `z_margin = 0.0`, `e_ref_j = 952.125`.
- **Validação G2 do braço `A4`:** `SLA = 1.0` (100% de conformidade) com `30,8%` de economia energética.

### 3.4 Gate G3 v1 — Piloto Diagnóstico (37/37 OK)
- Fonte: `runs/g3_pilot/g3_pilot_summary.json`
- **Segurança comprovada:** `B1` teve apenas `62,16%` de SLA e `B3` `80,59%`, enquanto `A1`, `A2`, `A3` e `A4` mantiveram conformidade de SLA, porém com `A1 ≡ A3` (23,49% de economia, 270.930,46 J) e `A4` superior (29,52% de economia). Esse diagnóstico motivou diretamente a arquitetura v3.

### 3.5 Gate G3 v3 — Treinamento Offline Sequencial (`gamma = 0.95`)
- Fonte: `models/g3_offline_report.json` (`schema="asgard.g3_offline_report.v3"`, `iters=200`, `device="cuda"`)
- Avaliação no ambiente sequencial de validação (`val`):

| Política / Braço (`val`) | Energia / `e_ref` | Violação (Hinge) | Taxa de Troca (`switch_rate`) | Taxa de Ping-Pong (`ping_pong_rate`) | Retorno `J_ref_reward` |
| :--- | :---: | :---: | :---: | :---: | :---: |
| `keep_current` | 1.02367 | 0.13070 | 0.0000 | 0.0000 | -1.67718 |
| `a4_rule` (guloso 1 passo) | **1.08064** | 0.10916 | 0.8555 (85,55%) | 0.1296 (12,96%) | -1.65395 |
| **TA-SAM v3 (`lam_s=2.0, lam_pp=0.15`, iter 180)** | 1.08970 | 0.10916 | **0.1612 (16,12%)** | **0.0171 (1,71%)** | **-1.64011 (melhor)** |

> **Conclusão do Offline Sequencial v3:** Com acoplamento temporal real, o `a4_rule` míope troca de decisão em **85,55%** dos passos e gera **12,96%** de *ping-pong*. O **TA-SAM v3** reduziu as trocas em **5,3×** (`16,12%`) e o *ping-pong* em **7,6×** (`1,71%`), superando `a4_rule` no retorno acumulado (`-1.64011` vs `-1.65395`).

### 3.6 Gate G3 v3 — Execução Real Completa no ns-3 (Pipeline `task-1322` Concluído)

- **Stage 0 (`B0` em `val[:5]`):** **5/5 OK** (`wall = 2267–2288 s`).
- **Round 1 (`train` real no ns-3, 20/20 seeds OK — `models/tasam/tasam_round1.json`):**
  - `n = 3948` transições | `mean_violation_hinge = 0.0` | `mean_energy_over_eref = 1.050845` | `mean_switch = 0.103850` (**10,39%**) | `mean_ping_pong = 0.003799` (**0,38%**) | `mean_reward = -1.053492`
  - Checkpoint: `models/tasam/tasam_round1.pt` (`sha256: 656af433...`)
- **Round 2 (`train` real no ns-3, 20/20 seeds OK — `models/tasam/tasam_round2.json`):**
  - `n = 3940` transições | `mean_violation_hinge = 0.0` | `mean_energy_over_eref = 1.048877` | `mean_switch = 0.101777` (**10,18%**) | `mean_ping_pong = 0.003807` (**0,38%**) | `mean_reward = -1.051484`
  - Checkpoint: `models/tasam/tasam_round2.pt` (`sha256: 39c62747...`)
- **Seleção de Checkpoint (`val[0..1]`, `6/6` OK — `models/g3_calibration.json`):**
  - Os 3 candidatos (`c0_offline`, `round1`, `round2`) empataram na avaliação determinística em `val[0..1]` (`selected_label = c0_offline`, `sha256: 293b05a1...`): `SLA = 1.0`, `sensor_delivery = 0.9998`, `energy_savings_pct = -0.01%`, `gate_fallback_rate = 0.0033`, `switch_rate = 0.0016`, `ping_pong_rate = 0.0`, `max_cam_p95_ms = 31.101`, `mean_j_real = -1.20867`.
- **Piloto G3 v3 (`runs/g3_pilot_v3/g3_pilot_summary.json` — `37/37` OK, `a3_determinism_3x.ok = true`, `pytest` `21 passed in 0.90s`):**

| Braço (`aggregate_all_5`) | SLA Met | Sensor Delivery | Energia Pós-Warmup (J) | Economia vs B0 | Latência p95 máx (ms) | `switch_rate` | `ping_pong_rate` | Wall p95 (ms) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **B0** (Baseline) | 1,0000 | 0,9998 | 354.029,18 | 0,00% | 31,101 | 0,00% | 0,00% | 0,2311 |
| **B1** (xApps livres) | 0,6059 | 0,9117 | 277.865,54 | +21,51% | 2000,0 | 92,88% | 27,06% | 0,4165 |
| **B3** (CMF reativo) | 0,7863 | 0,9444 | 294.340,40 | +16,85% | 2000,0 | 87,91% | 18,89% | 0,7630 |
| **A1** (sem ARMD + TA-SAM v3) | 1,0000 | 0,9998 | 354.056,18 | -0,01% | 31,101 | 0,20% | 0,00% | 4,7197 |
| **A2** (CMF+ARMD+Gate) | 1,0000 | 0,9998 | 354.029,18 | 0,00% | 31,101 | 0,00% | 0,00% | 8,8353 |
| **A3** (ASGARD + TA-SAM v3) | 1,0000 | 0,9998 | 354.056,18 | -0,01% | 31,101 | 0,20% | 0,00% | 8,9996 |
| **A4** (**ASGARD + `argmin` Shadow+Gate**) | **1,0000** | **0,9998** | **248.339,42** | **+29,84%** | **31,101** | **3,59%** | **0,13%** | **11,3906** |

> Em `A4`, o *Fail-Closed Gate* bloqueou em média **`78,06%`** (`mean_gate_block_rate = 0.7806`, `mean_steps_with_fallback = 203.4`) das propostas de risco, enquanto em `A1`/`A3` registrou `gate_fallback_rate = 0.0039`, `mean_gate_block_rate = 0.0036` e `mean_steps_with_fallback = 1.2`.

- **Veredito Estatístico `A3` vs `A4` (*Bootstrap* IC 95% em `val[:5]`):**
  - `delta_energy_savings_pct_a3_minus_a4`: **`-29,842%`** (`IC 95%: [-32,616%, -27,026%]`)
  - `delta_energy_j_a3_minus_a4`: **`+105.716,762 J`** (`IC 95%: [+95.229,512 J, +116.204,012 J]`)
  - `delta_ping_pong_rate_a3_minus_a4`: **`-0,0013`** (`IC 95%: [-0,0039, 0,0]`)
  - **Recomendação (`decision_recommendation`):** **`adopt_A4_argmin_primary_A3_ablation`**

---

## 4. Análise da Decisão Arquitetural e Próximos Passos (Pré-Gate G4)

1. **Por que `A4` (`argmin` sobre Shadow + Gate) venceu com folga mesmo sob custos físicos de transição:**
   - Diferentemente do ambiente *surrogate* (onde `a4_rule` comutava em `85,55%` dos passos), no **ns-3 real** o *Fail-Closed Gate* já filtra `78,06%` das ações instáveis antes da decisão. Como consequência, `A4` operou naturalmente com **`3,59%` de `switch_rate`** e **`0,13%` de `ping_pong_rate`** (contra `92,88%` / `27,06%` em `B1` e `87,91%` / `18,89%` em `B3`), entregando **`+29,84%` de economia energética líquida** com **`100%` de SLA** e latência de inferência `p95 = 11,39 ms`.
2. **Por que `A3` (TA-SAM v3) colapsou para `keep_current` na avaliação determinística:**
   - Embora tenha treinado com `switch_rate ≈ 10,2%` durante a amostragem estocástica nos Rounds 1 e 2 (`mean_reward = -1.051`), sob `argmax` determinístico com `gamma = 0.95` e penalidades de troca, o PPO favoreceu a ação conservadora `keep_current` (`switch_rate = 0,20%`, economia `-0,01%`).
3. **Critério de Decisão Aplicado e Gate G4:**
   - Pelo critério pré-definido antes do experimento, como `A3` não superou `A4` dentro do IC 95% das 5 seeds, **`A4` (`argmin` sobre Shadow + Fail-Closed Gate) deve ser adotado como árbitro principal do ASGARD**, mantendo-se o **TA-SAM (`A3`) como estudo de ablação** no artigo.
   - As partições **`test` (30 seeds)** e **`reserve` (10 seeds)** permanecem intactas e seladas até sua aprovação explícita após a análise dos dados para iniciar o **Gate G4**.

---

## 5. Índice de Artefatos e Figuras

- **Figuras IEEE/SBRC:**
  - `docs/asgard_architecture_ieee.png` (e `.svg`, `.pdf`)
  - `docs/asgard_conflicts_scope_ieee.png` (e `.svg`, `.pdf`)
  - `docs/asgard_architecture_flowchart.html`
- **Relatórios e Sumários JSON:**
  - `models/g3_offline_report.json`
  - `models/tasam/tasam_round1.json`
  - `models/tasam/tasam_round2.json`
  - `models/g3_calibration.json`
  - `runs/g0_benchmark/g0_benchmark_summary.json`
  - `runs/g1_validation/g1_validation_summary.json`
  - `runs/g2_validation/g2_validation_summary.json`
  - `runs/g3_pilot/g3_pilot_summary.json`
  - `runs/g3_pilot_v3/g3_pilot_summary.json`
