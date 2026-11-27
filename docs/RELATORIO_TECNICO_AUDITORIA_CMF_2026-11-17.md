# Relatório Técnico — Auditoria Completa dos Resultados CMF

**Data:** 2026-11-17
**Escopo:** exclusivamente os runs CMF da campanha `seed46` (controle de potência com rádio 3 DUs, artigo Adamczyk & Kliks adaptado). Nenhum dado de ASGARD ou baseline foi utilizado.
**Natureza:** auditoria somente-leitura. Nenhum arquivo, banco, código, Git ou simulação foi alterado.

---

## 1. Metodologia e fontes

Todas as consultas foram `sqlite3.connect('file:<db>?mode=ro', uri=True)` ou leitura direta de arquivos. Nenhum valor ausente foi estimado.

### Arquivos utilizados (por run `<run>/`)

| Fonte | Conteúdo | Uso neste relatório |
|---|---|---|
| `rapp_data_lake.db` → `ue_metrics` | latência, tx/rx PDUs, bytes, `is_critical`, `risk_state`, `sim_time_s` | latência, perda por UE, UEs em risco |
| `rapp_data_lake.db` → `extended_metrics` | `global_packet_loss_rate`, `global_*_latency_us`, `latency_p95_per_ue_us`, `collector_mode` | perda global **modelada**, agregados |
| `rapp_data_lake.db` → `energy_commands` | `power_percent`, `power_w`, `native_sim_energy_j`, `energy_reference_source` | potência; verificação de energia |
| `rapp_data_lake.db` → `decisions_history` | `energy_saving_fraction`, `utilization_ratio`, estágios | economia de energia (proxy), load |
| `rapp_data_lake.db` → `app3_snapshots` | `high_risk_vehicles`, `medium_risk_vehicles`, `max_latency_ms` | UEs/veículos em risco |
| `rapp_data_lake.db` → `resource_allocation_history` | `ran_completion_ratio`, `ai_completion_ratio` | conclusão de estágio (complementar) |
| `ns3_traces/DlPdcpStats.txt` | trace PDCP: `start end CellId IMSI RNTI LCID nTxPDUs TxBytes nRxPDUs RxBytes delay stdDev min max PduSize ...` | ground truth de latência e contadores TX/RX |
| `ns3_energy/TasamControlObservations.csv` | `Time, CellId, TxPowerPercent, TxPowerDbm, NominalTxPowerDbm, ...` | distribuição de potência (trace) |
| `wall_clock_status.json` | `started_at`, `phase`, `elapsed_s` | duração/execução |
| `cmf_summary.json`, `xapp_metrics/device_roles.json`, `ns3_energy/E2NodeManifest.json` | configuração (3 células, 20 UEs: 3 câmeras, 12 sensores, 5 veículos) | descrição do cenário |

### Fórmulas aplicadas

| Métrica | Fórmula |
|---|---|
| Latência média | `mean(latency_us)/1000` (ms), por amostra de `ue_metrics` com `latency_us>0` |
| Latência mediana / P95 / P99 / máxima | percentis empiricamente calculados sobre a mesma amostra (método de interpolação linear) |
| Perda por UE | `(tx_pdus − rx_pdus)/tx_pdus × 100`, agrupado por IMSI (`pdcp_loss_source = pdcp_real_tx_rx`) |
| Perda agregada | `(Σtx_pdus − Σrx_pdus)/Σtx_pdus × 100` |
| Perda global (modelo) | `base 0.001 × multiplicador(latência, críticos, câmeras) × random.uniform(0.8,1.2)`, média móvel de 10 — `src/csv_to_metrics.py:_calculate_packet_loss` — **modelo, não medição** |
| Economia de energia | `decisions_history.energy_saving_fraction` (campo calculado pelo controlador; `0.0` = sem economia declarada) |
| Potência média | `AVG(energy_commands.power_percent)` e `AVG(power_w)`; distribuição de `TasamControlObservations.TxPowerPercent` |
| Consumo de energia | **não disponível**: `native_sim_energy_j` é NULL em 100% das linhas; não há `energyfilecell*.csv` no CMF. `Σpower_w` é soma de potências instantâneas por decisão, **não** energia integrada — não é usado como consumo |
| UEs em risco | `SUM(app3_snapshots.high_risk_vehicles + medium_risk_vehicles)`; `SUM(ue_metrics.is_critical)` |
| VEHICLE_CRITICAL / WARNING | avaliador `src/vehicle_policy_runtime.py:340-380`; nenhum evento disparado nos runs auditados |

---

## 2. Resultados por execução

### 2.1 Latência (ms) — traces PDCP via `ue_metrics`

| Run | n | Média | Mediana | P95 | P99 | Máxima |
|---|---:|---:|---:|---:|---:|---:|
| cmf_article_disabled_seed46 | 6.020 | 2,083 | 1,328 | 6,659 | 13,988 | 13,988 |
| cmf_article_priority_service_seed46 | 6.020 | 1,842 | 1,343 | 5,970 | 11,095 | 11,095 |
| cmf_article_priority_energy_seed46 | 6.020 | 1,866 | 1,363 | 6,524 | 11,095 | 12,247 |
| cmf_article_shadow_fig2_feeder_seed46 | 6.020 | 1,472 | 1,345 | 2,400 | 2,614 | 6,893 |
| cmf_article_shadow_fig2_seed46 | 6.020 | 1,872 | 1,328 | 7,769 | 13,176 | 13,176 |
| cmf_article_shadow_seed46 | 6.020 | 1,560 | 1,326 | 3,680 | 6,441 | 6,441 |
| cmf_article_standalone_fig2_pservice_seed46 | 6.020 | 1,686 | 1,346 | 3,897 | 7,237 | 8,680 |
| cmf_nosso_cenario_20261106_seed46 | 6.020 | 2,090 | 1,328 | 9,933 | 13,988 | 13,988 |
| **Média geral (8 runs)** | 6.020 | **1,811** | **1,338** | **5,764** | **9,954** | **10,714** |

### 2.2 Perda de pacotes (%) — TX/RX vs. modelo

| Run | Agregada TX/RX | Por UE (média) | Por UE (máx) | Modelo global (média) |
|---|---:|---:|---:|---:|
| cmf_article_disabled_seed46 | 0,0121 | 0,0312 | 0,2987 | 0,1001 |
| cmf_article_priority_service_seed46 | 0,0145 | 0,0414 | 0,4561 | 0,0992 |
| cmf_article_priority_energy_seed46 | 0,0152 | 0,0465 | 0,4728 | 0,1002 |
| cmf_article_shadow_fig2_feeder_seed46 | 0,0116 | 0,0187 | 0,1705 | 0,1000 |
| cmf_article_shadow_fig2_seed46 | 0,0158 | 0,0524 | 0,5265 | 0,1001 |
| cmf_article_shadow_seed46 | 0,0133 | 0,0382 | 0,5000 | 0,0999 |
| cmf_article_standalone_fig2_pservice_seed46 | 0,0172 | 0,0508 | 0,4504 | 0,1005 |
| cmf_nosso_cenario_20261106_seed46 | 0,0154 | 0,0456 | 0,5232 | 0,0999 |
| **Média geral** | **0,0141** | **0,0406** | **0,4248** | **0,1000** |

> **Distinção crítica:** as colunas "Agregada TX/RX", "Por UE" derivam de contadores do trace PDCP (`pdcp_loss_source=pdcp_real_tx_rx`) — dados do simulador. A coluna "Modelo global" é gerada por `_calculate_packet_loss` com `random.uniform(0.8,1.2)` — **estimativa estocástica, não medição**. Valores da última coluna não devem ser comparados com KPIs de perda reais.

### 2.3 Energia, potência e economia

| Run | `power_percent` médio (comando) | min–max | `power_w` médio | `energy_saving_fraction` | `native_sim_energy_j` |
|---|---:|---:|---:|---:|---|
| cmf_article_disabled_seed46 | 69,78% | 60–100 | 336,31 W | 0,000 | NULL (45/45) |
| cmf_article_priority_service_seed46 | 88,18% | 60–100 | 393,36 W | 0,000 | NULL (44/44) |
| cmf_article_priority_energy_seed46 | 70,67% | 60–100 | 339,07 W | 0,000 | NULL (45/45) |
| cmf_article_shadow_fig2_feeder_seed46 | 100,00% | 100–100 | 430,00 W | 0,288 | NULL (44/44) |
| cmf_article_shadow_fig2_seed46 | 100,00% | 100–100 | 430,00 W | 0,288 | NULL (45/45) |
| cmf_article_shadow_seed46 | 100,00% | 100–100 | 430,00 W | 0,288 | NULL (46/46) |
| cmf_article_standalone_fig2_pservice_seed46 | 100,00% | 100–100 | 430,00 W | 0,288 | NULL (45/45) |
| cmf_nosso_cenario_20261106_seed46 | 86,38% | 60–100 | 387,79 W | 0,000 | NULL (47/47) |
| **Média geral** | **87,99%** | — | **386,74 W** | **0,144** | **indisponível** |

**Consumo total de energia (kJ): NÃO DISPONÍVEL no CMF.**
- `energy_commands.native_sim_energy_j` é NULL em todas as linhas de todos os runs.
- Não existem arquivos `ns3_energy/energyfilecell{2,3,4}.csv` (presentes apenas no ASGARD).
- `energy_reference_source = 'calibrated_model'`, `physical_wattmeter_available = 0`, `absolute_scale_valid = 0` — os watts são derivados de modelo calibrado, não de wattímetro ou trace de energia.
- `Σpower_w` (ex.: 15.134 W em 45 decisões) é a soma de potências instantâneas, **não** integral de energia. Usá-lo como consumo seria invenção — **não é reportado como tal**.

**Distribuição de `TxPowerPercent` no trace (`TasamControlObservations.csv`, run disabled):** 60% → 1.242 amostras (75,8%); 100% → 396 amostras (24,2%). Mínimo = 60%, máximo = 100%, média ≈ 69,7%. Nos runs shadow, 100% em todas as amostras.

> Nota: `energy_saving_fraction = 0,288` nos runs shadow é fração de economia **declarada pelo controlador em modo shadow** (ação não aplicada ao rádio: `power_percent=100%` enquanto o shadow propõe redução). Não é economia realizada medida.

### 2.4 SLA, eventos críticos e conclusão de estágio

| Run | SLA pós-warm-up (proxy) | Falhas SLA (pop. completa) | VEHICLE_CRITICAL | VEHICLE_WARNING | high+medium risk UEs | `is_critical` | ran / ai completion |
|---|---:|---:|---:|---:|---:|---:|---:|
| cmf_article_disabled_seed46 | 1,0000 | 21 | 0 | 0 | 0 | 0 | 1,000 / 0,869 |
| cmf_article_priority_service_seed46 | 1,0000 | 24 | 0 | 0 | 0 | 0 | 1,000 / 0,866 |
| cmf_article_priority_energy_seed46 | 1,0000 | 24 | 0 | 0 | 0 | 0 | 1,000 / 0,870 |
| cmf_article_shadow_fig2_feeder_seed46 | 1,0000 | 25 | 0 | 0 | 0 | 0 | 1,000 / 1,000 |
| cmf_article_shadow_fig2_seed46 | — | — | 0 | 0 | 0 | 0 | 1,000 / 1,000 |
| cmf_article_shadow_seed46 | — | — | 0 | 0 | 0 | 0 | 1,000 / 1,000 |
| cmf_article_standalone_fig2_pservice_seed46 | — | — | 0 | 0 | 0 | 0 | 1,000 / 1,000 |
| cmf_nosso_cenario_20261106_seed46 | — | — | 0 | 0 | 0 | 0 | 1,000 / 0,872 |

- **SLA Compliance** é proxy do comparador (`compare_cmf_article_kpis.py`), pesos camera 0,35 / vehicle 0,35 / sensor 0,20 / background 0,10 — não é o SLA publicado no artigo.
- **VEHICLE_CRITICAL / VEHICLE_WARNING:** nenhuma ocorrência nos logs ou campos dos runs auditados (busca literal nos arquivos retornou 0). O avaliador `src/vehicle_policy_runtime.py:340-380` existe e está instrumentado, mas não disparou.
- **At-risk UEs:** zero em todos os snapshots (`high_risk_vehicles=0`, `medium_risk_vehicles=0`, `is_critical=0`).

---

## 3. Execução (runs, seeds, UEs, duração)

| Parâmetro | Valor |
|---|---|
| Runs auditados | 8 (campanha `seed46`, fase 2026-11-06 a 2026-11-16) |
| Fase | `finished` em todos |
| Duração wall-clock | 607,4 – 608,5 s (~10 min) |
| Duração simulada (`ue_metrics.sim_time_s`) | 0,2 – 22,8 s (janela comum dos runs; ver ressalva) |
| Seed | 46 em todos os runs listados |
| UEs | 20 por run (3 câmeras, 12 sensores, 5 veículos) |
| Células | 3 DUs (`cell_id` 2, 3, 4) — `E2NodeManifest.json` |
| Amostras por run | 6.020 linhas `ue_metrics`; 301 linhas `extended_metrics`; ~4.400–4.560 linhas `DlPdcpStats.txt`; 301 snapshots app2/app3 |
| Decisões por run | 43–47 (painel principal); 17–18 nos runs de validação econômica |
| Estilos de controle | `disabled` (baseline CMF), `priority_service` (MRO), `priority_energy` (MLB), `shadow*` (sombra/fig2), `nosso_cenario` |

---

## 4. Qualidade dos dados e limitações

| KPI | Origem | Natureza | Confiança | Limitação principal |
|---|---|---|---|---|
| Latência (média/mediana/P95/P99/máx) | trace PDCP → `ue_metrics.latency_us`, `pdcp_provenance='pdcp_real'`, `latency_is_proxy=0` | **Simulada** (evento ns-3) | Alta para a simulação | "pdcp_real" = real do simulador, não medição de rede real |
| Perda por UE / agregada | contadores `nTxPDUs`/`nRxPDUs` do trace PDCP | **Simulada** | Alta | nTx−nRx assume que toda perda é detectável no PDCP |
| Perda global | `_calculate_packet_loss` (`random.uniform`) | **Modelo estocástico** | Baixa | Não usar como medição |
| Energia (kJ) | ausente (`native_sim_energy_j=NULL`, sem `energyfilecell*`) | **Indisponível** | — | Impossível sem novas simulações; não estimar |
| Potência `%` | `energy_commands.power_percent`, `TasamControlObservations.TxPowerPercent` | **Simulada / calibrada** (`calibrated_model`) | Alta como valor de controle | Watt derivado de modelo, não wattímetro |
| Economia `%` | `decisions_history.energy_saving_fraction` | **Declarada pelo controlador (proxy)** | Média | 0,288 nos runs shadow é intenção, não economia medida |
| SLA `%` e falhas | proxy do comparador | **Proxy calculado** | Média | Fórmula própria, não a do artigo |
| VEHICLE_CRITICAL/WARNING, risco | `vehicle_policy_runtime.py`, `app3_snapshots` | **Simulada (zero eventos)** | Alta como ausência | Ausência de estímulo/instrumentação ≠ bom desempenho |
| Stage completion | `resource_allocation_history` | **Simulada** | Alta | Nomes de estágio específicos do CMF |

**Limitações gerais:**
1. Todo o tráfego é sintético (`UdpClientHelper`, tamanhos/intervalos fixos em `Energy_saving_with_cell_utilization_scenario.cc:1359-1364,2208-2240`); mobilidade é `ConstantPosition`/`ConstantVelocity`; `carla_state/` está vazio — não há dados reais reproduzidos.
2. As janelas simuladas (0,2–22,8 s) e wall-clock (~608 s) não são convertíveis entre si; Kafka/Influx usam relógio wall, traces PDCP usam tempo simulado.
3. O CSV de evento do artigo (`ArticleKpi*Trace.csv`) existe apenas em 2 runs e está vazio; handovers/ping-pongs não entram neste relatório.
4. Não há energia integrada, wattímetro ou trace de energia no CMF — qualquer conversão W→J exigiria suposição temporal não documentada.

---

## 5. Conclusão

Os 8 runs CMF auditados fornecem, com alta fidelidade ao simulador, latência e perda TX/RX por UE, potência de controle e contadores de SLA/risco. A média geral de latência é **1,811 ms** (mediana 1,338 ms, P95 5,764 ms, P99 9,954 ms, máxima 10,714 ms) e a perda agregada TX/RX é **0,0141%** (máxima por UE 0,4248%). A potência média de comando é **87,99%** (intervalo 60–100%).

**Não é possível reportar consumo de energia (kJ)** no CMF: não há trace de energia nem campo `native_sim_energy_j` preenchido. A economia de 28,8% nos runs shadow é intenção declarada pelo controlador, não economia medida. A perda global de ~0,10% é modelo estocástico e deve ser mantida separada da perda medida (~0,014%). VEHICLE_CRITICAL, VEHICLE_WARNING e UEs em risco são zero em todos os runs — ausência de eventos no cenário, não evidência de superioridade.

Este relatório é snapshot de leitura; recomenda-se, para comparação com outro experimento, usar apenas os KPIs com origem rastreável e definição equivalente: latência, perda TX/RX e potência — e documentar explicitamente a ausência de energia e a natureza dos proxies.
