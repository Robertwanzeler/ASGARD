# Relatório técnico da simulação GreenRAN — Campanha CMF (revisado em 2026-11-10)

**Cenário**: O-RAN Near-RT (rApp + xApps) sobre ns-3 mmWave LENA (3 DU). O GreenRAN usa uma classificação/resolução operacional inspirada no CMF de **Adamczyk & Kliks, IEEE Communications Magazine, dez/2023**, com diferenças metodológicas descritas neste relatório.
**Protocolo histórico**: 3 braços sequenciais × 600 s wall, seed 46, feeder de conflitos ativo, PDCP real obrigatório (E2, sem proxy).
**Config-verificação histórica**: `acceptance.valid = true` nos 3 braços; shutdown graceful (~608.5 s cada).

> **Status atual:** CMF foi removido do caminho de execução da simulação. Este
> documento e seus artefatos registram apenas a campanha histórica; a execução
> operacional atual usa ASGARD/TA-SAM em controle integral, sem CMF nem ARMD.

> **Escopo metodológico:** os rótulos `direct` e `indirect` deste cenário são
> uma classificação operacional local baseada no alvo da intent de energia e
> nos estados dos serviços. Não são resultados de DCD/ICD entre mensagens de
> controle independentes, nem demonstram conflitos entre xApps independentes.
> A definição geral das categorias no artigo é apresentada apenas como contexto.

---

## 1. Sumário executivo

**Resultados da campanha GreenRAN com feeder e classificador local (não DCD/ICD do artigo):**

| Braço (CR strategy) | Decisões | Vereditos do CR | SLA composto | P95 PDCP |
|---|---|---|---|---|
| `disabled` | 45 | 45 × allowed (CR passivo) | 99.31% | 1345.9 µs |
| `priority_energy` | 44 | 44 × allowed (conflito detectado e tolerado) | 99.22% | 1278.8 µs |
| `priority_service` | 43 | 29 × blocked + 14 × modified | 99.22% | 1276.9 µs |

Os resultados acima descrevem as decisões e métricas observadas. Eles não
demonstram que o CMF causou uma melhoria ou degradação de QoS. Este relatório
não usa o modelo energético como evidência de economia causada pelo CMF.

## 2. Cenário de rede

- **Simulador**: ns-3 mmWave LENA (módulo O-RAN do projeto), 3 DU/gNB, UEs com
  tráfego App1 (câmera), App2 (sensor MTC) e App3 (veicular); RU/mmWave com
  atuação de potência concedida via E2.
- **Curriculum de confronto**: `collection_event_alternator` no perfil
  `drl_article_conflict_forced_fast_v1` (tick 0.25 s wall) rotaciona o foco de
  coleta/confronto por ciclo entre `baseline_healthy`, `camera_overload`,
  `camera_overload_repeat`, `background_overload`, `mixed_overload`,
  `recovery_window` e `final_recovery`. A composição por braço foi equivalente
  (Fig. 1); contagens em §6.3.
- **Feeder de conflitos**: `scripts/cmf_conflict_intent_feeder.py`
  (`GREENRAN_CMF_CONFLICT_TEST=1`) escreveu intents sintéticas na campanha
  (`ACTION=POWER_DOWN`, `TARGET_DOMAIN=camera`) para exercitar a classificação
  operacional entre o alvo e os estados dos serviços. Isso é um fixture de
  teste, não uma mensagem de controle independente de xApp.
- **Sinal real**: KPIs PDCP reais por UE (latência/p95/loss/throughput) via
  FlexRIC/E2; `GREENRAN_REQUIRE_REAL_PDCP=1` e zero linhas proxy (critério de
  aceitação satisfeito nos 3 braços).
- **Restrição de isolamento**: somente o CMF decide (`cmf_mode=standalone`),
  ARMD em `off`, advisor TA-SAM desligado; `tasam_not_applied=true` confirmado.

### 2.1 Como os conflitos surgem e o que pode degradar

Nesta simulação, o feeder injeta uma intent de redução de potência com
`TARGET_DOMAIN=camera`; os intents dos serviços e o estado do sensor completam
o contexto. O classificador procura serviços em `CRITICAL` ou `WARNING`:
quando o alvo coincide com um desses serviços, rotula `direct`; se há um
serviço degradado mas o alvo é diferente, rotula `indirect` (com a hipótese
operacional de recurso de rádio compartilhado). Esses rótulos não confirmam
decisões contraditórias de xApps independentes, não medem interferência entre
elas e não são a detecção DCD/ICD do artigo.

A câmera é o domínio explicitamente indicado pela intent injetada. Os serviços
de câmera e veículos aparecem em estado degradado nos registros usados para
classificação. A campanha também mede perda, latência e throughput por PDCP.
O estado indica a condição observada, não prova que o CMF ou a intent de
energia causou a degradação. O sensor manteve índice interno de 100% nesta
campanha e não aparece nos registros de conflito avaliados.
`priority_service` prioriza serviço crítico/aviso; `priority_energy` permite a
redução; `disabled` classifica sem arbitrar.

![Fig 1 — timeline histórica do cenário](../runs/report_figures/fig_cmf_scenario_timeline.png)
**Fig. 1 (histórica)** — Curriculum do alternador por braço: cada ponto é uma decisão
colorida pelo stage corrente; setas ▼/^ são vereditos **blocked**/**modified**
do CR (presentes apenas em `priority_service`).

## 3. Como está implementado (pipeline da Fig. 2)

Arquitetura inspirada no artigo, com adaptações que limitam a equivalência
metodológica (tabela completa em
`docs/CMF_ADAMCZYK_CONFORMIDADE.md`):

1. **xApps e feeder → intents**: serviços publicam estados
   (CRITICAL/WARNING/NORMAL); na campanha histórica, o feeder também injeta
   intents de redução de potência com domínio-alvo.
2. **Ciclo do rApp** — `src/rapp_orchestrator.py`:
   `read_*_intent()` → snapshot PDCP real via E2 (uma decisão por snapshot
   fresco) → CMF → atuação.
3. **Classificador operacional** (`src/rapp_conflict_manager.py`): exige uma
   intent de redução de potência e serviço em estado crítico/aviso. Compara o
   domínio-alvo com os serviços degradados e gera os rótulos locais
   `direct`/`indirect`. Não compara os parâmetros de controle de dois xApps.
4. **Resolução** (`src/rapp_conflict_manager.py:resolve_baseline_intents`),
   plugável por `GREENRAN_CMF_STRATEGY`:
   - `priority_service` (default): serviço degradado vence →
     `critical_service_priority` (**blocked**, `FULL_POWER_GUARD`) ou
     `warning_service_guard` (**modified**, `CONDITIONAL_REDUCE`);
   - `priority_energy`: a intenção de redução de potência prevalece → vereditos
     **allowed** (`control_trial_mode=cmf_standalone_priority_energy`);
   - `disabled`: mantém a decisão sem aplicar resolução.
5. **Atuação E2**: o baseline live allocator executa o veredito (potência RU),
   com guard de segurança inalterado.
6. **Monitoramento e auditoria**: o PMon recebe KPIs PDCP reais e registra
   observações no CD Agent, mas, neste caminho, esses eventos não alimentam a
   regra `direct`/`indirect` nem mudam a resolução. Resultado, estratégia e
   veredito são persistidos no Data Lake SQLite.

![Fig. 2 — arquitetura histórica da simulação GreenRAN com CMF](../runs/report_figures/fig_cmf_greenran_architecture.png)
**Fig. 2 (histórica)** — Visão em duas camadas, baseada no testbed: Near-RT RIC/FlexRIC e
RAN ns-3 mmWave LENA; à direita, o processo rApp que representa logicamente a
camada Non-RT, com o CMF local, persistência e caminho de atuação E2. O feeder
é uma fixture da campanha histórica. A figura não implica interfaces A1/O1/O2
implantadas nem uma plataforma Non-RT RIC independente.

## 4. Metodologia da campanha

```bash
for STRATEGY in disabled priority_energy priority_service; do
  GREENRAN_CMF_STRATEGY=$STRATEGY GREENRAN_CMF_CONFLICT_TEST=1 \
  bash scripts/run_tasam_operational_cmf_only_10m.sh 46 \
       runs/cmf_article_${STRATEGY}_seed46
done
python3 scripts/evaluate_cmf_operational_run.py \
  --run-dir runs/cmf_article_priority_service_seed46 \
  --output runs/cmf_article_priority_service_seed46/cmf_evaluation.json
```

- Braços sequenciais (mesmo seed, mesmo perfil de coleta); por braço:
  preflight E2 pronto, `STOP_ON_DECISION_TARGET=0`, shutdown em 600 s wall.
- O feeder `GREENRAN_CMF_CONFLICT_TEST` injeta intents para exercitar a regra
  local de classificação; os rótulos resultantes não são validação de DCD/ICD.
- As métricas apresentadas nesta campanha são de conflito, resolução e
  qualidade de serviço; resultados energéticos não fazem parte deste relatório.

## 5. Resultados

Os resultados numéricos abaixo pertencem à campanha com feeder e classificações
locais. Eles descrevem o cenário executado, não a detecção DCD/ICD do artigo.

### 5.1 Qualidade de serviço (PDCP real)

Os números desta subseção pertencem à campanha com feeder e descrevem a
qualidade observada no cenário. Não isolam causalmente o efeito do CMF.

| Braço | SLA composto | P95 médio | Loss médio | SLA camera / veicular / sensor |
|---|---|---|---|---|
| `disabled` | 0.99310 | 1345.9 µs | 0.001001 | 0.9856 / 0.9947 / 1.000 |
| `priority_energy` | 0.99225 | 1278.8 µs | 0.001004 | 0.9845 / 0.9934 / 1.000 |
| `priority_service` | 0.99225 | 1276.9 µs | 0.000996 | 0.9845 / 0.9934 / 1.000 |

Os serviços cuja qualidade é acompanhada são câmera (App1), veicular (App3) e
sensor MTC (App2). As decisões registraram estados `CRITICAL`/`WARNING` em
serviços, e a campanha observou P95 e perda PDCP agregados. Esses estados e
métricas mostram onde houve degradação/risco no cenário; não isolam a causa
nem provam que o CMF provocou ou evitou a degradação.

O avaliador calcula índices por serviço a partir de limites configurados. O
índice veicular observado ficou entre **99,34% e 99,47%**, o da câmera entre
**98,45% e 98,56%**, e o do sensor em **100%**. Esses percentuais são métricas
internas do avaliador, não uma certificação de cumprimento de SLAs externos.
Além disso, a perda média de pacotes apresentada na tabela é agregada (cerca
de 0,10%); ela não é a perda máxima específica dos UEs veiculares.

### Nota sobre o limite de perda veicular de 1%

O código do projeto usa perda **≥ 1%** como condição crítica e **≥ 0,5%** como
aviso em `src/vehicle_policy_runtime.py`; perfis locais também declaram 1%.
Esse limite foi definido internamente para o protótipo. Não temos uma fonte
normativa, artigo ou requisito de operador que comprove que 1% seja o SLA
aplicável aos veículos deste cenário. Portanto, o relatório não o apresenta
como requisito externo validado. O índice veicular acima é condicionado a esse
limite local e não comprova conformidade com um SLA publicado.

### 5.2 Conflitos e atuação

Os totais abaixo são classificações operacionais produzidas pela regra local
de alvo e estado de serviço, com intents injetadas pelo feeder. Não representam
mensagens conflitantes entre xApps independentes nem resultados DCD/ICD do
artigo.

| Estratégia | Direct | Indirect | Resoluções aplicadas |
|---|---:|---:|---|
| `disabled` | 36 | 9 | 0 |
| `priority_energy` | 35 | 9 | 44 × `priority_energy_allowed` |
| `priority_service` | 34 | 9 | 29 × `critical_service_priority` + 14 × `warning_service_guard` |

No braço `priority_service`, os registros associados aos conflitos mostram
câmera em `CRITICAL` em 29 decisões e `WARNING` em 5; veículos aparecem em
`CRITICAL` em 11 e `WARNING` em 14. Os domínios podem coexistir na mesma
decisão, então esses totais não são mutuamente exclusivos. Isso descreve os
estados de serviço que acionaram a regra; não prova que a redução de potência
os causou.

### 5.3 Latência da lógica CMF (benchmark em processo)

Benchmark de 2.000 ciclos do caminho atual (`PMon` + classificador local +
resolução `priority_service`), executado em 2026-11-10. As entradas controladas
alternam 1.000 casos direct e 1.000 indirect. Este é um microbenchmark da
lógica Python no rApp: **não** é inferência de um modelo de IA e **não** inclui
ciclo de simulação ns-3/E2, coleta de snapshot, cálculo da decisão baseline,
atuação ou a latência do loop completo do rApp. Artefatos:
`runs/cmf_latency_benchmark_20261110_local_rule/benchmark.json` e
`benchmark.txt`.

| Estágio por ciclo | média | p50 | p95 | p99 | max |
|---|---:|---:|---:|---:|---:|
| PMon (observação dos KPIs) | 0,030 ms | 0,004 ms | 0,151 ms | 0,196 ms | 0,631 ms |
| Classificação + resolução | 0,002 ms | 0,002 ms | 0,003 ms | 0,004 ms | 0,458 ms |
| **PMon + classificação + resolução** | **0,033 ms** | **0,006 ms** | **0,154 ms** | **0,202 ms** | **0,648 ms** |

O benchmark confirma que a lógica executada em processo é rápida, mas não
avalia a qualidade da classificação, o comportamento físico da RAN nem a
latência do ciclo completo de controle. O PMon é cronometrado junto ao ciclo
para caracterizar o trabalho auxiliar; seus resultados não são usados para
gerar os rótulos direct/indirect neste caminho.

### 5.4 Baseline com rApp determinístico (sem potência fixa a 100%)

Foi executado um braço de baseline com o controlador convencional
`rapp_live_allocator_baseline` (`heuristic_baseline`), sem ARMD, sem atuação do
TA-SAM e sem CMF. Configuração: seed 46, perfil
`drl_article_conflict_forced_fast_v1`, 600 s de coleta em wall clock, com
shutdown graceful; a avaliação passou (`acceptance.valid=true`), com 39
decisões associadas a PDCP real e zero métricas proxy.

| Métrica | Baseline rApp determinístico |
|---|---:|
| Decisões | 39 |
| SLA composto | 99,14% |
| SLA câmera / veicular / sensor | 98,22% / 99,33% / 100,00% |
| P95 médio PDCP | 1288,0 µs |
| Perda média de pacotes | 0,000986 (0,0986%) |

Logo, este baseline é o rApp de regras determinísticas operando com alocação
dinâmica de potência — **não** a referência artificial com potência mantida em
100%.

**Limite de comparação:** este braço não ativou o feeder sintético de intents
de conflito (`GREENRAN_CMF_CONFLICT_TEST`), usado nos três braços da campanha
CMF para exercitar a classificação e a arbitragem. Portanto, é uma referência
do baseline operacional, não uma comparação pareada direta com a campanha CMF.

## 6. Análise

Os totais de conflitos são classificações operacionais do cenário. O artigo
serve como referência conceitual, mas os dados não demonstram uma reprodução
do método experimental DCD/ICD.

## 7. Desvios conscientes e limitações

Ver `docs/CMF_ADAMCZYK_CONFORMIDADE.md` §3. A classificação de conflitos é uma
adaptação local baseada em domínio-alvo e estado de serviço. Esta avaliação não
apresenta estimativas energéticas como resultado do CMF.

## 8. Artefatos

- **Baseline rApp determinístico**: `runs/cmf_article_baseline_rapponly_seed46_retry1/`
  (`baseline_summary.json`, `rapp_data_lake.db`, `rapp_decisions.jsonl`,
  traces PDCP e `wall_clock_status.json`).
- **Run dirs históricos**: `runs/cmf_article_{disabled,priority_energy,priority_service}_seed46/`
  (cada um com `cmf_summary.json`, `cmf_evaluation.json`, `rapp_data_lake.db`,
  `cmf_control_ledger.db`, `cmf_*_events.jsonl`).
- **Figuras**: `runs/report_figures/fig_cmf_scenario_timeline.png`,
  `fig_cmf_greenran_architecture.png`, `fig_cmf_results_summary.png`
  (a figura de resultados existente é histórica; sem gráfico de energia).
- **Scripts**: `scripts/plot_cmf_scenario_timeline.py`, `scripts/plot_cmf_greenran_architecture.py`,
  `scripts/plot_cmf_results_summary.py`, `scripts/evaluate_cmf_operational_run.py`,
  `scripts/benchmark_cmf_inference.py`.
- **Código**: `src/rapp_cmf_cd_agent.py`, `src/rapp_conflict_manager.py`,
  `src/rapp_orchestrator.py` (wire), `src/greenran_runtime.py` (envs).
- **Testes**: suíte completa 827/827 (`scripts/run_python_tests.sh`).
