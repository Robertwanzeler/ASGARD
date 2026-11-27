# Relatório Técnico — Campanha CMF 2026-11-17 (seis KPIs, sem proxies)

**Data:** 2026-11-17
**Escopo:** campanha CMF isolada, seed 46, 120 s simulados, janela de avaliação [18, 120] s.
**Natureza:** execução real do simulador ns-3 com instrumentação nativa validada; nenhum valor ausente foi estimado.

---

## 1. Resultado executivo

A campanha foi executada com sucesso e produziu medições válidas dos seis KPIs. **Porém, a economia de energia do CMF não pôde ser demonstrada:** o controlador decidiu reduções de potência, mas o comando não chegou ao rádio — `PowerTransactionId` permaneceu 0 e `TxPowerDbm` permaneceu em 30 dBm (nominal) em todas as 5.286 amostras. Consequentemente, **CMF e a referência estática de 100% produziram resultados idênticos** (336,984 kJ; latência e perda iguais).

Isso **não é um resultado de desempenho do CMF** — é uma limitação do caminho de atuação E2 (xapp → RIC → ns-3) neste ambiente, documentada abaixo. Os demais cinco KPIs são medições diretas dos traces e estão válidos.

---

## 2. Configuração experimental

| Parâmetro | Valor |
|---|---|
| simTime | 120 s (tempo simulado) |
| Warm-up | 18 s |
| Janela de avaliação | [18, 120] s |
| DUs/células | 3 (cell_id 2, 3, 4) |
| UEs | 20 (3 câmeras, 12 sensores, 5 veículos) |
| Seed | 46 (RNG real via `RngSeedManager::SetSeed`) |
| Referência | potência fixa 100% (`--fixedTxPowerPercent=100`), mesmo cenário/tráfego/seed, sem E2 |
| Tráfego | `UdpClientHelper`: câmera 1000 B/320 µs; veículo 800 B/4000 µs; background 128 B/10000 µs |
| Rádio/canal | mmWave, `bandwidthMHz=100`, velocidades UE 2–4 m/s — idênticos entre execuções |
| Duração real | ~65 min por execução (executadas em paralelo) |

**Nota sobre seeds 43 e 47:** não foram executadas. A taxa de ~0,04 s simulados/s real torna cada execução de 120 s inviável em sequência; por decisão do usuário, priorizou-se seed 46 com sua referência pareada.

---

## 3. Instrumentação e alterações no código

### 3.1 Cenário ns-3
Arquivo: `ns-O-RAN-flexric/mmwave-LENA-oran/scratch/Energy_saving_with_cell_utilization_scenario.cc`
Backup original: `Energy_saving_with_cell_utilization_scenario.cc.orig_cmf_campaign_20261117`

1. **`--seed=<n>`**: `cmd.AddValue("seed", ...)`, aplicado com `RngSeedManager::SetSeed(cmdfCampaignSeed)` e `SetRun(1)` após `cmd.Parse()`.
2. **Snapshot de energia em t = 18 s**: `Simulator::Schedule(Seconds(18.0), &EnergyConsumptionSnapshot, ...)` — permite integrar a janela [18,120] sem interpolação.

Binário recompilado: `build-v9-optimized/scratch/ns3.42-Energy_saving_with_cell_utilization_scenario-optimized`.

### 3.2 Gerenciador de xApps
Arquivo: `src/rapp_xapp_manager.py`
Backup: `src/rapp_xapp_manager.py.orig_cmf_campaign_20261117`

`build_xapp_command()` não passa mais `-x` ao `energy_saver`: o build legado em `flexric/build_e2ap_v1` não aceita essa flag e o processo morria com `invalid option -- 'x'`. Validado: o xapp agora inicializa (`[xApp]: Initializing ...`, porta 36422) sem erro.

> Observação: o arquivo já continha alterações pré-existentes (não commitadas) relacionadas a `tasam_actuator`; a mudança desta campanha foi apenas o ramo `if xapp_name != "energy_saver"` em `build_xapp_command`.

### 3.3 Script e ferramentas novos (somente leitura/processamento)
- `scripts/run_cmf_campaign_seed46.sh` — cópia adaptada do wrapper (injeta `--seed`, `--enableEnergyCsvDump`, `--energyOutputDir`, binário optimized).
- `results_cmf_campaign_20261117/extract_kpis.py` — extrator dos seis KPIs.
- `results_cmf_campaign_20261117/build_csv.py` — consolidador dos CSVs.

Nenhum arquivo de resultados antigo foi modificado.

---

## 4. Metodologia e fórmulas

| KPI | Fonte (arquivo/campo) | Fórmula | Natureza |
|---|---|---|---|
| 1. Consumo (kJ) | `energyfilecell{2,3,4}.csv` → `NetEnergy` | `Σ_cells [NetEnergy(119,9) − NetEnergy(18)] / 1000` | **Medido** do modelo de energia nativo (J) |
| 2. Economia (%) | comparação CMF vs. ref 100% | `(E_ref − E_cmf)/E_ref × 100` | **Não demonstrada** (0,0% — ver §6) |
| 3. Latência (ms) | `DlPdcpStats.txt` → `delay` | `delay_s × 1000`; média, mediana, P95, P99, máx em [18,120] | **Medido** do trace PDCP |
| 4. Perda (%) | `DlPdcpStats.txt` → `nTxPDUs`, `nRxPDUs` | agregada `(Σtx−Σrx)/Σtx×100`; por UE `(tx−rx)/tx×100` | **Medido** de contadores TX/RX |
| 5. Potência aplicada (%) | `TasamControlObservations.csv` → `TxPowerDbm`, `PowerTransactionId`; `energyfilecell` → `TxPowerPercent` | média/mín/máx; `TxPowerDbm` convertido de 30 dBm nominal | **Medido** (PHY e modelo) |
| 6. SLA (%) | limites formais de `config/greenran_fixed_scenario.json` | câmera ≤80 ms, ≥25 Mbps; sensor ≤500 ms, perda ≤5% | **Medido**; veículos sem limite formal |

**SLA — limites formais disponíveis:**
- Câmeras (IMSI 1–3): `latency_violation_ms=80`, `throughput_target_mbps=25`.
- Sensores (IMSI 4–15): `latency_limit_ms=500`, `packet_loss_limit_percent=5`, `delivery_target_percent=95`.
- Veículos (IMSI 16–20): **sem limites formais no config do CMF** (`greenran_v2x_sla_floor.json` tem `scope=asgard_only_new_pilot`). Conforme decisão do usuário, **não foi inventado limite**; SLA reportado apenas para câmeras e sensores.

---

## 5. Resultados por execução

### 5.1 Energia (janela [18, 120] s)

| Célula | NetEnergy @18 s (J) | NetEnergy @119,9 s (J) | Δ (J) | TxPowerPercent | ModelTxPowerPercent |
|---|---:|---:|---:|---:|---:|
| 2 | 32.892,2 | 218.929,0 | 186.036,8 | 100 | 100 |
| 3 | 12.632,2 | 83.322,8 | 70.690,6 | 100 | 100 |
| 4 | 14.767,8 | 95.024,4 | 80.256,6 | 100 | 100 |
| **Total** | — | — | **336.984,0 J = 336,984 kJ** | 100 | 100 |

**CMF:** 336,984 kJ. **Referência 100%:** 336,984 kJ. **Economia realizada: 0,0%.**

### 5.2 Latência (trace PDCP, n = 20.400 amostras)

| Execução | Média (ms) | Mediana | P95 | P99 | Máxima |
|---|---:|---:|---:|---:|---:|
| CMF seed46 | 1,051 | 1,017 | 1,262 | 1,456 | 17,356 |
| Ref. 100% seed46 | 1,051 | 1,017 | 1,262 | 1,456 | 17,356 |

### 5.3 Perda de pacotes (contadores TX/RX)

| Execução | Agregada | Por UE (média) | Por UE (máx) | TX packets | RX packets |
|---|---:|---:|---:|---:|---:|
| CMF seed46 | 0,0166% | 0,0884% | 0,5495% | 1.205.090 | 1.204.890 |
| Ref. 100% seed46 | 0,0166% | 0,0884% | 0,5495% | 1.205.090 | 1.204.890 |

> A perda **global estocástica** (`extended_metrics.global_packet_loss_rate`, gerada por `random.uniform`) **não foi utilizada** em nenhum cálculo deste relatório.

### 5.4 Potência aplicada — três sinais independentes

| Sinal | CMF seed46 | Ref. 100% | Interpretação |
|---|---|---|---|
| `PowerTransactionId` (TasamControlObservations) | 0 em 5.286 amostras | 0 em todas | nenhuma transação de potência chegou ao rádio via E2 |
| `TxPowerDbm` (PHY) | 30 dBm em todas | 30 dBm | potência física inalterada (nominal = 30 dBm) |
| `TxPowerPercent` / `ModelTxPowerPercent` (energyfile) | 100 / 100 | 100 / 100 | modelo nativo reporta 100% |
| Potência **comandada** pelo rApp (`energy_commands.power_percent`) | 90% médio (min 60, max 100) em 217 comandos | 100% | decisão do controlador **não** refletida no rádio |

**Conclusão sobre potência:** há uma discrepância explícita entre o que o controlador **comanda** (90% médio) e o que o rádio **aplica** (100%). Conforme solicitado, as duas séries são reportadas separadamente. O valor autoritativo de potência aplicada é 100%.

### 5.5 SLA por serviço (calculado a posteriori, sem novas simulações)

Ferramenta: `results_cmf_campaign_20261117/analyze_sla.py` (somente leitura).
CSVs: `sla_por_servico_cmf_seed46_final.csv` e `sla_por_servico_ref100_seed46.csv` (20 IMSIs cada).

Fórmulas por IMSI na janela [18,120] s:
- latência média = `mean(delay_s × 1000)`;
- perda = `(nTxPDUs − nRxPDUs)/nTxPDUs × 100`;
- throughput = `RxBytes × 8 / (janela_s × 10⁶)` Mbps.

| Serviço | IMSIs | Limites formais | CMF (lat / perda / TP) | Ref. 100% (lat / perda / TP) | Cumprimento |
|---|---|---|---|---|---|
| Câmera | 1–3 | ≤80 ms, ≥25 Mbps | 0,867 ms / 0,0019% / 25,73 Mbps | idêntico | **3/3 (100%)** |
| Sensor | 4–15 | ≤500 ms, perda ≤5% | 1,133 ms / 0,1439% / 0,13 Mbps | idêntico | **12/12 (100%)** |
| Veículo | 16–20 | **sem limite formal no config CMF** | 5 UEs avaliados, sem limite | idêntico | **não avaliado** |

**Global (câmeras + sensores): 15/15 UEs em conformidade (100%) em ambos os braços.** Violações reais: **0**. O SLA foi calculado com limites formais de `config/greenran_fixed_scenario.json`, **não** com o proxy do comparador. Para veículos não existe limite formal no CMF (`greenran_v2x_sla_floor.json` é `asgard_only_new_pilot`), portanto nenhum limite foi inventado.

---

## 6. Limitação crítica: economia não demonstrada

A correção do `-x` no `rapp_xapp_manager.py` permitiu que o `xapp_energy_saver` **iniciasse** (0 erros de flag, conectado ao RIC na porta 36422). Contudo, ao longo de toda a execução:

- o rApp permaneceu vivo (165 decisões),
- o xapp energy reportou `Ação: [FULL_POWER]` e `Comandos recebidos: 0`,
- `PowerTransactionId` = 0 e `TxPowerDbm` = 30 dBm em 5.286 amostras,
- o consumo foi **idêntico** ao da referência estática.

Portanto, **o comando de redução de potência não percorreu o caminho xapp → RIC → E2 → ns-3**. Possíveis causas (não confirmadas nesta campanha): build legado do `xapp_energy_saver` sem suporte ao protocolo de atuação E2 usado pelo rApp; ausência de subscrição/ACK; ou incompatibilidade entre o modo de transporte do rApp e o xapp.

**Não há medição de economia para reportar.** O valor 0,0% no CSV é o resultado direto da comparação `E_cmf == E_ref`, não uma estimativa.

---

## 7. Qualidade dos dados

| KPI | Origem | Natureza | Confiança |
|---|---|---|---|
| Consumo (kJ) | `energyfilecell*.csv` (`NetEnergy`) | simulada (modelo nativo) | **Alta** — amostra exata em 18 s e 119,9 s |
| Latência | `DlPdcpStats.txt` (`delay`) | simulada (trace PDCP) | **Alta** — 20.400 amostras na janela |
| Perda | `DlPdcpStats.txt` (`nTxPDUs`/`nRxPDUs`) | simulada (contadores) | **Alta** — 1,2 M PDUs contados |
| Potência aplicada | `TasamControlObservations.csv` + `energyfilecell*.csv` | simulada (PHY + modelo) | **Alta** — 5.286 amostras coerentes |
| Economia | comparação CMF vs. ref | **não demonstrada** | **Baixa** — ver §6 |
| SLA | limites formais + trace PDCP | simulada | **Alta** para câmera/sensor (15/15); veículos sem limite formal |

Todo o tráfego é sintético (`UdpClientHelper`) e a mobilidade é programada — nenhum dado real reproduzido. Isso é inerente ao cenário e já documentado em auditorias anteriores.

---

## 8. Arquivos gerados

| Arquivo | Conteúdo |
|---|---|
| `runs_cmf_campaign_20261117/cmf_seed46_final/` | traces e DB do CMF (tentativa final, rApp ativo) |
| `runs_cmf_campaign_20261117/ref100_seed46/` | traces da referência 100% |
| `results_cmf_campaign_20261117/cmf_seed46_final_kpis.json` | KPIs extraídos do CMF |
| `results_cmf_campaign_20261117/ref100_seed46_kpis.json` | KPIs extraídos da referência |
| `results_cmf_campaign_20261117/kpis_consolidados.csv` | tabela consolidada |
| `results_cmf_campaign_20261117/kpis_consolidados_com_economia.csv` | consolidado com coluna de economia (0,0%) |
| `results_cmf_campaign_20261117/sla_por_servico_cmf_seed46_final.csv` | SLA por IMSI — CMF |
| `results_cmf_campaign_20261117/sla_por_servico_ref100_seed46.csv` | SLA por IMSI — referência 100% |
| `results_cmf_campaign_20261117/analyze_sla.py` | analisador de SLA (somente leitura) |
| `results_cmf_campaign_20261117/RELATORIO_CAMPANHA_CMF_20261117.md` | este relatório |

Diretórios das tentativas intermediárias (`cmf_seed46`, `cmf_seed46_fixed`, `cmf_seed46_fixed2`) foram preservados, não sobrescritos.

---

## 9. Comandos utilizados

```bash
# Compilação (com seed + snapshot em 18 s)
cd /home/robert/orange_nuclear/ns-O-RAN-flexric/mmwave-LENA-oran && ./ns3 build

# Referência 100% (sem RIC)
build-v9-optimized/scratch/ns3.42-Energy_saving_with_cell_utilization_scenario-optimized \
  --seed=46 --simTime=120 --ueCount=20 --cameraUeCount=3 --vehicleUeCount=5 \
  --mmWaveEnbNodes=3 --fixedTxPowerPercent=100 --enableTraces=1 \
  --enableEnergyCsvDump=1 --energyOutputDir=$D/energy \
  --e2TermIp=127.0.0.1 --e2lteEnabled=false --e2nrEnabled=false \
  --e2du=false --e2cuUp=false --e2cuCp=false

# CMF com stack completo
GREENRAN_STATE_DIR=$D GREENRAN_SIM_TIME=120 GREENRAN_CLEAN_SCOPE=instance \
GREENRAN_ENABLE_MONITORING_STACK=1 GREENRAN_CARLA_MODE=mock \
GREENRAN_REQUIRE_REAL_APP2_SENSORS=0 CMF_CAMPAIGN_SEED=46 \
GREENRAN_RAN_PRESSURE_PROFILE=drl_article_v1 GREENRAN_NS3_ENABLE_TRACES=1 \
bash scripts/run_cmf_campaign_seed46.sh

# Extração e consolidação
python3 results_cmf_campaign_20261117/extract_kpis.py $D final > ..._kpis.json
python3 results_cmf_campaign_20261117/build_csv.py cmf_seed46_final ref100_seed46
```

---

## 10. Recomendações

1. **Não usar os valores de economia desta campanha** em comparação científica — o braço CMF não exerceu atuação de potência.
2. Os KPIs de latência, perda, potência aplicada e consumo são válidos e podem ser usados como **linha de base do cenário a 100% de potência**.
3. Para obter economia real, é necessário corrigir o caminho de atuação E2 do `xapp_energy_saver` (ver §6) e repetir a campanha — preferencialmente com as três seeds (43, 46, 47).
4. O SLA por serviço já foi calculado a posteriori (§5.5) com `analyze_sla.py` — não exige novas simulações.

---

## 11. Análise de SLA — detalhamento por IMSI (18/nov)

Ver `sla_por_servico_cmf_seed46_final.csv` e `sla_por_servico_ref100_seed46.csv`. Cada linha contém: IMSI, serviço, latência média/máx, perda %, throughput Mbps, janela, nº de amostras, limites aplicáveis e flags `ok_latency`, `ok_throughput`, `ok_loss`, `compliant`.

- Câmeras (IMSI 1–3): latência 0,867 ms ≪ 80 ms; throughput 25,73 Mbps ≥ 25 Mbps → 3/3 conformes.
- Sensores (IMSI 4–15): latência 1,133 ms ≪ 500 ms; perda 0,1439% ≪ 5% → 12/12 conformes.
- Veículos (IMSI 16–20): sem limite formal no config do CMF → não avaliados (limite não inventado).
- CMF e referência 100% são idênticos também no SLA — coerente com o fato de que a potência aplicada foi 100% em ambos (§6).
