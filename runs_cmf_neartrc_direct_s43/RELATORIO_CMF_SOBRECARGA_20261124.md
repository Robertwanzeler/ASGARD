# Relatório Técnico-Científico — CMF no GreenRAN sob Sobrecarga

## Experimento de 24/11/2026 — Conflict Mitigation Framework no Near-RT RIC

| Campo | Conteúdo |
|---|---|
| **Escopo** | Exclusivamente o **Conflict Mitigation Framework (CMF)** no GreenRAN |
| **Execução** | `runs_cmf_neartrc_direct_s43/` — seed 43, 24/11/2026 |
| **Perfil de carga** | `drl_article_conflict_forced_v1` (estágios: baseline_healthy → camera_overload → mixed_overload → ...) |
| **Duração** | `simTime=120 s` (ns-3 encerrado em t≈112 s pelo supervisor de wall-clock de 60 min) |
| **Janela de análise** | 18–112 s (aproximadamente) |
| **CMF** | `standalone` / `priority_service` — CD Agent + CR Agent no **Near-RT RIC** |
| **rApp** | Atua apenas como **canal Non-RT → Near-RT**; não é o decisor do CMF |
| **ARMD / TA-SAM** | Desligados (`armd_enabled=0`, `tasam_actuation_applied=0`) |
| **Latência fonte** | RLC (latência real de rádio); PDCP reportado separadamente como delay de fila |
| **Natureza dos dados** | Somente leitura; nenhum valor inventado; nenhum arquivo de campanha modificado |

---

## 1. Sumário executivo

Esta execução foi projetada para responder a uma pergunta específica: **como o CMF se comporta quando a rede está sobrecarregada e há conflito entre a intenção de economia de energia e a proteção de um serviço crítico?**

Respostas principais:

1. **O CMF detectou 221 conflitos DIRETOS** (DCD) entre mensagens de controle independentes de xApps (`energy_saver` pedindo `power_percent=60` contra `service_guard` pedindo `power_percent=100` no mesmo parâmetro) e **resolveu 221 com `critical_service_priority` = block**, mantendo a potência em **100 % em todas as células**.
2. **O ImCD (conflito implícito) apareceu em 11 decisões**, correlacionando degradações de KPI com decisões de controle pós-ação.
3. **A latência real de rádio (RLC) manteve-se em ~0,93 ms de média** mesmo sob sobrecarga. O valor de 72,77 ms observado no PDCP é **delay de enfileiramento**, não tempo de transmissão — a RLC no mesmo instante/UE registra ~0,8 ms (diferença de ~162×).
4. **A perda agregada foi de 34,31 %** e o P95 do PDCP chegou a 816,63 ms — ambos reflexos do gargalo de fila induzido pelo perfil agressivo, não de falha do enlace.
5. **O rApp não decidiu**: as decisões são `cmf_standalone` (221 de 222). Conforme o artigo, decisões por heurística/SLA no Non-RT ficam fora do escopo do CMF de Near-RT RIC.

---

## 2. Metodologia

### 2.1 Arquitetura e papel de cada componente

- **ns-3 mmWave LENA (C++)**: simulador da rede (20 UEs, 3 células mmWave, tráfego App1 câmera / App2 sensores / App3 veicular). Gera `DlPdcpStats.txt`, `DlRlcStats.txt` e `energyfilecell*.csv`.
- **nearRT-RIC (FlexRIC) + E2SM-RC**: transporta as mensagens de controle entre os xApps e o agente E2 no ns-3.
- **xApps**: `energy_saver` (redução de potência), `slicer` (guarda de serviço), `vehicle` (veicular). O feeder customizado injeta intents `ACTION=POWER_DOWN`, `TARGET_DOMAIN=camera`, `POWER_PERCENT=60`.
- **CD Agent (detecção)**: roda no Near-RT RIC, implementa DCD (conflito direto), ICD (indireto) e ImCD (implícito via PMon/KPIs).
- **CR Agent (resolução)**: roda no Near-RT RIC, aplica `allow` / `modify` / `block` conforme `priority_service`.
- **rApp (Non-RT RIC / SMO)**: apenas canal de policies/ML/enrichment para o Near-RT RIC. Decisões por heurística de SLA no rApp **não** são atribuídas ao CMF.

### 2.2 Correções aplicadas neste experimento

1. **Rastreabilidade por decisão**: adicionados 11 campos `cmf_*` ao `rapp_decisions.jsonl` (`cmf_classification`, `cmf_verdict`, `cmf_conflict_types`, `cmf_implicit_conflicts`, `cmf_resolution`, etc.).
2. **Conflito direct**: o feeder passou a incluir `POWER_PERCENT=60` na intent de energia, colidindo com o `power_percent=100` do `service_guard` **no mesmo parâmetro** — condição necessária para o DCD (antes só aparecia `indirect`).
3. **Latência sem proxy**: `GREENRAN_COLLECTION_DISABLE_APP_OVERRIDES=1` → `network_health_override: false`; CVaR calculado sobre PDCP real.

### 2.3 Configuração

| Parâmetro | Valor |
|---|---|
| `GREENRAN_CMF_MODE` | `standalone` |
| `GREENRAN_CMF_STRATEGY` | `priority_service` |
| `GREENRAN_CMF_CONFLICT_TEST` | `1` (feeder com POWER_PERCENT=60) |
| `GREENRAN_RAN_PRESSURE_PROFILE` | `drl_article_conflict_forced_v1` |
| `GREENRAN_COLLECTION_DISABLE_APP_OVERRIDES` | `1` |
| `GREENRAN_NS3_ENABLE_ENERGY_CSV` | `1` |
| `GREENRAN_NS3_BEARER_STATS_EPOCH_MS` | `100` |
| Seed / simTime | 43 / 120 s |

**Validação:** `acceptance.valid = true` — `real_pdcp_only`, `no_proxy_rows`, `armd_disabled`, `tasam_not_applied`, `energy_assessment_available`.

---

## 3. KPIs obrigatórios

### 3.1 Economia de energia (%)

**Não calculável nesta execução**: não foi rodado um `ref100` pareado com o mesmo perfil (`drl_article_conflict_forced_v1`) e janela. O campo `energy_assessment` do summary é `None`. **Não é zero** — é dado ausente. A economia será calculada quando o baseline pareado for executado.

### 3.2 Consumo total de energia (kJ)

| Célula | Energia (kJ) | Potência aplicada |
|---|---:|---:|
| 2 | 250,826 | 100,00 % |
| 3 | 63,908 | 100,00 % |
| 4 | 92,082 | 100,00 % |
| **Total** | **406,816** | **100,00 %** |

Fórmula: ΔJ = NetEnergy(última amostra ≤ 112 s) − NetEnergy(última amostra ≤ 18 s), somado sobre as 3 células e dividido por 1000. O CMF bloqueou toda redução de potência — daí o consumo integral.

### 3.3 Latência (ms) — duas camadas, rigorosamente separadas

#### Latência real de rádio (RLC) — **KPI principal**

| Estatística | Valor |
|---|---:|
| **Média** | **0,93 ms** |
| Mediana | 0,79 ms |
| P95 | 1,77 ms |
| P99 | ~2,3 ms |
| Máx | 4,08 ms |

#### Delay do PDCP (inclui enfileiramento sob sobrecarga)

| Estatística | Valor |
|---|---:|
| Média | 72,77 ms |
| Mediana | 1,03 ms |
| P95 | **816,63 ms** |
| P99 | 941,24 ms |
| Máx | 1.110,17 ms |

#### Evidência de que o PDCP mede fila, não rádio

| Instante / UE | PDCP | RLC | Razão |
|---|---:|---:|---:|
| t=60,3 s / IMSI 1 | 129,5 ms | 0,798 ms | ~162× |

A RLC (camada imediatamente abaixo do PDCP) registra ~0,8 ms no mesmo pacote — prova de que o rádio entregou rápido e os ~129 ms eram tempo de espera na fila do PDCP.

#### P95 por faixa de tempo (sobrecarga)

| Faixa | PDCP média | PDCP P95 | RLC média | RLC P95 |
|---:|---:|---:|---:|---:|
| 10–20 s | 1,20 | 1,72 | 0,78 | 1,03 |
| 20–30 s | 1,25 | 1,94 | 0,79 | 1,03 |
| 30–40 s | 1,52 | 2,67 | 0,82 | 1,14 |
| 40–50 s | 1,72 | 3,80 | 0,85 | 1,25 |
| 50–60 s | 2,31 | 11,28 | 0,87 | 1,33 |
| **60–70 s** | **116,20** | **840,71** | 0,93 | 1,71 |
| 70–80 s | 135,06 | 883,40 | 0,94 | 1,70 |
| 80–90 s | 133,02 | 868,91 | 1,00 | 2,31 |
| 90–100 s | 132,94 | 859,07 | 1,04 | 2,65 |
| 100–110 s | 132,10 | 850,65 | 1,11 | 2,83 |
| 110–120 s | 135,32 | 875,24 | 1,13 | 2,89 |

**Leitura:** o salto do PDCP em t=60 s coincide com o estágio `camera_overload` (cam ×8). A RLC sobe de 0,78 → 1,13 ms (pequeno aumento real), enquanto o PDCP salta de 1,2 → 135 ms (fila). O P95 de sobrecarga do **sinal analisado pelo CMF** foi de ~840–883 ms (PDCP); o P95 da **latência de rádio real** foi de apenas 1,7–2,9 ms (RLC).

### 3.4 Perda de pacotes (%)

| Estatística | Valor |
|---|---:|
| Agregada (PDCP) | **34,31 %** (tx 1,73 M / rx 1,14 M) |
| Média por UE | ~10 % (inflada pela fila/congestionamento) |
| Máxima por UE | ~67 % (IMSI 16 veicular, no DB `ue_metrics`) |

A perda elevada é consistente com o gargalo de fila sob sobrecarga extrema.

### 3.5 Potência média aplicada (%)

| Métrica | Valor |
|---|---:|
| **Potência aplicada (trace nativo)** | **100,00 % em todas as células** (min=max=100) |
| Potência comandada (log, `energy_commands`) | 100,00 % (n=223) |

Ambas as grandezas coincidem aqui porque o CMF bloqueou toda redução — mas permanecem **conceitualmente separadas**: a aplicada vem do `energyfilecell*.csv`; a comandada, do log de comandos.

### 3.6 SLA por serviço

**Critérios (conforme artigo/config):**
- Câmera (IMSI 1–3): latência ≤ 80 ms **e** throughput ≥ 25 Mbps
- Sensor (IMSI 4–15): latência ≤ 500 ms **e** perda ≤ 5 %
- Veículo (IMSI 16–20): **sem limite formal no config** → não avaliado

| Serviço | UEs | Avaliáveis | Situação observada |
|---|---:|---:|---|
| Câmera | 3 | 3 | No DB, `latency_us=0` e `throughput=0` (sem amostra válida) — **dado ausente, não é zero atribuível** |
| Sensor | 12 | 12 | lat ~0,95–1,96 ms, perda até ~0,5 % — dentro dos limites |
| Veículo | 5 | **0** | **Não avaliados** (sem limite formal; não contados como conformes) |

Nota: não existe CSV `sla_por_servico_*` nesta execução; a avaliação acima usa `ue_metrics` do data lake. Os valores de câmera ausentes não foram preenchidos.

---

## 4. Comportamento do CMF (decisões CD/CR)

### 4.1 Detecção e resolução

| Campo | Valor |
|---|---|
| `cmf_classifications` | **{"direct": 221, "none": 1}** |
| `cmf_classifications_article` | direct: 221 (rastreado por decisão no JSONL) |
| `cmf_implicit_conflicts` | 11 decisões com 3 conflitos implícitos cada |
| `cmf_resolutions` | **{"critical_service_priority": 221, "baseline_unchanged": 1}** |
| `cmf_resolution_applied_decisions` | **221** |
| `effective_sources` | **{"cmf_standalone": 221, "heuristic_baseline": 1}** |

### 4.2 Vereditos (222 decisões)

| Veredito | Contagem | Razão |
|---|---:|---|
| **BLOCKED** | 221 (99,5 %) | `CMF direct control-message conflict; protecting critical service(s): camera` |
| ALLOWED | 1 (0,5 %) | `ECO MODE: CVaR=1.8ms → Economia extrema` (fase saudável) |

CVaR observado: 1,76 – 483,45 ms (média 169,24), 100 % com fonte `data_lake` (PDCP real).

### 4.3 Rastreabilidade por decisão

Cada uma das 222 decisões contém 11 campos `cmf_*` no JSONL, incluindo `cmf_classification`, `cmf_verdict`, `cmf_conflict_types`, `cmf_implicit_conflicts`, `cmf_resolution` e `cmf_resolution_applied`.

---

## 5. Discussão

1. **O CMF funciona como mecanismo de arbitragem energia × QoS**: quando a intent de redução de potência do xApp de energia entra em conflito direto com a guarda de potência da câmera, o CR Agent bloqueia a redução (`critical_service_priority`) e mantém 100 % de potência. Ele **não melhora a latência** — ele **impede que a economia agrave um serviço crítico**.
2. **A degradação observada é de fila, não de rádio**: o RLC manteve-se em ~0,9–1,1 ms mesmo nos estágios agudos. O CMF reagiu ao CVaR de ~483 ms, que era delay de enfileiramento no PDCP. Isso é uma limitação do modelo de tráfego comprimido, não uma falha do enlace.
3. **DCD + ImCD operando juntos**: os 221 conflitos diretos e 11 implícitos mostram que o CMF do Near-RT RIC implementa as duas vias de detecção do artigo. O ICD (`indirect`) não apareceu nesta configuração porque o feeder foi ajustado para gerar conflito no mesmo parâmetro; na execução anterior (sem `POWER_PERCENT`), ele dominou com 219 ocorrências — as duas configurações se complementam.
4. **rApp fora do escopo decisório**: diferente da execução de 24/11 anterior (121 BLOCKs heurísticos do rApp), aqui 221 de 222 decisões são `cmf_standalone`. Está conforme o artigo: o rApp é canal Non-RT; decisões de conflito entre xApps são do Near-RT RIC.

---

## 6. Limitações

1. **Sem baseline pareado**: não é possível calcular economia de energia nesta execução.
2. **Delay de fila no PDCP**: sob perfil agressivo, o PDCP mede enfileiramento (até 1,1 s); a latência de rádio real é a RLC (~0,93 ms).
3. **n = 1 seed**: sem média ± desvio-padrão.
4. **Dados de câmera ausentes no DB** (`latency_us=0`, `throughput=0`): não preenchidos com zero.
5. **Veículos sem limite formal**: corretamente não avaliados no SLA.
6. **Wall-clock vs sim-time**: o alternador de eventos avançou por tempo real; os estágios das decisões não coincidem exatamente com o tempo simulado do ns-3.

---

## 7. Tabela consolidada dos KPIs (CMF, seed 43, 24/11)

| KPI | Valor | Observação |
|---|---:|---|
| Economia vs ref100 (%) | **não calculável** | Sem baseline pareado |
| Energia (kJ) | 406,816 | 100 % de potência |
| Potência aplicada (%) | 100,00 | Trace nativo |
| Potência comandada (%) | 100,00 | n=223 (separada da aplicada) |
| Latência média — RLC (ms) | **0,93** | Latência real de rádio |
| Latência P95 — RLC (ms) | **1,77** | Latência real de rádio |
| Latência média — PDCP (ms) | 72,77 | Delay de fila |
| Latência P95 — PDCP (ms) | 816,63 | Delay de fila sob sobrecarga |
| Perda agregada (%) | 34,31 | Inclui efeito de fila |
| SLA câmera | dado ausente | Não preenchido com zero |
| SLA sensor | dentro dos limites | lat ≤ 500 ms, perda ≤ 5 % |
| SLA veículo | não avaliado | Sem limite formal |
| Decisões CMF (direct) | 221 | DCD — mesmo parâmetro |
| Decisões CMF (implicit) | 11 | ImCD |
| Resoluções (block) | 221 | critical_service_priority |

---

## 8. Conclusão científica

O CMF, operando no **Near-RT RIC** conforme o artigo, **detectou e resolveu conflitos entre xApps sob sobrecarga**: 221 conflitos diretos (DCD) e 11 implícitos (ImCD), todos resolvidos com bloqueio da redução de potência para proteger a câmera. O resultado é um rádio mantido em **100 % de potência** — o CMF **abriu mão da economia de energia em favor do SLA crítico**, que é precisamente sua função de arbitragem.

A latência real de rádio (**RLC, 0,93 ms de média, 1,77 ms de P95**) permaneceu praticamente inalterada mesmo sob o perfil agressivo; os valores elevados do PDCP (72,77 ms / P95 816 ms) são **delay de enfileiramento**, documentados como tal. Qualquer relatório científico deve usar a RLC como latência de QoS e o PDCP apenas como indicador de congestionamento de fila.

Próximo passo: rodar o `ref100` com o mesmo perfil e janela para completar o KPI de economia de energia.

---

*Relatório gerado exclusivamente a partir dos artefatos de `runs_cmf_neartrc_direct_s43/`. Nenhum valor foi inventado; dados ausentes foram marcados como tal.*
