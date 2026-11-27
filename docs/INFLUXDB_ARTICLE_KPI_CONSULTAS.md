# Consultas InfluxDB — os 6 KPIs do artigo (Adamczyk & Kliks, Fig. 6)

Referência para consultar no InfluxDB v1 (`db=influx`) os KPIs do artigo
"Conflict Mitigation Framework and Conflict Detection in O-RAN Near-RT RIC",
sobre os dados do GreenRAN. As consultas usam autenticação Basic
(`GREENRAN_INFLUXDB_USER`/`GREENRAN_INFLUXDB_PASSWORD` ou `secrets.env`;
`scripts/sync_greenran_ue_metrics_to_influx.py::_influx_write_headers`).

Protocolo do artigo: comparar braços **pós-warm-up** (descartar os
primeiros 15% do run — artigo descarta 150 s de 1.000 s) e olhar
**deltas relativos** entre braços (o cenário GreenRAN é 3 DUs de
controle de potência, não 19 BSs com 380 UEs móveis).

## Fonte dos eventos

O cenário ns-3 da campanha
(`ns-O-RAN-flexric/mmwave-LENA-oran/scratch/Energy_saving_with_cell_utilization_scenario.cc`,
callbacks `WriteArticleKpi*`, linhas 115–172) escreve por run:

| Arquivo (`<run>/ns3_traces/`) | Evento do artigo | Trace source RRC |
|---|---|---|
| `ArticleKpiRlfTrace.csv` | Radio Link Failure | `LteUeRrc`/`MmWaveUeRrc::RadioLinkFailure` |
| `ArticleKpiRrcRejectTrace.csv` | Call Blockage | `LteEnbRrc::ConnectionRejected` |
| `ArticleKpiHandoverTrace.csv` | Handover | `LteEnbRrc::HandoverEndOkDetails` |

Ingestão: `scripts/sync_greenran_ue_metrics_to_influx.py` publica na
measurement **`greenran_article_kpi_events`** (idempotente por
timestamp determinístico: âncora `wall_clock_status.json.started_at` +
`TimeSeconds`; re-execuções sobrescrevem o mesmo ponto). Tag `run_id`
= nome do diretório do run (override: `--run-id`). Ping-pong é derivado
(A→B→A por IMSI, handovers consecutivos) como `event=ping_pong` com
`window_s` = Δt (o artigo não publica a janela; filtre por ela conforme
a sua definição). Linhas malformadas são contadas e puladas — eventos
nunca são fabricados; CSV vazio → zero pontos.

Ingestão manual de um run (não executa simulação):

```bash
python3 scripts/sync_greenran_ue_metrics_to_influx.py \
  --db runs/<run>/rapp_data_lake.db --article-kpi-events-only [--run-id <nome>]
```

## 1. Mean BS Load ✅ dado contínuo real

Per-cell DL PRB usage do evidence nativo (`du-cell-*.txt:dlPrbUsage`):

```influxql
SELECT mean("dl_prb_usage_pct") FROM "greenran_cell_metrics"
WHERE $time_filter GROUP BY "cell"
-- média simples entre células ≈ "base station load" do artigo
```

Alternativa por decisão (proxy de alocação, usado pela campanha CMF):
`decisions_history.utilization_ratio` (SQLite) — população pós-warm-up.

## 2. Mean User Satisfaction ✅ proxy ponderado (validado)

PDCP real por UE com tag `service` ∈ `camera|vehicle|sensor|background`:

```influxql
-- fração de amostras dentro do SLA por serviço (ex.: camera)
SELECT count("throughput_mbps") AS ok
FROM "greenran_ue_metrics"
WHERE $time_filter AND run... -- ver nota abaixo
```

Fórmula implementada em `scripts/compare_cmf_article_kpis.py:28-51`:
camera 0,35 (≥25 Mbps e ≤100 ms); vehicle 0,35 (≤20 ms e perda ≤1%);
sensor 0,20 (≤500 ms e ≤5%); background 0,10 (P95 ≤2 s, perda ≤10%).
O comparador SQLite é a referência autoritativa; o InfluxDB permite
drill-down por UE/célula (`greenran_ue_metrics`, tags `service`,`ue`).

## 3. Call Blockages (CBs) — evento real

```influxql
SELECT count("imsi") FROM "greenran_article_kpi_events"
WHERE run_id = '<run>' AND event = 'rrc_reject' AND $time_filter
```

## 4. Radio Link Failures (RLFs) — evento real

```influxql
SELECT count("imsi") FROM "greenran_article_kpi_events"
WHERE run_id = '<run>' AND event = 'rlf' AND $time_filter
-- SINR do momento da falha: mean("sinr")
```

## 5. Number of Handovers — evento real

```influxql
SELECT count("imsi") FROM "greenran_article_kpi_events"
WHERE run_id = '<run>' AND event = 'handover' AND $time_filter
-- por UE: GROUP BY "ue"? — imsi é campo: GROUP BY time(1s) ou consulta
-- por IMSI via WHERE imsi = <n>
```

## 6. Ping-Pong Handovers — derivado (A→B→A por IMSI)

```influxql
SELECT count("imsi") FROM "greenran_article_kpi_events"
WHERE run_id = '<run>' AND event = 'ping_pong' AND $time_filter
-- com janela de tempo (ex.: Δt ≤ 2 s):
-- ... AND "window_s" <= 2
```

## Braços pós-warm-up (protocolo do artigo)

Os eventos não carregam fase; aplique a janela por tempo do run:
o evento em `time` = `started_at + TimeSeconds`, então o warm-up de
15% de um run de 600 s é `[started_at, started_at + 90 s)`:

```influxql
SELECT count("imsi") FROM "greenran_article_kpi_events"
WHERE run_id = '<run>' AND event = 'handover'
  AND time >= '<started_at ISO>' AND time < '<started_at ISO>' + 90s
```

## Comparação entre braços

```influxql
SELECT count("imsi") FROM "greenran_article_kpi_events"
WHERE event = 'handover' AND $time_filter GROUP BY "run_id"
```

## Limitações

1. **Cardinalidade/integridade**: run_id sem tag de imsi — contagens por
   UE exigem `WHERE imsi = <n>` (campo). Cardinalidade da série =
   nº runs × 4 eventos (proposital).
2. **Runs anteriores a 2026-11-16** não possuem os traces (binário
   antigo do cenário) — eventos desses runs não são recuperáveis.
3. **Timestamp de fallback**: sem `wall_clock_status.json`, a âncora é
   o mtime do trace (precisão de segundos; determinístico por run).
4. **Ping-pong**: sem janela publicada no artigo; `window_s` é
   registrado para o consumidor decidir.
5. **A ausência de eventos não valida o mecanismo** — o cenário atual
   (controle de potência, UEs estáticos + veículos) gerou 0 eventos nos
   runs existentes; os contadores são honestamente zero.
6. **Não deletar dados de run real**: só remova séries com run_id de
   self-check (`DELETE ... WHERE run_id = '<id>'`).
