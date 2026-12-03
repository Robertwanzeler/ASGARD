# Relatório Técnico e Experimental Completo — ASGARD (Gates G0 → G3)

> **Status de Rigor e Vazamento de Dados:** Todos os resultados abaixo foram coletados estritamente sobre as partições `reserve` (apenas G0), `train` (`20` seeds) e `val` (`10` seeds, sendo `val[:5]` no piloto G3). As partições **`test` (`30` seeds)** e **`reserve` (`10` seeds, fora do G0)** permanecem seladas e não foram lidas por nenhum modelo ou script de calibração até decisão explícita para o **Gate G4**.

---

## 1. Sumário Executivo e Status dos Gates

O projeto **ASGARD (Anticipatory Shadow-Gated O-RAN Conflict Mitigation)** foi refatorado, implementado e auditado sobre o simulador **ns-3.42 / mmWave-LENA** para submissão científica ao SBRC, operando com infraestrutura **AMD Ryzen 7 9700X (8C/16T)**, **32 GB DDR5** e **NVIDIA RTX 5060 Ti (CUDA 13.2)** com paralelismo de até `S = 6` instâncias isoladas.

| Gate | Escopo Principal | Status | Evidência Central |
| --- | --- | --- | --- |
| **G0** | Saneamento, tempo simulado (`t_sim_ms`), partições SHA-256, CRN, `--pedestrians=0`, benchmark `S=1/4/6` | **Concluído** | `all_ok = true`, CRN e determinismo 4× validados em `runs/g0_benchmark/g0_benchmark_summary.json` |
| **G1** | 3 xApps, `ControlLedger` + CMF fiel (`DCD`/`ICD`/`PMon+ImCD`), rotulador de verdade offline, braços `B0`/`B1`/`B3` | **Concluído** | `12/12` OK, determinismo 3× em `B3`, 3 tipos de conflito capturados em `runs/g1_validation/g1_validation_summary.json` |
| **G2** | `CellSleep=1` físico no MAC DL+UL, coletas em `train` (`20` seeds) e `val` (`3` seeds), treino `ARMD` + `Shadow M=5`, `Fail-Closed Gate`, braço `A4` | **Concluído** | ARMD AUROC=`0.978`, Shadow AUROC=`0.9416`, `A4` SLA=`1.0` (`30.8%` econ.) em `runs/g2_validation/g2_validation_summary.json` |
| **G3** | 7 candidatos, `TA-SAM PPO` (grid offline + 2 rodadas reais `40/40 OK`), seleção de checkpoint único (`round2`), piloto `5 seeds × 7 braços` (`A1`/`A2`/`A3`/`A4`/`B0`/`B1`/`B3`) | **Concluído** | `37/37` OK, `A3` determinismo 3× OK, `21/21` `pytest` OK em `runs/g3_pilot/g3_pilot_summary.json` |
| **G4** | Congelamento final e campanha de avaliação única em `test` (`30` seeds) + `reserve` (`10` seeds) | **Aguardando aprovação** | Ver achados científicos na Seção 9 antes de congelar |

---

## 2. Arquitetura e Inventário do Que Foi Implementado

### 2.1 Visão Arquitetural

```mermaid
flowchart TD
    NS3["ns-3.42 + mmWave-LENA (1 LTE + 3 DUs mmWave)"] -->|"1 s simulado (perfStream)"| GW["Gateway Síncrono (t_sim_ms, Unix Socket)"]
    GW -->|"B0 estático"| BASE["Baselines Diretos (B0 / B1 LWW / B3 SLA-first)"]
    GW --> XAPPS["3 xApps Caixas-Pretas (Slicer, EnergySaver, SLAGuard)"]
    GW --> ARMD["ARMD GraphSAGE (janela 60 s / passo 10 s, τ=0,6)"]
    XAPPS -->|"LWW (B1)"| BASE
    XAPPS -->|"E2ControlMessage (TTL 5 s)"| CMF["ControlLedger (4 Tabelas SDL) + CMF (DCD, ICD, PMon+ImCD)"]
    ARMD -->|"Grupos dinâmicos ARMD_KPI"| CMF
    CMF -->|"B3 SLA-first"| BASE
    CMF -->|"Propostas + resolved"| CANDS["Gerador Determinístico de 7 Candidatos"]
    CANDS --> SHADOW["Shadow Predictor (M=5 MLPs em CPU, μ e σ)"]
    SHADOW -->|"A1 / A3 / A4"| GATE["Fail-Closed Gate (risco SLA μ±zσ, NaN, timeout)"]
    GATE --> ARB["Árbitro TA-SAM PPO (A1–A3) ou Regra argmin (A4)"]
    SHADOW -->|"A2 (sem Gate)"| ARB
    ARB --> ACT["Quantização Convexa & Atuação Física por DU"]
    BASE --> ACT
    ACT -->|"Retorno síncrono t_sim_ms + 1000 ms"| NS3
    NS3 -->|"Logs 1 s + JSONL"| AUDIT["Rotulador Offline de Verdade & manifest.json"]
```

Visualização interativa em navegador: `docs/asgard_architecture_flowchart.html`.

### 2.2 Inventário Completo de Arquivos Criados / Modificados

| Camada | Arquivo | Função Implementada |
| --- | --- | --- |
| **Simulador C++ (`ns-3.42`)** | `ns-O-RAN-flexric/mmwave-LENA-oran/scratch/Energy_saving_with_cell_utilization_scenario.cc` | Cenário 1 LTE + 3 DUs mmWave (`2,3,4`), `vehicles=0`, `--pedestrians=0`, 3 câmeras + 12 sensores, perfis `120s`/`300s`/`600s`, telemetria 1 s e ponte Unix socket em `t_sim_ms` |
| **MAC / PHY `mmWave`** | `mmwave-flex-tti-mac-scheduler.{h,cc}`, `mmwave-enb-net-device.cc` | Implementação física real de `CellSleep=1` (muting completo do escalonador MAC DL+UL por DU), além de controle de `TxPower`, `PRBAllocation` e `DLSymbols` restrito a limites físicos de hardware |
| **Configurações e Seeds** | `config/asgard_scenario.json`, `config/asgard_seeds.json`, `config/asgard_truth_interactions.json`, `config/cmf_parameter_groups_{complete,incomplete}.json` | Contrato de topologia, SLAs, limites físicos de DU, slots paralelos `S=6`, partições SHA-256 disjuntas e matrizes de grupos CMF `complete` vs. `incomplete` |
| **xApps & CMF** | `src/asgard_xapps.py`, `src/asgard_cmf.py`, `src/asgard_truth_labeler.py` | `xApp-Slicer`, `xApp-EnergySaver`, `xApp-SLAGuard`; 4 tabelas SDL do CMF + `DCD`/`ICD`/`PMon+ImCD`; rotulador independente pós-coleta (`direct`/`indirect`/`implicit`) |
| **Inteligência & Segurança** | `src/asgard_armd.py`, `src/asgard_shadow.py`, `src/asgard_gate.py`, `src/asgard_candidates.py`, `src/asgard_tasam.py`, `src/asgard_tasam_env.py` | `ARMDGraphSAGE` (9 nós, 20 arestas), ensemble `Shadow` (`M=5` MLPs), `FailClosedGate`, gerador de 7 slots, `TASAMPolicy` + `convex_quantize` + PPO e ambiente surrogate `TorchShadow` |
| **Gateway & Rastreabilidade** | `src/asgard_gateway.py`, `src/asgard_manifest.py` | Motor síncrono unificado para os 7 braços (`B0`, `B1`, `B3`, `A1`, `A2`, `A3`, `A4`) e `G2_INTERVENTION`; geração obrigatória de `manifest.json` com hashes SHA-256 |
| **Scripts de Campanha & Treino** | `scripts/generate_asgard_seeds.py`, `benchmark_asgard_g0.py`, `run_asgard_arm.py`, `validate_asgard_g1.py`, `collect_asgard_g2_train.py`, `train_eval_asgard_g2.py`, `validate_asgard_g2.py`, `train_tasam.py`, `run_tasam_rounds.py`, `select_tasam_checkpoint.py`, `run_asgard_g3_pilot.py` | Pipeline completo determinístico e paralelizável (`S=6`) de G0 até o piloto G3 |
| **Testes Unitários** | `tests/test_asgard_g0.py`, `test_asgard_g1.py`, `test_asgard_g2.py`, `test_asgard_g3.py` | Verificação automatizada de partições, CMF, ARMD, Shadow, Gate, candidatos, quantização convexa e PPO |
| **Modelos Congelados (até G3)** | `models/armd_graphsage.pt`, `models/shadow_predictor.pt`, `models/tasam_selected.pt` | Checkpoints binários rastreados por SHA-256 nos manifestos de execução |

---

## 3. Protocolo Experimental e Princípios de Rigor

Conforme `config/asgard_scenario.json` e `config/asgard_seeds.json`:
- **Topologia e Tráfego:** 1 âncora LTE (`cell 1`) + 3 DUs mmWave (`cells 2, 3, 4`), `3` câmeras 4K em downlink (`IMSIs 1..3`) e `12` sensores periódicos em uplink (`IMSIs 4..15`), `vehicle_ue_count = 0`, `default_pedestrians = 0`.
- **Critérios de SLA e Limites de Hardware na DU:**
  - Câmeras 4K: vazão mínima `25.0 Mbps` e latência `P95 <= 100.0 ms` por janela de `1 s`.
  - Sensores mMTC: razão de entrega mínima `0.95`.
  - Limites físicos na DU (globais a todos os braços): `TxPower ∈ [25, 100]%` (passo `5%`) e `PRBAllocation ∈ [10, 100]%`.
- **Amostragem e Relógio:** `energy_sample_period_ms = 1000` e `perf_stream_period_ms = 1000`; decisão síncrona em `t_sim_ms`, com tempo de parede de inferência registrado à parte em `inference_wall_ms.csv`.
- **Perfil de Carga Usado em G2/G3 (`asgard_3phase_120s`, aprovado após G0/G1):**
  - Aquecimento: `0–18 s` (descartado nas métricas); Fase A (baixa): `18–52 s`; Fase B (alta/rajadas): `52–86 s`; Fase C (recuperação): `86–120 s` (`102` janelas pós-warmup por execução; `360` célula-janelas totais). *(Os perfis `300 s` e `600 s` também estão parametrizados no JSON.)*
- **Partições Disjuntas por Hash SHA-256 (`salt: ASGARD-SBRC-2026-SEED-PARTITIONS-V1`, `partition_sha256: 8e0f6001...`):**
  - Seeds aposentadas: `[1, 42, 43, 45, 46, 47]`.
  - `train` (`20`), `val` (`10`), `test` (`30`), `reserve` (`10`).
- **Infraestrutura Paralela (`S = 6` slots isolados):** portas E2 exclusivas por slot (`36421..36471`, `36422..36472`, `38470..38970`); treino offline em `CUDA` (RTX 5060 Ti) e inferência paralela em CPU 1-thread (`torch.set_num_threads(1)`).

---

## 4. Resultados do Gate G0 — Saneamento, CRN e Escalabilidade

Dados extraídos de `runs/g0_benchmark/g0_benchmark_summary.json` (`bench_sim_time_s = 30`, perfil `asgard_3phase_bench_30s`, mais âncora empírica de `60 s`):

- **Âncora empírica de `60 s` (`seed 208236`):** `wall_time_sec = 826.6523 s`, `rtf = 0.0726`, `peak_rss_mib = 110.23 MiB`, `status = OK`.
- **CRN e Determinismo (`check_a_crn_determinism`):**
  - `distinct_seeds_ok = true`: 3 seeds distintas (`208236`, `303933`, `394705`) produziram `perf_sha256` distintos (`bb22dc0d...`, `f5e366ce...`, `87b934c4...`).
  - `determinism_4x_across_slots_and_solo_ok = true`: `seed 208236` executada 4× (solo em `slot-0` e em paralelo em outros slots) gerou hash idêntico `bb22dc0d323699cc436c7b2b4b95e4c83601bfda9b6842a044cdfaea1ed0e82b`.

| Concorrência (`30 s`) | `batch_wall_sec` | `mean_t_run_sec` | `mean_rtf` | `peak_aggregate_rss_mib` | `all_ok` | Projeção 1 lote `300 s` / `600 s` |
| --- | ---: | ---: | ---: | ---: | --- | --- |
| **`S = 1`** | `421.128 s` | `420.877 s` | `0.0713` | `110.63 MiB` | `true` | `70.2 min` / `140.4 min` |
| **`S = 4`** | `540.409 s` | `535.842 s` | `0.0560` | `434.28 MiB` | `true` | `90.1 min` / `180.1 min` |
| **`S = 6`** | `619.845 s` | `615.756 s` | `0.0487` | `654.74 MiB` | `true` | `103.3 min` / `206.6 min` |

- **Avaliação `--pedestrians` (`ped=0` vs. `ped=8` em `seed 208236`, `30 s`):**
  - Com `ped=8`: `status = OK`, `has_ns_assert = false` (`stable_no_assert = true`), `total_handovers = 4`, `ping_pong_handovers = 3`, porém **`wall_time_sec` subiu de `420.877 s` para `787.469 s` (`wall_overhead_pct = +87.1%`)**. Como excede o limiar de `+15%`, manteve-se `--pedestrians=0` (`recommended_keep_disabled = true`).

---

## 5. Resultados do Gate G1 — Baselines, CMF Fiel e Rotulador de Verdade

Dados extraídos de `runs/g1_validation/g1_validation_summary.json` (`sim_time_s = 30`, `val_seeds = [19762, 190373, 689991]`):

- **Integridade e Determinismo:**
  - `all_12_ok = true` (`12/12` execuções em `B0`, `B1`, `B3 incomplete`, `B3 complete` e réplicas de determinismo).
  - `b3_determinism_3x.ok = true` (`perf_ok`, `ledger_ok`, `events_ok`, `truth_ok = true` idênticos nas 3 execuções de `B3` na `seed 19762`).
- **Rotulador Offline de Verdade (`aggregate_truth_counts` no conjunto validado):**
  - `direct = 189`, `indirect = 424`, `implicit = 176` (`all_three_conflict_types_observed = true`).
- **Comparação CMF (`incomplete` vs. `complete`, `seed 19762`, `30 s`):**

| Configuração CMF | Conflito `direct` (P / R / F1 / TP / FP / FN) | Conflito `indirect` (P / R / F1 / TP / FP / FN) | Conflito `implicit` (TP / FN) |
| --- | --- | --- | --- |
| **`B3` Incomplete** (`seed 19762`) | `1.000 / 0.9688 / 0.9841` (`31 / 0 / 1`) | `1.000 / 0.5079 / 0.6737` (`32 / 0 / 31`) | `0 / 25` |
| **`B3` Incomplete** (`seed 689991`) | `1.000 / 0.9643 / 0.9818` (`27 / 0 / 1`) | `1.000 / 0.3733 / 0.5437` (`28 / 0 / 47`) | `0 / 31` |
| **`B3` Incomplete** (`seed 190373`) | `1.000 / 0.9643 / 0.9818` (`27 / 0 / 1`) | `1.000 / 0.4242 / 0.5957` (`28 / 0 / 38`) | `0 / 36` |
| **`B3` Complete** (`seed 19762`) | `1.000 / 1.000 / 1.000` (`13 / 0 / 0`) | `0.3621 / 1.000 / 0.5316` (`21 / 37 / 0`) | `0 / 23` |

---

## 6. Resultados do Gate G2 — Descoberta ARMD, Shadow Predictor, Gate e Braço A4

### 6.1 Coletas Empíricas (`train` e `val`, `120 s`)
- **Dataset de treino (`runs/g2_train_interventions/g2_train_summary.json`):** `20/20` seeds `train` sob `G2_INTERVENTION` com `all_ok = true`; gerou `g2_train_dataset.npz` com **`6.120` transições pós-warmup**, `429` passos de `CellSleep` e **`1.405` violações de SLA**.
- **Dataset de validação/calibração (`runs/g2_val_calibration/g2_val_summary.json`):** `9/9` execuções em `val[0..2]` (`B0`, `B1`, `G2_INTERVENTION`) com `all_ok = true`; gerou `g2_val_dataset.npz` com **`2.754` transições pós-warmup**, `148` passos de `CellSleep` e **`474` violações de SLA**.

### 6.2 Desempenho do ARMD (`ARMDGraphSAGE` em CUDA vs. Baselines)

Dados de `models/g2_training_report.json` (`3.060` janelas de treino, `108` janelas ativas de validação, `τ = 0.6`, `best_es_bce = 0.0002`):

| Método | Edge Active Precision | Edge Active Recall | Edge Active F1 | Edge Active AUROC | Edge w/ Null F1 / AUROC | Pair Discovery Recall / F1 | Omitted Cross-Group Recall |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **`ARMD_GraphSAGE` (`τ=0.6`)** | **`0.9569`** | **`0.9926`** | **`0.9744`** | **`0.9780`** | `0.6654 / 0.7398` | **`0.8222 / 0.9024`** | **`0.8519`** |
| `Pearson` (`0.3`) | `0.9509` | `0.6105` | `0.7436` | `0.8294` | `0.7436 / 0.9726` | `0.3620 / 0.5316` | `0.3580` |
| `Granger` (`0.95`) | `0.9207` | `0.4187` | `0.5756` | `0.7638` | `0.5756 / 0.9620` | `0.3157 / 0.4799` | `0.2932` |
| `Random` (`0.5`) | `0.8172` | `0.4943` | `0.6160` | `0.5313` | `0.4421 / 0.4983` | `0.5685 / 0.7249` | `0.5833` |
| `Manual_Incomplete` | — | — | — | — | — | `0.4000 / 0.5714` | `0.0000` |
| `Manual_Complete` | — | — | — | — | — | `1.0000 / 1.0000` | `1.0000` |

### 6.3 Desempenho do Shadow Predictor (`M=5` MLPs) e Calibração de `z_margin`

- **Regressão em `val` (`2.754` transições, `e_ref_j = 952.125`, `val_batch_wall_ms = 3.464 ms`):**
  - `cam_thr_mbps`: MAE = `2.2119 Mbps`, RMSE = `4.5486 Mbps`
  - `cam_p95_ms`: MAE = `9.9741 ms`, RMSE = `88.4212 ms`
  - `sensor_delivery_ratio`: MAE = `0.0459`, RMSE = `0.0995`
  - `cell_energy_j`: MAE = `28.4968 J`, RMSE = `45.8642 J`
  - **AUROC de detecção de violação de SLA:** **`0.9416`**

- **Varredura de `z_margin` em `val` (`474` violações reais):**

| `z_margin` | TP Prevented | FP False Vetoes | FN Missed | TN Admitted | Recall | Precision | False Veto Rate | F1 | Batch Wall (ms) |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **`0.0` (escolhido)** | `411` | `469` | `63` | `1811` | `0.8671` | **`0.4670`** | **`0.2057`** | **`0.6071`** | `2.806` |
| `0.25` | `416` | `518` | `58` | `1762` | `0.8776` | `0.4454` | `0.2272` | `0.5909` | `2.765` |
| `0.50` | `433` | `598` | `41` | `1682` | `0.9135` | `0.4200` | `0.2623` | `0.5754` | `2.736` |
| `0.75` | `447` | `662` | `27` | `1618` | `0.9430` | `0.4031` | `0.2904` | `0.5648` | `2.736` |
| `1.00` | `449` | `695` | `25` | `1585` | `0.9473` | `0.3925` | `0.3048` | `0.5550` | `2.808` |
| `1.50` | `456` | `758` | `18` | `1522` | `0.9620` | `0.3756` | `0.3325` | `0.5403` | `2.771` |
| `2.00` | `464` | `797` | `10` | `1483` | `0.9789` | `0.3680` | `0.3496` | `0.5349` | `2.742` |

### 6.4 Validação do Braço `A4` em `val[0..2]` (`120 s`)

Dados de `runs/g2_validation/g2_validation_summary.json`:
- `all_ok = true`, `a4_determinism_3x.ok = true` (`perf_ok`, `ledger_ok`, `events_ok`, `gate_ok = true`).
- Agregado `A4` (`val[0..2]`): `mean_sla_met_rate = 1.0`, `mean_energy_savings_pct = 30.8%`, `max_inference_wall_p95_ms = 10.6251 ms`.
- Fallback `Fail-Closed` pós-passo: `197/197` OK na `seed 19762`, `105/105` na `seed 190373`, `261/261` na `seed 689991` (`100%` seguros após fallback).

---

## 7. Resultados do Gate G3 — Árbitro TA-SAM PPO e Piloto de 7 Braços

### 7.1 Grid Offline no Surrogate (`300 iters` CUDA)

Dados de `models/g3_offline_report.json`:

| Política / Config em `val` (surrogate) | `energy_over_eref` | `violation_hinge` | `violation_hard_rate` | `false_veto_rate` | `veto_rate` | `J_ref_reward` |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `keep_current` | `0.9984` | `0.1307` | `0.2317` | `0.0000` | `0.0000` | `-2.30547` |
| `a4_rule` | `1.0245` | `0.1092` | `0.1688` | `0.0000` | `0.1688` | `-2.11612` |
| **`TA-SAM (λ_S=5,0; λ_F=0,5)` — `c0_offline`** | **`0.9671`** | **`0.1007`** | `0.1892` | `0.0011` | `0.0770` | **`-1.97535`** |
| `TA-SAM (λ_S=10,0; λ_F=0,5)` | `0.9696` | `0.1007` | `0.1877` | `0.0007` | `0.0777` | `-1.97737` |
| `TA-SAM (λ_S=10,0; λ_F=1,0)` | `0.9699` | `0.1010` | `0.1885` | `0.0018` | `0.0882` | `-1.98154` |
| `TA-SAM (λ_S=5,0; λ_F=1,0)` | `0.9547` | `0.1050` | `0.1899` | `0.0000` | `0.0000` | `-2.00438` |
| `TA-SAM (λ_S=20,0; λ_F=1,0)` | `0.9799` | `0.1086` | `0.2012` | `0.0054` | `0.1260` | `-2.07136` |
| `TA-SAM (λ_S=20,0; λ_F=0,5)` | `1.0410` | `0.1176` | `0.2150` | `0.0142` | `0.2168` | `-2.23153` |

### 7.2 Duas Rodadas Reais de Refinamento PPO em `train` (`40/40 OK`)

Dados de `models/tasam/tasam_round1.json` e `models/tasam/tasam_round2.json` (`20` seeds `train` por rodada):

| Rodada | Transições (`n`) | `mean_energy_over_eref` | `mean_violation_hinge` | `mean_false_veto` | `mean_reward` | Entropia PPO | Checkpoint SHA-256 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| **Round 1** | `2.118` | `0.9294` | `0.0` | `0.00142` | `-0.93016` | `1.0812` | `00f70eac...` |
| **Round 2** | `2.084` | `0.9337` | `0.0` | `0.00048` | `-0.93392` | `0.9846` | `2b28cfea...` |

### 7.3 Seleção de 1 Checkpoint Único em `val[0..1]` (`seeds 19762, 190373`)

Dados de `models/g3_calibration.json`:

| Candidato | Cam SLA Met | Sensor Delivery | Economia vs. `B0` | Veto TA-SAM | `J_real` médio | Max P95 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `c0_offline` | `1.0000` | `0.9998` | `22.35%` | `0.5637` | `-1.50218` | `31.101` |
| `round1` | `1.0000` | `0.9998` | `23.15%` | `0.6111` | `-1.53990` | `31.101` |
| **`round2` (Selecionado)** | **`1.0000`** | **`0.9998`** | **`25.50%`** | **`0.5375`** | **`-1.43822`** | `31.101` |

Checkpoint congelado em `models/tasam_selected.pt` (`sha256: 2b28cfea82aff9bcd46c5c414ee03537112de28d6a086ccce2deb5cbe8851fc6`).

### 7.4 Piloto Completo `5 seeds × 7 braços` em `val[:5]` (`120 s` pós-warmup)

Dados extraídos de `runs/g3_pilot/g3_pilot_summary.json` (`37` execuções, `all_ok = true`, `a3_determinism_3x.ok = true`):

#### A) Agregado Global nas 5 Seeds (`19762, 190373, 689991, 527211, 825630`)

| Braço | Cam SLA Met | Sensor Delivery | Energia Pós-Warmup (J) | Economia vs. `B0` | Max P95 (ms) | Inf. Wall P95 (ms) | Veto TA-SAM | Gate Block Rate | Passos em Fallback |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **`B0`** | `1.0000` | `0.9998` | `354,029.18` | `0.00%` | `31.101` | `0.2051` | — | — | — |
| **`B1`** | `0.6216` | `0.9124` | `257,146.11` | `27.36%` | `2000.0` | `0.4198` | — | — | — |
| **`B3`** | `0.8059` | `0.9462` | `278,213.79` | `21.41%` | `2000.0` | `0.7624` | — | — | — |
| **`A1`** (sem ARMD) | `1.0000` | `0.9998` | `270,930.46` | `23.49%` | `31.101` | `4.7062` | `0.5470` | `0.7849` | `180.0` |
| **`A2`** (sem Gate) | `1.0000` | `0.9998` | `259,787.05` | `26.59%` | `31.101` | `13.7626` | `0.1811` | `0.0000` | `0.0` |
| **`A3`** (ASGARD) | `1.0000` | `0.9998` | `270,930.46` | `23.49%` | `31.101` | `12.2526` | `0.5470` | `0.7849` | `180.0` |
| **`A4`** (Regra Shadow) | `1.0000` | `0.9998` | `249,480.68` | **`29.52%`** | `31.101` | `10.6251` | — | `0.7898` | `208.2` |

#### B) Generalização: `val[0..2]` (já usadas em calibração/seleção) vs. `val[3..4]` (seeds frescas `527211, 825630`)

| Braço | `val[0..2]` SLA | `val[0..2]` Sensor | `val[0..2]` Econ. | `val[3..4]` Frescas SLA | `val[3..4]` Frescas Sensor | `val[3..4]` Frescas Econ. | `val[3..4]` Max P95 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `B0` | `1.0000` | `0.9998` | `0.00%` | `1.0000` | `0.9998` | `0.00%` | `30.838` |
| `B1` | `0.6471` | `0.9117` | `27.27%` | `0.5834` | `0.9133` | `27.49%` | `2000.0` |
| `B3` | `0.7941` | `0.9465` | `21.41%` | `0.8235` | `0.9457` | `21.40%` | `932.108` |
| `A1` | `1.0000` | `0.9998` | `24.29%` | `1.0000` | `0.9998` | `22.29%` | `30.838` |
| `A2` | `1.0000` | `0.9998` | `26.59%` | `1.0000` | `0.9998` | `26.59%` | `30.838` |
| `A3` | `1.0000` | `0.9998` | `24.29%` | `1.0000` | `0.9998` | `22.29%` | `30.838` |
| `A4` | `1.0000` | `0.9998` | `30.80%` | `1.0000` | `0.9998` | `27.61%` | `30.838` |

#### C) Métricas Detalhadas de Conflitos do CMF em `B3` (`5` seeds em `val[:5]`)

| Seed | `B3` Cam SLA | `B3` Econ. | `direct` F1 (TP/FP/FN) | `indirect` F1 (TP/FP/FN) | `implicit` F1 (TP/FP/FN) |
| --- | ---: | ---: | --- | --- | --- |
| `19762` | `0.8333` | `22.66%` | `0.9298` (`106/0/16`) | `0.5912` (`107/0/148`) | `0.3971` (`27/1/81`) |
| `190373` | `0.7941` | `20.44%` | `0.8947` (`102/0/24`) | `0.5351` (`103/0/179`) | `0.3949` (`31/4/91`) |
| `689991` | `0.7549` | `21.13%` | `0.8869` (`98/0/25`) | `0.5706` (`101/0/152`) | `0.3613` (`28/9/90`) |
| `527211` | `0.7843` | `23.02%` | `0.8837` (`95/0/25`) | `0.5591` (`97/0/153`) | `0.4028` (`29/6/80`) |
| `825630` | `0.8627` | `19.78%` | `0.8980` (`110/0/25`) | `0.5812` (`111/0/160`) | `0.3922` (`30/2/91`) |

#### D) Segurança do Fallback Gate e Determinismo 3× em `A3`
- Em todas as execuções de `A1`, `A3` e `A4` em `runs/g3_pilot/g3_pilot_summary.json`, `blocked_fault = 0` e `blocked_timeout = 0`, e `fallback_next_step_sla_ok == fallback_next_step_sla_total` (`100%` dos passos imediatamente após fallback mantiveram SLA atendido).
- `a3_determinism_3x` (`seed 19762`, comparando `round2_seed19762`, `A3_det_rep0` e `A3_det_rep1`): todos os 5 hashes idênticos (`perf_sha256 = 918c0a18...`, `ledger_sha256 = fee9191e...`, `events_sha256 = dae53651...`, `gate_sha256 = 4601d6b7...`, `tasam_sha256 = 73884584...`).

---

## 8. Verificação de Testes Automatizados

Executado após a última edição de código:
```bash
pytest -q tests/test_asgard_g0.py tests/test_asgard_g1.py tests/test_asgard_g2.py tests/test_asgard_g3.py
```
- **Resultado:** **`21 passed in 0.83s`** (`0` falhas, `0` skips).

---

## 9. Análise Crítica, Limitações e Decisões Antes do Gate G4

1. **Degenerescência `A1 ≡ A3` na RAN (`270.930,46 J` e `23,49%` exatamente idênticos em todas as 5 seeds):**
   - O `ARMD` funciona no plano de descoberta (`events_sha256` e `cmf_metrics.indirect` diferem entre `A1` e `A3`), porém o `Fail-Closed Gate` bloqueia `78.49%` dos candidatos por passo e o candidato `cmf_resolved` alterado pelo `ARMD` não muda a decisão final tomada após o filtro do Gate + TA-SAM.
   - Além disso, nos braços com `ARMD` ativo (`A2`, `A3`, `A4`), há ~`111–177` falsos positivos em `cmf_metrics.indirect` (consistente com `edge_with_null_windows precision = 0.5004` já medida no G2).
2. **Regra simples `A4` supera o RL `A3` em economia com o mesmo SLA `1.0` (`29.52%` vs. `23.49%`):**
   - Mesmo após o `Fail-Closed Gate` admitir candidatos previstos como seguros, o árbitro `TA-SAM PPO` (`round2`) veta **`54.7%`** das janelas, regredindo para `last_safe`/`keep_current` e perdendo economia legítima que `A4` captura (`30.80%` em `val[0..2]` e `27.61%` em `val[3..4]`).
3. **Dupla retenção conservadora (`Gate` + `veto`) exposta por `A2` (`26.59%`, veto `18.11%`, SLA `1.0`):**
   - Sem o `Gate` (`A2`), o próprio `TA-SAM PPO` reduz o veto de `54.7%` para `18.11%`, mantendo `cam_sla_met_rate = 1.0` e `max_cam_p95_ms = 31.101 ms` nas 5 seeds, economizando `+3.10` pontos percentuais acima de `A3`.

### Opções para Próximo Passo
- **Opção A (Congelar agora → Gate G4):** Abrir as `30` seeds `test` + `10` seeds `reserve` no estado atual, reportando honestamente os resultados acima.
- **Opção B (Refinar antes de congelar — apenas em `train`/`val`):** Ajustar em `train`/`val` o desacoplamento/penalidade de veto no `TA-SAM` e a diferenciação de `ARMD` entre `A1` e `A3` antes de abrir `test`.
