# CMF GreenRAN — Conformidade com o Artigo Adamczyk & Kliks (IEEE Comm. Mag. 2023)

Implementação GreenRAN inspirada no Conflict Mitigation Framework (CMF) de
**Adamczyk & Kliks, "Conflict Mitigation Framework and Conflict Detection in O-RAN Near-RT RIC"**
(PDF: `Downloads/Conflict_Mitigation_Framework_and_Conflict_Detection_in_O-RAN_Near-RT_RIC-1.pdf`)
no cenário operacional GreenRAN (rApp pipeline, PDCP real via E2, RU/mmWave modelado).
As adaptações abaixo não equivalem a uma reprodução integral do método experimental do artigo.

Os rótulos `direct` e `indirect` dos resultados são produzidos por uma regra
operacional local baseada no domínio-alvo da intent e nos estados dos serviços.
Eles não são resultados DCD/ICD entre mensagens de controle independentes.

---

## 1. Mapeamento artigo ↔ código

| Conceito no artigo | Implementação GreenRAN | Localização |
|---|---|---|
| CM entity do Near-RT RIC hospeda CMF | Host no ciclo do rApp (`RAppConflictManager` standalone) | `src/rapp_conflict_manager.py` |
| **CD Agent** | `CMFCDAgent` com ledger SQLite próprio (`cmf_control_ledger.db`) | `src/rapp_cmf_cd_agent.py` |
| **Direct** (rótulo operacional local) | A intent de energia tem como alvo o mesmo serviço marcado `CRITICAL`/`WARNING` | `rapp_conflict_manager.py:resolve_baseline_intents` |
| **Indirect** (rótulo operacional local) | Outro serviço é marcado `CRITICAL`/`WARNING` e compartilha recursos de rádio com o alvo | idem |
| CD Agent (código auxiliar) | Rotinas de ledger e detecção em `rapp_cmf_cd_agent.py`; não produzem os rótulos direct/indirect da campanha histórica | `rapp_cmf_cd_agent.py` |
| KPIs de serviço | P95, perda e throughput reportados como resultados PDCP do cenário, sem inferência causal automática | `rapp_orchestrator.py` + avaliador |
| PMon | Observa KPIs PDCP e grava observações no CD Agent; não fornece os rótulos direct/indirect nem altera a resolução deste caminho | `rapp_orchestrator.py:_feed_cmf_pmon` |
| **CR Agent** (resolution plugável) | 3 strategies trocáveis por `GREENRAN_CMF_STRATEGY` | `rapp_conflict_manager.py` |
| Priorização (prioritize MRO/MLB) | `priority_service` (serviço degradado vence → `blocked`/`modified`) e `priority_energy` (intenção de redução de potência prevalece → veredito `allowed`) | `rapp_conflict_manager.py:resolve_baseline_intents` |
| Verdicts allow/modify/block | `allowed` / `modified` / `blocked` | idem |
| Modo disabled | `disabled`: decisão do baseline mantida, sem resolução | idem |
| Auditoria | Resultado da classificação/resolução persistido com a decisão no Data Lake do rApp | por run dir |

Envs de tuning: `GREENRAN_CMF_STRATEGY`, `GREENRAN_CMF_IMCD_THRESHOLD` (3),
`GREENRAN_CMF_PMON_WINDOW` (60 s), `GREENRAN_CMF_PMON_DEGRADATION_PCT` (25%)
em `src/greenran_runtime.py`, `scripts/core_runtime.sh`, `config/core/runtime.json`.

## 2. Campanha 3 braços (seed 46, 600 s, PDCP real, feeder de intents)

| Métrica | `disabled` | `priority_energy` | `priority_service` |
|---|---|---|---|
| Decisões | 45 | 44 | 43 |
| Classificações locais direct / indirect (não DCD/ICD) | 36 / 9 | 35 / 9 | 34 / 9 |
| Resoluções aplicadas | 0 (CR passivo) | 44 × `priority_energy_allowed` | 29 × `critical_service_priority` + 14 × `warning_service_guard` |
| Vereditos CR | 45 `allowed` | 44 `allowed` | 29 `blocked` + 14 `modified` |
| SLA score (PDCP real) | 0.9931 | 0.9922 | 0.9922 |
| P95 latência (média) | 1345.9 µs | 1278.8 µs | 1276.9 µs |
| Packet loss (média) | 0.001001 | 0.001004 | 0.000996 |
| Wall clock / shutdown | 608.5 s, graceful | 608.5 s, graceful | 608.5 s, graceful |

Run dirs: `runs/cmf_article_disabled_seed46`, `runs/cmf_article_priority_energy_seed46`,
`runs/cmf_article_priority_service_seed46` (cada um com `cmf_summary.json`,
`cmf_evaluation.json` e Data Lake).
Figura de resoluções observadas:
`runs/report_figures/fig_cmf_article_strategies.png` (legada; método anterior)
Script: `scripts/plot_cmf_article_strategies.py`.

Os números de conflito e resolução vieram da regra local baseada em estados e
do feeder sintético. Eles não demonstram conflitos entre xApps independentes,
nem devem ser apresentados como resultados DCD/ICD do artigo. PMon/ImCD não
originaram essas classificações. QoS e métricas PDCP são observações daquela
execução, sem atribuição causal automática ao CMF.

### Leitura dos resultados históricos

Os resultados seguintes descrevem a campanha histórica e sua regra de
classificação local.

1. A regra local registrou 29 bloqueios e 14 atenuações em
   `priority_service`; não reportar como saída do DCD/ICD do artigo.
2. `disabled` teve o maior P95 observado (1345,9 µs). A campanha não isola
   causalmente a contribuição do CMF para essa diferença.
3. O feeder exercitou a regra operacional local; isso não valida o método
   experimental DCD/ICD do artigo.

### Limite de perda veicular

O código local marca perda veicular ≥1% como crítica e ≥0,5% como aviso.
Esses valores são parâmetros internos do protótipo, sem fonte externa
comprovada neste trabalho; não devem ser descritos como um SLA publicado ou
validado. Os índices veiculares da tabela dependem desse limite interno.

## 3. Desvios conscientes do artigo (documentados)

| # | Desvio | Motivo | Impacto |
|---|---|---|---|
| 1 | Host no ciclo do rApp (não como um Near-RT RIC CM entity dedicado) | Infra GreenRAN incorpora o rApp `pipeline`; CMF tripwire de opt-in | Nenhum para os números; topologia equivalente |
| 2 | A regra operacional usa o domínio-alvo da intent de energia e os estados dos serviços; não compara propostas de controle independentes | Classificação simples adaptada ao cenário | Os rótulos representam a regra local e não comprovam conflito xApp-xApp |
| 3 | Braço `priority_energy` não seta `effective_policy_source` (usa `control_trial_mode='cmf_standalone_priority_energy'` + `cmf_strategy`) | Labels distintas por braço | Análise comparativa deve usar `rapp_cmf_result_json` (strategy/verdict/resolution), não `effective_policy_source` |

## 4. KPIs do artigo — equivalentes operacionais GreenRAN

O avaliador `scripts/compare_greenran_article_kpis.py` compara os seis
indicadores do artigo em traces coletados no cenário fixo GreenRAN. Os
resultados são **equivalentes operacionais**, não a reprodução do experimento
do artigo (19 BS, 380 UEs, 1000 s, descarte dos primeiros 150 s).

| KPI | Definição aplicada |
|---|---|
| Carga média das BS | Média por célula mmWave declarada no `E2NodeManifest`: símbolos de dados em alocações `CTRL_DATA`/`DATA` / símbolos disponíveis nos slots observados; célula sem alocações recebe 0. |
| Satisfação média dos usuários | Percentual de UEs esperados que atendem ao SLA do seu serviço, com peso igual por UE. Câmera: throughput DL ≥25 Mbps e latência PDCP média ≤80 ms; sensor: entrega PDCP ≥95% e latência média ≤500 ms; veículo: entrega ≥95% e latência média ≤100 ms. UE sem tráfego PDCP conta como não satisfeito. |
| Bloqueio de chamadas | Contagem de rejeições explícitas `RRC CONNECTION REJECT`; não é probabilidade de bloqueio sob chegadas dinâmicas de chamadas. |
| RLF | Contagem de callbacks RRC de radio-link failure. |
| Handovers | Contagem de eventos RRC `HandoverEndOk` bem-sucedidos, guardando célula de origem e destino. |
| Ping-pong | Handover bem-sucedido de retorno à célula de origem do handover anterior, em até 5 s simulados. |

O avaliador usa a interseção dos intervalos baseline/CMF alinhada a segundos
inteiros, para que o resumo do scheduler por segundo, PDCP e eventos cubram a
mesma janela. Os argumentos `--warmup-seconds` e
`--measurement-end-seconds` permitem fixar a janela e exigir sua cobertura
integral nos dois braços; traces curtos não são aceitos como comparação
completa. A janela não precisa reproduzir o warm-up de 150 s do artigo quando
o cenário GreenRAN usa uma duração menor. O JSON detalha satisfação por
serviço/UE e carga por célula. A comparação deve usar a mesma seed, topologia,
carga, duração e perfil nos dois braços. Traces ausentes ou inválidos,
incluindo IDs de célula não declarados, interrompem o avaliador, em vez de
serem tratados como KPIs iguais a zero.

Saídas da instrumentação em cada `ns3_energy/`:
`EnbSchedCellLoadSummary.csv`, `ArticleKpiRrcRejectTrace.csv`,
`ArticleKpiRlfTrace.csv` e `ArticleKpiHandoverTrace.csv`; a satisfação usa
`DlPdcpStats.txt`. Para comparar dois diretórios de execução:

```bash
python3 scripts/compare_greenran_article_kpis.py \
  --baseline-dir runs/<baseline> \
  --cmf-dir runs/<cmf> \
  --output-dir runs/<comparacao>
```

O JSON guarda os seis valores, detalhes por UE/célula e limitações; o PNG
apresenta baseline e CMF lado a lado. Carga menor, número de handovers e
rejeições devem ser interpretados junto com satisfação e RLF: isoladamente,
não significam melhoria de serviço.

## 5. Reprodução

```bash
# Suite completa
bash scripts/run_python_tests.sh

# Bracos com a regra local de classificacao; feeder de intents habilitado
GREENRAN_CMF_STRATEGY=disabled         GREENRAN_CMF_CONFLICT_TEST=1 bash scripts/run_tasam_operational_cmf_only_10m.sh 46 runs/cmf_article_disabled_seed46
GREENRAN_CMF_STRATEGY=priority_energy  GREENRAN_CMF_CONFLICT_TEST=1 bash scripts/run_tasam_operational_cmf_only_10m.sh 46 runs/cmf_article_priority_energy_seed46
GREENRAN_CMF_STRATEGY=priority_service GREENRAN_CMF_CONFLICT_TEST=1 bash scripts/run_tasam_operational_cmf_only_10m.sh 46 runs/cmf_article_priority_service_seed46

# Avaliacao + figuras
python3 scripts/evaluate_cmf_operational_run.py --run-dir runs/cmf_article_<arm>_seed46 --output runs/cmf_article_<arm>_seed46/cmf_evaluation.json
python3 scripts/plot_cmf_article_strategies.py
```

Braço de referência pré-existente (comportamento `priority_service`): `runs/cmf_nosso_cenario_20261106_seed46`
(46 decisões, 29 blocked + 17 modified, SLA 0.9931, p95 1375 µs).

## 6. Comparação pareada baseline × CMF

Campanha controlada em `runs/article_kpi_pair_seed46_matched`: 20 UEs, 3
células mmWave, seed 46, mesmo perfil de tráfego e feeder de intents nos dois
braços, controle E2 habilitado e orçamento de 600 s de wall-clock por braço.
O braço baseline usou CMF desabilitado; o braço CMF usou `standalone` com
`priority_service`. A interseção completa comparável foi de 1 a 20 s simulados
(19 s; 3.800 linhas PDCP por braço).

| KPI | Baseline | CMF | Δ CMF − baseline |
|---|---:|---:|---:|
| Carga média das BS | 12,8935% | 12,8679% | −0,0257 p.p. |
| Satisfação dos usuários | 100,00% | 100,00% | 0,00 p.p. |
| Rejeições RRC | 0 | 0 | 0 |
| RLF | 0 | 0 | 0 |
| Handovers bem-sucedidos | 0 | 0 | 0 |
| Ping-pong | 0 | 0 | 0 |

O desvio de carga é muito pequeno e não veio acompanhado de ganho de
satisfação; portanto, esta execução não demonstra melhoria de QoS. Os zeros de
RRC/RLF/handover significam que nenhum desses eventos foi observado na janela
curta, não que o CMF tenha reduzido essas taxas. O CMF registrou 40 resoluções
operacionais locais (28 `critical_service_priority` e 12
`warning_service_guard`), mas não são evidência de DCD/ICD do artigo.

Não houve economia energética: a avaliação modelada reporta 0,0%, as potências
solicitadas permaneceram em 100% nas três células e houve zero decisões com
atuação nativa confirmada. A escala energética segue provisória e sem
validação por wattímetro. Há uma inconsistência de auditoria: uma linha marcou
`armd_actuation_applied=1` com `armd_enabled=0` e `armd_mode=off`; esse flag não
é tratado como prova de atuação. Os KPIs de rádio são equivalentes operacionais
GreenRAN, não uma reprodução do experimento de 1.000 s do artigo.

Artefatos pareados: `runs/article_kpi_pair_seed46_matched/comparison/article_kpi_comparison.json`
e `runs/article_kpi_pair_seed46_matched/comparison/article_kpi_comparison.png`.

## 7. Campanha pareada com janela ampliada (seed 46)

Para reduzir a limitação da janela anterior, foi executada uma nova comparação
pareada com 60 s simulados por braço e descarte dos primeiros 10 s. Os seis
KPIs usam a janela comum **10–60 s** (50 s medidos), com 10.000 linhas PDCP em
cada braço, 20 UEs, 3 células mmWave, mesmo seed, tráfego, perfil de eventos e
executor E2. É uma janela melhor que a de 19 s, mas ainda menor que os 1.000 s
do artigo e não reproduz suas 19 BS/380 UEs.

| KPI | Baseline | CMF | Δ CMF − baseline |
|---|---:|---:|---:|
| Carga média das BS | 17,7560% | 17,8529% | +0,0969 p.p. |
| Satisfação dos usuários | 80,00% (16/20) | 80,00% (16/20) | 0,00 p.p. |
| Rejeições RRC | 0 | 0 | 0 |
| RLF | 0 | 0 | 0 |
| Handovers bem-sucedidos | 0 | 0 | 0 |
| Ping-pong | 0 | 0 | 0 |

### Interpretação

- **Não há ganho de alocação demonstrado.** A carga média aumentou 0,0969
  ponto percentual. Por célula, baseline → CMF: célula 2, 35,4716% → 35,7341%;
  célula 3, 0,2725% → 0,2769%; célula 4, 17,5238% → 17,5476%. A célula 3
  permaneceu quase ociosa enquanto a 2 teve a maior carga; a pequena variação
  não indica redistribuição relevante.
- **A satisfação está limitada pelo serviço veicular.** Câmeras: 3/3
  satisfeitas nos dois braços; sensores: 12/12; veículos: somente 1/5 (20%).
  Os quatro veículos não satisfeitos ficaram abaixo do limiar de entrega de
  95%; suas latências médias foram inferiores a 30 ms. O padrão aponta perda/
  entrega de pacotes, não violação do limiar de latência configurado.
- **Os zeros de mobilidade e falha são inconclusivos para comparação.** Não
  houve rejeições RRC, RLF, handovers ou ping-pongs observados por nenhum braço
  nessa janela; portanto, não há evidência de que o CMF tenha reduzido essas
  ocorrências. Conferência dos CSVs brutos: os três traces de eventos têm
  somente o cabeçalho, isto é, zero linhas de evento nos 60 s completos, não
  apenas na janela após aquecimento. O ns-3 exige conexão dos trace sources e
  abortaria se os hooks RRC não fossem encontrados. Isso sustenta “zero eventos
  observados nesta execução”, mas não transforma o resultado em taxa de longo
  prazo.
- **Handovers e ping-pongs, em particular, não foram exercitados.** O
  `TasamAssociationTrace.csv` contém 1.500 snapshots de célula na janela
  10–59,9 s e nenhuma mudança de associação de UE. As 20 associações iniciais
  foram registradas em 0,1 s. O zero de handovers é consistente com essa
  evidência independente; ping-pong não é um resultado comparativo útil sem
  handovers (não houve oportunidade observada para ping-pong).
- **“Bloqueio de chamadas = 0” não é o blocking probability do artigo.** O
  cenário usa uma coorte fixa de UEs, associada no início; não há chegadas
  dinâmicas de novas chamadas no período de medição. O número significa apenas
  zero mensagens explícitas `RRC CONNECTION REJECT` observadas.
- **RLF = 0** é um zero observado pelo callback de RLF, não evidência de
  confiabilidade equivalente em execuções longas ou em carga/mobilidade
  diferentes.
- **Indicadores auxiliares do Data Lake** (119 decisões alinhadas por braço,
  agregação operacional separada da janela de 50 s): P95 médio 6,926 ms →
  7,074 ms (+0,148 ms, cerca de +2,1%); perda média 0,1620% → 0,1788%
  (+0,0168 p.p.); score SLA interno 0,88213 → 0,88282 (+0,00069). São
  diferenças pequenas e não constituem prova causal nem substituem os seis
  KPIs da tabela.
- O CMF registrou 118 resoluções da regra local (`critical_service_priority`
  78 vezes, `warning_service_guard` 40 vezes; 118 classificações `indirect`
  locais). Esses rótulos são do protótipo GreenRAN, não resultados DCD/ICD do
  artigo, e não implicaram melhoria observável dos KPIs avaliados.
- **Economia energética: 0,0% modelada.** Potência solicitada e eventos de
  potência aplicada permaneceram em 100%; houve zero decisões com atuação
  nativa confirmada. O modelo estima 430 W médios, mas é provisório e não foi
  validado por wattímetro. `application_confirmed` no resumo não significa
  redução: os eventos correspondentes foram todos de 100%.
- Há uma inconsistência de auditoria repetida: `armd_actuation_applied=1` em
  53 decisões com ARMD desabilitado. Esse campo não é usado como evidência de
  atuação; não houve confirmação nativa e a potência observada ficou em 100%.

A campanha usa um único seed e uma janela medida de 50 s. Os resultados são
descritivos, sem intervalo de confiança ou significância estatística. Repetir
com várias seeds e maior duração seria necessário para sustentar uma conclusão
estatística. Em relação à janela histórica de 1–20 s, a janela ampliada expõe
uma falha persistente de entrega nos UEs veiculares que não aparecia na amostra
curta; isso reforça por que a janela curta não era suficiente para avaliar
satisfação sustentada.

Reprodução:

```bash
bash scripts/run_article_kpi_pair_60s.sh 46 runs/article_kpi_pair_seed46_60s
```

Artefatos da janela ampliada:
`runs/article_kpi_pair_seed46_60s/comparison/article_kpi_comparison.json` e
`runs/article_kpi_pair_seed46_60s/comparison/article_kpi_comparison.png`;
`article_kpi_diagnostics.png` detalha satisfação por serviço e carga por célula.
