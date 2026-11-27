# Relatório Final — Campanha CMF com E2SM-RC corrigido (19/11/2026)

## 1. Resultado executivo

A correção E2SM-RC do `xapp_energy_saver` foi validada em campanha completa. **Pela primeira vez, o CMF reduziu efetivamente a potência TX do rádio e obteve economia de energia mensurável.**

| Métrica | Campanha 17/11 (E2 inativo) | Campanha 19/11 (E2 corrigido) |
|---|---|---|
| Economia média vs. ref100 | **0,0% (não demonstrada)** | **4,52% ± 2,56% (medida)** |
| Potência média aplicada | 100% (30 dBm, TxId=0) | 85,55% ± 10,72% (TxId > 0) |
| Consumo CMF médio | 336,984 kJ (seed 46) | 321,75 ± 8,42 kJ |
| SLA | 15/15 (veículos não avaliados) | 15/15 em todos os seeds |

---

## 2. Configuração experimental (idêntica a 17/11)

| Parâmetro | Valor |
|---|---|
| simTime | 120 s simulados |
| Warm-up / janela | 18 s / [18, 120] s |
| UEs / DUs | 20 (3 câmeras, 12 sensores, 5 veículos) / 3 (cell_id 2,3,4) |
| Seeds | 43, 46, 47 (pareados CMF × ref100) |
| Tráfego | câmera 1000 B/320 µs; veículo 800 B/4000 µs; background 128 B/10000 µs |
| Rádio | mmWave, 100 MHz, 2–4 m/s |
| Perfil | `drl_article_v1` |
| ref100 | ns-3 direto, `--fixedTxPowerPercent=100`, sem RIC/rApp (como em 17/11) |

### Isolamento das 6 execuções paralelas
Cada braço teve `STATE_DIR`, sockets Unix, portas SCTP E2 (term/xApp/local), portas TCP de apps e logs próprios. RIC, xApps, rApp e `csv_to_metrics` operaram em portas distintas. Dashboard, push Influx, CARLA e Apps HTTP foram desabilitados (não afetam os KPIs derivados de `DlPdcpStats.txt`/`energyfilecell*.csv`).

---

## 3. Evidências de atuação real do controle

Em **todos os três braços CMF**:

| Evidência | Seed 43 | Seed 46 | Seed 47 |
|---|---|---|---|
| Comandos recebidos pelo xApp (ACK socket) | ✅ | ✅ | ✅ |
| `E2SM-RC tx ... success=1` no xApp | ✅ | ✅ | ✅ |
| `sending E2 control request` no RIC | ✅ | ✅ | ✅ |
| `TA-SAM energia: ... (modelo causal atualizado)` no ns-3 | ✅ | ✅ | ✅ |
| `PowerTransactionId > 0` | ✅ (2 TxIds) | ✅ (4 TxIds) | ✅ (4 TxIds) |
| `TxPowerPercent` acompanha comando | 60/100 | 60/90/100 | 60/90/100 |
| `TxPowerDbm` coerente | 27,78 / 30 | 27,78 / 29,54 / 30 | 27,78 / 29,54 / 30 |
| Watchdog retorno a FULL_POWER | ✅ | ✅ | ✅ |

Em **todos os três braços ref100**: `PowerTransactionId = 0`, `TxPowerPercent = 100`, `TxPowerDbm = 30` — potência fixa confirmada.

> ⚠️ **Duas tentativas anteriores foram descartadas** e seus dados preservados em `energy.failed_port_*` / `energy.failed_xorder_*`:
> 1. `xapp_energy_saver` ignorava `-x` e conectava sempre na porta 36422 (braços 46/47 recebiam ACK do RIC errado). Corrigido em `src/rapp_xapp_manager.py` repassando `-x` ao energy_saver.
> 2. `-x` era ignorado quando vinha **depois** de `-c/-p` (o config reaplicava o default 36422). Corrigido colocando `-x` **antes** de `-c/-p`.

---

## 4. Seis KPIs — resultados por seed

| Seed | Braço | Energia (kJ) | Potência aplicada (%) | Potência comandada (%) | Lat. média (ms) | Lat. P95 (ms) | Perda agreg. (%) | SLA (avaliáveis/conformes/violações) | Economia (%) |
|---|---|---|---|---|---|---|---|---|---|
| 43 | CMF | 315,339 | 73,33 | 63,57 | 1,0480 | 1,2478 | 0,020994 | 15/15/0 | **6,4864** |
| 43 | ref100 | 337,211 | 100 | — | 1,0480 | 1,2478 | 0,020994 | 15/15/0 | — |
| 46 | CMF | 318,636 | 90,00 | 65,59 | 1,0508 | 1,2617 | 0,016596 | 15/15/0 | **5,4447** |
| 46 | ref100 | 336,984 | 100 | — | 1,0508 | 1,2617 | 0,016596 | 15/15/0 | — |
| 47 | CMF | 331,284 | 93,33 | 67,31 | 1,0473 | 1,2401 | 0,020496 | 15/15/0 | **1,6161** |
| 47 | ref100 | 336,726 | 100 | — | 1,0473 | 1,2401 | 0,020496 | 15/15/0 | — |

### Latência completa (ms)

| Seed | Braço | Média | Mediana | P95 | P99 | Máximo |
|---|---|---|---|---|---|---|
| 43 | CMF/ref | 1,048014 | 1,009100 | 1,247752 | 1,956065 | 18,0839 |
| 46 | CMF/ref | 1,050807 | 1,017410 | 1,261680 | 1,456145 | 17,3562 |
| 47 | CMF/ref | 1,047319 | 1,009260 | 1,240098 | 1,534903 | 17,9248 |

CMF e ref100 têm **latência e perda idênticas** em todos os seeds — a redução de potência (60–90%) não degradou nem melhorou esses KPIs na janela avaliada.

### Perda (%)

| Seed | Agregada | Média por UE | Máx por UE | TX/RX PDUs |
|---|---|---|---|---|
| 43 | 0,020994 | 0,108971 | 0,637818 | 1.205.090 / 1.204.837 |
| 46 | 0,016596 | 0,088400 | 0,549504 | 1.205.090 / 1.204.890 |
| 47 | 0,020496 | 0,099452 | 0,578942 | 1.205.090 / 1.204.843 |

### SLA por serviço (todos os seeds, CMF e ref100)
- **Câmeras (IMSI 1–3):** 3/3 conformes (latência ≤ 80 ms, throughput ≥ 25 Mbps).
- **Sensores (IMSI 4–15):** 12/12 conformes (latência ≤ 500 ms, perda ≤ 5%).
- **Veículos (IMSI 16–20):** 5 UEs **não avaliados** — sem limite formal no config do CMF. Não contados como conformes.
- **Total:** 15/15 avaliáveis, 0 violações.

---

## 5. Agregação entre as três seeds

| KPI | CMF (média ± DP) | ref100 (média ± DP) |
|---|---|---|
| 1. Economia de energia | **4,5157% ± 2,5646%** (min 1,62%, max 6,49%) | n/a |
| 2. Consumo (kJ) | 321,753 ± 8,417 | 336,974 ± 0,243 |
| 3. Latência média (ms) | 1,0487 ± 0,0018 | idêntico |
| 3. Latência P95 (ms) | 1,2498 ± 0,0109 | idêntico |
| 3. Latência P99 (ms) | 1,6490 ± 0,2688 | idêntico |
| 3. Latência máx (ms) | 17,7883 ± 0,3826 | idêntico |
| 4. Perda agregada (%) | 0,0194 ± 0,0024 | idêntico |
| 4. Perda média/UE (%) | 0,0989 ± 0,0103 | idêntico |
| 4. Perda máx/UE (%) | 0,5888 ± 0,0450 | idêntico |
| 5. Potência aplicada (%) | 85,55 ± 10,72 | 100,00 ± 0,00 |
| 6. SLA | 15/15, 0 violações | 15/15, 0 violações |

---

## 6. Comparação com a campanha anterior (17/11)

| Aspecto | 17/11 | 19/11 |
|---|---|---|
| E2SM-RC gerado | ❌ não | ✅ sim, 3 células |
| PowerTransactionId | 0 | > 0 (2–4 transações/seed) |
| TxPowerDbm | 30 fixo | 27,78 / 29,54 / 30 |
| Potência aplicada | 100% | 73–93% |
| Economia | 0,0% (não demonstrada) | 1,62–6,49% (medida) |
| Latência/perda/SLA | idênticos CMF≡ref | idênticos CMF≡ref |

**Interpretação:** a diferença entre campanhas é integralmente atribuível à correção do caminho de atuação E2. Como latência, perda e SLA são idênticos entre CMF e ref100 dentro de cada seed, a economia obtida não teve custo mensurável nesses KPIs na janela de 102 s. Isso é consistente com o fato de o CMF operar com folga de SLA (margem enorme: latência ~1 ms vs. limite de 80/500 ms).

**Limitação:** a economia varia bastante entre seeds (1,6% a 6,5%) porque o rApp decidiu níveis de potência diferentes em cada execução (comandada média 63–67%, aplicada 73–93%). O DP de 2,56 p.p. reflete essa variabilidade decisória, não ruído de medição. Não é possível afirmar superioridade estatística com apenas 3 seeds pareados; a tendência é claramente positiva.

---

## 7. Arquivos gerados

- `runs_cmf_campaign_20261118_e2fix/{cmf,ref100}_seed{43,46,47}/` — traces, logs, DBs e evidências (incluindo tentativas descartadas preservadas).
- `results_cmf_campaign_20261118_e2fix/kpis/*_kpis.json` — KPIs extraídos por braço.
- `results_cmf_campaign_20261118_e2fix/sla_por_servico_*.csv` — SLA por IMSI.
- `results_cmf_campaign_20261118_e2fix/kpis_consolidados_e2fix.csv` — tabela consolidada.
- `results_cmf_campaign_20261118_e2fix/RELATORIO_FINAL.md` — este relatório.
- Scripts: `run_cmf_arm.sh`, `run_all_parallel.sh`, `rerun_cmf_arms.sh`, `analyze_sla.py`.

**Campanhasanteriores (`runs_cmf_campaign_20261117/`, `results_cmf_campaign_20261117/`) não foram modificadas.**

## 8. Mudanças de código necessárias durante a campanha

1. `flexric/examples/xApp/c/energy_saver/xapp_energy_saver.c` — fix E2SM-RC (já feito na etapa anterior, recompilado).
2. `src/rapp_xapp_manager.py` — `-x` repassado ao `energy_saver`, colocado antes de `-c/-p`. Backup: `src/rapp_xapp_manager.py.bak_cmf_e2fix_20261119`.

Nenhuma alteração em configs, cenário ns-3, limites de SLA ou definições de KPI.
