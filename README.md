# ASGARD — Anticipatory Shadow-Gated O-RAN Conflict Mitigation

![CI](https://github.com/Robertwanzeler/ASGARD/actions/workflows/ci.yml/badge.svg)
![Gates](https://img.shields.io/badge/Gates-G0--G3%20v3%20Conclu%C3%ADdos-brightgreen)
![Gate G4](https://img.shields.io/badge/Gate%20G4-test%2030%20seeds%20selado-blue)

## O que é o ASGARD

O **ASGARD (*Anticipatory Shadow-Gated O-RAN Conflict Mitigation*)** é um framework de mitigação preventiva e segura de conflitos entre múltiplas xApps no **Near-RT RIC** sobre simulação realista 5G mmWave no **ns-3.42** (`mmwave-LENA-oran`) integrado ao **FlexRIC 2.0.0**.

xApps concorrentes — controle de potência de transmissão (**ES-TxPower**), desligamento de células (**ES-CellSleep**) e fatiamento de recursos (**Slicer-PRB**) — operam em laço fechado sobre métricas compartilhadas de rádio e energia, gerando **conflitos diretos, indiretos e implícitos**. Enquanto arquiteturas reativas tradicionais (**CMF**) atuam apenas *após* detectar degradação de KPI, o ASGARD antecipa conflitos indiretos via **GNN (ARMDGraphSAGE)**, avalia candidatos em um **Shadow Ensemble** calibrado por incerteza e aplica um **Fail-Closed Gate** determinístico antes de qualquer atuação na RAN.

- **Relatório Técnico Completo (G0 → G3 v3):** [docs/asgard_relatorio_tecnico_v3.md](docs/asgard_relatorio_tecnico_v3.md)
- **Fluxograma Interativo da Arquitetura:** [docs/asgard_architecture_flowchart.html](docs/asgard_architecture_flowchart.html)

---

## Arquitetura e Escopo de Conflitos

![Arquitetura ASGARD](docs/asgard_architecture_ieee.png)

![Escopo de Conflitos O-RAN](docs/asgard_conflicts_scope_ieee.png)

### Camada 1 — Simulador ns-3.42 e Acoplamento Temporal Físico (`ns-O-RAN-flexric/`)

- **Cenário C++:** `ns-O-RAN-flexric/mmwave-LENA-oran/scratch/Energy_saving_with_cell_utilization_scenario.cc` + `config/asgard_scenario.json`
- **Topologia:** 1 célula LTE âncora (4G) + 7 células gNB mmWave 5G (`cell_id` 2..8, **3 setores/células** ativos no controle RIC), **21 UEs móveis** com tráfego misto eMBB/URLLC/IoT (`vehicles=0`), duração padrão **120 s** de tempo simulado e passo de decisão `delta_t_ms = 2000 ms` (**60 passos/episódio**).
- **Atuação Física de `CellSleep`:** corte real no escalonador MAC DL+UL (`mmwave-flex-tti-mac-scheduler.cc` e `mmwave-enb-net-device.cc`) com modelo de energia nativo por eNB.
- **Acoplamento Temporal Físico (v3):**
  - `sleepTransitionEnergyJ = 180.0 J` por transição para/de `CellSleep`
  - `sleepWakeDelayMs = 200 ms` de atraso de despertar da célula
  - `reconfigSwitchEnergyJ = 45.0 J` por reconfiguração de parâmetros
  - `pingPongPenaltyEnergyJ = 60.0 J` por oscilação de decisão em passos consecutivos (`ping_pong`)
- **Ponte Síncrona em Tempo Simulado:** comunicação por Unix socket controlada estritamente pelo relógio simulado (`t_sim_ms`), sem viés de tempo real; a latência de parede de inferência é registrada separadamente em `inference_wall_ms.csv`.
- **SLAs monitorados:** vazão mínima `thr >= 25.0 Mbps`, latência `p95 <= 100.0 ms`, entrega/sensibilidade `sens >= 0.95`.

### Camada 2 — xApps Heurísticas e CMF Fiel (`src/asgard_xapps.py`, `src/asgard_cmf.py`, `src/asgard_truth_labeler.py`)

- **3 xApps Base (Caixas-Pretas):** `es_txpower` (`tx_power_delta_db`), `es_cell_sleep` (`cell_sleep`) e `slicer_prb` (`slicer_prb_ratio`).
- **`ControlLedger` + `FaithfulCMF`:** implementação fiel ao `O-RAN_CMF_CM2023` com detectores `DCD` (conflito direto), `ICD` (conflito indireto) e `PMon + ImCD` (conflito implícito), suportando grupos de parâmetros completos (`config/cmf_parameter_groups_complete.json`) e incompletos (`config/cmf_parameter_groups_incomplete.json`).
- **Rotulador Offline Independente (`asgard_truth_labeler.py`):** gera rótulos de verdade pós-simulação para auditoria sem contaminação do loop online.

### Camada 3 — ARMD, Shadow Ensemble e Fail-Closed Gate (`src/asgard_armd.py`, `src/asgard_shadow.py`, `src/asgard_gate.py`)

- **`ARMDGraphSAGE` (`models/armd_graphsage.pt`):** GNN GraphSAGE treinada no grafo de dependências células × parâmetros × KPIs para prever conflitos indiretos (ICD) antes da atuação (`Edge AUROC = 0.978`, `F1 = 0.9744`, *recall* de grupos omitidos = `0.8519`).
- **`ShadowEnsemble` (`models/shadow_predictor.pt`):** ensemble de `M = 5` MLPs que estima para cada candidato `(estado, ação)` a probabilidade de violação de SLA (`SLA AUROC = 0.9416`, `z_margin = 0.0`) e energia esperada normalizada (`e_ref_j = 952.125 J`).
- **`FailClosedGate`:** filtro determinístico de segurança; bloqueia candidatos acima do limiar de risco calibrado e aciona *fallback* seguro **`keep_current`** caso nenhum candidato ativo seja aprovado (`gate_fallback_rate` contabilizada separadamente).

### Camada 4 — Espaço de Candidatos e Árbitros (`src/asgard_candidates.py`, `src/asgard_tasam.py`, `src/asgard_gateway.py`)

- **7 Slots Candidatos Discretos (`CAND_LABELS`):** com prioridade explícita para **`cmf_resolved` no slot 2** (antes de `only_*` e `merged_all_proposals`) e flag `is_cmf_resolved` computada antes da deduplicação.
- **Árbitro Principal (`A4` — `argmin` Shadow + Gate):** seleciona, dentre os candidatos aprovados pelo `FailClosedGate`, a ação de menor energia prevista no `ShadowEnsemble`.
- **Árbitro RL Sequencial (`A3` — `TA-SAM v3`, ablação):** política discreta **`Categorical(logits)`** sobre os 7 slots com máscara do Gate ativa no treino e na inferência (`SLOT_DIM = 21`, `CTX_DIM = 15` incluindo sinais ARMD/CMF e histórico temporal), otimizada com PPO + GAE (`gamma = 0.95`, `gae_lambda = 0.95`).

---

## Disciplina Experimental e Particionamento (`config/asgard_seeds.json`)

Partições disjuntas geradas por SHA-256 para **zero vazamento de dados (*zero data leakage*)**:

- **`train`:** `20` seeds (treino de ARMD, Shadow Ensemble e rodadas PPO do TA-SAM)
- **`val`:** `10` seeds (calibração G2, seleção de checkpoint e piloto G3)
- **`test`:** `30` seeds (**selado** até aprovação explícita do Gate G4)
- **`reserve`:** `10` seeds (**selado** pós-G0)

Toda execução gera `manifest.json` obrigatório com hashes SHA-256 de binário, configuração, checkpoints e traces, com determinismo exato sob *Common Random Numbers* (CRN).

---

## Resultados Verificados (Gates G0 → G3 v3)

- **Gate G0:** CRN validado entre seeds e determinismo exato `4×`.
- **Gate G1:** `12/12` execuções `OK` e determinismo exato `3×` em `B3`.
- **Gate G2:** `6.120` transições de treino / `2.754` de validação; `ARMDGraphSAGE` (`AUROC = 0.978`, `F1 = 0.9744`), `ShadowEnsemble` (`SLA AUROC = 0.9416`), validação `A4` com `SLA = 1.0` e `30,8%` de economia energética.
- **Gate G3 v3 — Piloto (`val[:5]`, 7 braços × 5 seeds + 2 réplicas = `37/37 OK`, determinismo `3× OK`):**

| Braço | SLA Met | Sensor Delivery | Energia Pós-Warmup (J) | Economia vs B0 | Latência p95 máx (ms) | `switch_rate` | `ping_pong_rate` | Wall p95 (ms) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **B0** (Baseline) | 1,0000 | 0,9998 | 354.029,18 | 0,00% | 31,101 | 0,00% | 0,00% | 0,2311 |
| **B1** (xApps livres) | 0,6059 | 0,9117 | 277.865,54 | +21,51% | 2000,0 | 92,88% | 27,06% | 0,4165 |
| **B3** (CMF reativo) | 0,7863 | 0,9444 | 294.340,40 | +16,85% | 2000,0 | 87,91% | 18,89% | 0,7630 |
| **A1** (sem ARMD + TA-SAM v3) | 1,0000 | 0,9998 | 354.056,18 | -0,01% | 31,101 | 0,20% | 0,00% | 4,7197 |
| **A2** (CMF+ARMD+Gate) | 1,0000 | 0,9998 | 354.029,18 | 0,00% | 31,101 | 0,00% | 0,00% | 8,8353 |
| **A3** (ASGARD + TA-SAM v3) | 1,0000 | 0,9998 | 354.056,18 | -0,01% | 31,101 | 0,20% | 0,00% | 8,9996 |
| **A4** (**ASGARD + `argmin` Shadow+Gate**) | **1,0000** | **0,9998** | **248.339,42** | **+29,84%** | **31,101** | **3,59%** | **0,13%** | **11,3906** |

- **Veredito Estatístico `A3` vs `A4` (*Bootstrap* IC 95%):** `delta_energy_savings_pct = -29,842% [-32,616%, -27,026%]`, `decision_recommendation = adopt_A4_argmin_primary_A3_ablation`. No ns-3 real, o `FailClosedGate` já filtra `78,06%` das propostas arriscadas, permitindo ao **`A4`** entregar **`+29,84%` de economia líquida** com **`100%` de SLA**, **`3,59%` de trocas** e **`0,13%` de *ping-pong***.

---

## Estrutura do Repositório

| Diretório | Conteúdo |
| :--- | :--- |
| `src/` | Gateway ASGARD, xApps, `ControlLedger`/`FaithfulCMF`, rotulador de verdade, `ARMDGraphSAGE`, `ShadowEnsemble`, `FailClosedGate`, gerador de candidatos e `TA-SAM v3` |
| `scripts/` | Benchmarks G0, validação G1/G2, coleta de dados, treino offline/online PPO, seleção de checkpoints, piloto G3 (`run_asgard_g3_pilot.py`) e monitor ao vivo (`watch_asgard_v3.py`) |
| `config/` | Configuração do cenário (`asgard_scenario.json`), partições SHA-256 (`asgard_seeds.json`), grupos de parâmetros CMF e interação de verdade |
| `models/` | Checkpoints congelados (`armd_graphsage.pt`, `shadow_predictor.pt`, `tasam/*`) e relatórios de treino/calibração (`g2_training_report.json`, `g3_offline_report.json`, `g3_calibration.json`) |
| `tests/` | Suítes `pytest` dos Gates G0–G3 (`test_asgard_g0.py` .. `test_asgard_g3.py`) |
| `docs/` | Relatório técnico (`asgard_relatorio_tecnico_v3.md`), figuras IEEE (`.png`, `.svg`, `.pdf`) e fluxograma HTML |
| `ns-O-RAN-flexric/` | Simulador ns-3.42 O-RAN instrumentado (`mmwave-LENA-oran`, `nr`, `oran-interface`, `e2sim`) |
| `flexric/` | FlexRIC 2.0.0 + xApps em C |

---

## Começo Rápido e Verificação

```bash
# 1. Validar toda a suíte de testes unitários dos Gates G0–G3 (21 passed)
pytest -q tests/test_asgard_g0.py tests/test_asgard_g1.py tests/test_asgard_g2.py tests/test_asgard_g3.py

# 2. Acompanhar simulações do piloto G3 v3 em tempo real
python3 scripts/watch_asgard_v3.py

# 3. Executar o piloto Gate G3 v3 (7 braços x 5 seeds val + 2 réplicas de determinismo)
python3 scripts/run_asgard_g3_pilot.py --sim-time 120 --out-dir runs/g3_pilot_v3 --sel-dir runs/g3_selection_v3 --no-legacy-cache
```

---

## Licença e Origem

O stack de terceiros está incluído como diretórios comuns neste repositório:

- `ns-O-RAN-flexric/` — fork ns-3.42 O-RAN (`mmwave-LENA-oran`, `e2sim-kpmv3`, `contrib/oran-interface`, `src/nr`)
- `flexric/` — FlexRIC 2.0.0 (EURECOM) com xApps customizadas
- `ns3-base/` — não incluído (re-clonável com `git clone https://gitlab.com/nsnam/ns-3-dev.git ns3-base`)

Os créditos e licenças de cada componente permanecem nos repositórios originais (Orange-OpenSource, MinaYonan123, EURECOM/mosaic5g, nsnam). Uso acadêmico e de pesquisa; segurança conforme [SETUP_SECURITY.md](SETUP_SECURITY.md).
