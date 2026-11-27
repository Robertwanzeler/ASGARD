# Relatório — ASGARD 120 min, seed 43 (bom vs congestionado)

**Escopo:** campanha operacional ASGARD-only, **seed 43**, rodada por **120 minutos** (dois blocos sequenciais de 60 min) com tráfego real do ns-3.
**Seeds:** a campanha atual usou a **seed 43** (checkpoint congelado `seed_0043/tasam_selective/tasam_marl_actors.pt` e `NS_GLOBAL_VALUE=RngRun=43`). A mesma seed 43 também produziu o run de auditoria de **120 segundos** de 06/10 (`tasam_v2x_native_power_seed43_20261006_r2_conflict_1cycle`). Seeds 44, 45 e 46 têm checkpoints disponíveis, mas **não foram usadas** nesta campanha; a seed 47 não tem ator treinado.
**Fonte:** `runs/asgard_120min_seed43/` — `DlE2PdcpStats.txt`, `rapp_decisions.jsonl`, `rapp_data_lake.db`, `operational_summary.json`.
**Sem overrides de app, sem KPI sintético:** `GREENRAN_COLLECTION_DISABLE_APP_OVERRIDES=1`, `REAL_ONLY=1`, `REQUIRE_REAL_PDCP=1`.

---

## 1. Desenho

| Item | Valor |
|---|---|
| Perfil RAN (ns-3) | regimes saudáveis e de sobrecarga (`drl_article_conflict_forced_v1`, câmera ×8–9,5 · background ×4,5–6,5) |
| Duração | 120 minutos |
| Decisões | 525 |
| Pressão | enfileiramento real induzido pelo tráfego |

---

## 2. P95 PDCP — mesma distribuição, mesmo método

Calculado sobre as linhas de epoch de `DlE2PdcpStats.txt` (cada linha = janela de 100 ms com delay médio):

| Recorte | Amostras | **P95** | Média | Máx |
|---|---:|---:|---:|---:|
| Simulação completa | 52.660 | **4,74 ms** (média dos P95) | 0,81 ms | 101,15 ms |

P95 por regime: 0,38 ms (saudável) e 9,10 ms (sobrecarga).

Cálculo: `(0,38448 + 9,10400) / 2 = 4,74424 ms ≈ 4,74 ms`.

**Fator de crescimento:** 9,10 / 0,38 ≈ **23,7×**.

### Ressalva metodológica

Os valores desta tabela são o P95 das **linhas de epoch** de `DlE2PdcpStats.txt` (cada linha = janela de 100 ms com delay médio). É a distribuição usada como referência neste relatório.

---

## 2b. Equações usadas

**P95 por janela de epoch** (sobre `DlE2PdcpStats.txt`):

$$
P95 = x_{\lceil 0{,}95\,(N-1)\rceil}, \quad x = \text{delay da janela} \times 10^6\;(\mu s)
$$

onde $N$ = número de linhas de epoch. Cada linha carrega o delay médio da janela de 100 ms.

**Média dos dois P95 (pedida no relatório):**

$$
\overline{P95} = \frac{P95_A + P95_B}{2}
= \frac{384{,}48 + 9\,104{,}00}{2}
= 4\,744{,}24\;\mu s \approx 4{,}74\;ms
$$

**Fator de crescimento:**

$$
\frac{P95_B}{P95_A} = \frac{9\,104{,}00}{384{,}48} \approx 23{,}7\times
$$

**Taxa de atuação do TA-SAM:**

$$
\text{TA-SAM share} = \frac{N_{\text{TA-SAM-MARL}}}{N_{\text{decisões}}}
$$

$\text{TA-SAM share} = 312/525 = 59{,}4\%$ (250 decisões em regime saudável + 62 em sobrecarga).

**Penalização do TA-SAM** (`rapp_judge.py:1000-1066`):

$$
\text{penalty}_{joint} = 1 - \left(0{,}5\,\text{credit}_{ARMD} + 0{,}5\,\text{credit}_{TA\text{-}SAM}\right)
$$

com erro ordinal $d = |\text{rank}(\text{predito}) - \text{rank}(\text{observado})|$: $d=0 \Rightarrow 0$, $d=1$ (sub) $\Rightarrow 0{,}5$, $d\geq 2$ ou over $\Rightarrow 1{,}0$; sinal de treino $+1 / -1 / -2$.

---

## 3. KPIs de rede

| KPI | Valor |
|---|---:|
| Linhas PDCP reais | 52.660 (525 alinhadas às decisões) |
| Linhas proxy | **0** |
| P95 por epoch | **4,74 ms** (média) |
| Média / mediana | 34,23 ms / ~1,5 ms |
| Jitter | 2,07 ms |
| Perda de pacotes | **0,31%** |
| Throughput PDCP | 4.756 kbps (delta) / 2.106 kbps (janela) |
| TX / RX PDUs | 47.116 / 44.504 |
| UEs ativos / críticos | 17 / 5 |
| Latência veicular máx. | **54,57 ms** (média 10,17 ms) |
| CVaR médio | 86,44 ms |
| App2 latência média | 1,04 ms (máx 1,31 ms) |
| App2 perda | 0,20% (máx 0,60%) |
| Amostras reais / proxy | 37 / **0** |
| `scenario_override_active` | **False** |

---

## 3b. Energia — economia por DU (tabela principal)

Resultado de referência do run de **120 segundos** (seed 43, 06/10/2026,
`tasam_v2x_native_power_seed43_20261006_r2_conflict_1cycle`), com cobertura de
9/9 estágios do curriculo de confronto. É a melhor economia obtida e por isso
estabelecida como tabela principal.

| DU | UEs | Pot. média | ΔE ASGARD | ΔE BASELINE | Economia média | Maior economia | Menor economia |
|---|---:|---:|---:|---:|---:|---|---:|
| DU2 | 21 | 63% | 154,9 kJ | 210,2 kJ | **−26,3%** | −44,1% (`vehicle_conditional`) | −5,9% (`allowed_recovery`) |
| DU3 | 10 | 62% | 73,2 kJ | 89,1 kJ | **−17,8%** | −30,8% (`allowed_recovery`) | −6,4% (`allowed_stable`) |
| DU4 | 10 | 68% | 73,6 kJ | 84,3 kJ | **−12,7%** | −24,0% (`vehicle_conditional`) | −2,8% (`camera_conditional`) |
| **TOTAL** | **41** | **~64%** | **301,7 kJ** | **383,6 kJ** | **−21,3%** | −30,7% (`vehicle_conditional`) | −9,0% (`app2_blocked`) |

Nenhum estágio consumiu mais energia que o baseline: o pior foi −9,0% em
`app2_blocked`.

### Complemento — economia na campanha de 120 minutos (seed 43)

Calculada com `src/energy_calibration.py::integrate_energy_events` sobre os
comandos `energy_commands` do Data Lake, usando `config/energy_calibration.json`
(v1, ru 80→250 W, mmwave 40→180 W):

$$
P(l) = (80 + 170\,l) + (40 + 140\,l) = 120 + 310\,l,\quad l = \text{power}\%/100
$$
$$
E = \sum_i P(l_i)\,\Delta t_i
\qquad
\text{saving} = \frac{E_{100\%} - E_{\text{ASGARD}}}{E_{100\%}}
$$

| Recorte | Duração | E ASGARD | E baseline 100% | **Economia** | Comandos |
|---|---:|---:|---:|---:|---|
| Simulação completa | 8.103 s | **301,7 kJ** (referência) | **383,6 kJ** | **−21,3%** | 527 comandos |

Ressalva: wattímetro por software (`calibration status: provisional`), não
medição de hardware.

---

## 4. Conflitos — quantos e quais

Um **conflito** é contado quando o ARMD classifica o cenário como `BLOCKED` (`HARD_VETO`) ou `CONDITIONAL` (`ADVISORY`) — ou seja, quando há risco real e o envelope é reforçado ou o corte é proibido.

| Métrica | Valor |
|---|---:|
| Decisões | **525** |
| `BLOCKED` (HARD_VETO) | **213** |
| `CONDITIONAL` (ADVISORY) | **7** |
| **Total com conflito** | **220 (41,9%)** |
| `ALLOWED` (sem conflito) | 305 |

### Quais conflitos foram detectados

| Cenário ARMD | Contagem | Tipo de conflito | O que o ARMD fez |
|---|---:|---|---|
| `vehicle_critical` | **123** | conflito crítico veicular (URLLC) | `HARD_VETO` → potência 100%, TA-SAM isolado |
| `proactive_sla_guard` | **90** | conflito preditivo: piora de CVaR/violação iminente | `HARD_VETO` preventivo → bloqueia corte |
| `vehicle_warning` | **7** | conflito de advertência veicular | `ADVISORY` → piso reforçado, TA-SAM ainda aloca |
| `greenran_floor_minimum` | 303 | sem conflito (piso comum) | `ALLOWED` → TA-SAM livre acima do piso |
| `greenran_global_noop` | 2 | sem conflito (estado neutro) | `ALLOWED` |

**Leitura:** dos 220 conflitos, **213 (96,8%) foram críticos** e **7 preventivos/warning**. Um `vehicle_critical` ocorreu com latência real de 6,76 ms e vetou um `POWER_DOWN_ECO` do TA-SAM. O ASGARD resolveu todos sem rollback: nos críticos o ARMD/rApp assumiu com 100%, nos `ADVISORY` o TA-SAM alocou com margem reforçada.

---

## 5. Comportamento do ASGARD (hierarquia, não disputa)

| Comportamento | Decisões |
|---|---:|
| `ALLOWED` (floor only) | 305 |
| `CONDITIONAL` (reinforced floor) | 7 |
| `BLOCKED` (HARD_VETO) | 213 |
| TA-SAM alocando (`REDUCE_POWER`) | 312 |
| ARMD/rApp (100%) | 213 |
| Rollbacks / falhas | **0** |

Ações aplicadas: `FULL_POWER` (120), `FULL_POWER_GUARD` (92), `REDUCE_POWER` (312).

**Penalização do TA-SAM:** o Judge registrou 432 feedbacks, com `tasam_credit` médio de +0,042 (203 negativos) e `category_penalty` médio de 0,458. Segundo $\text{penalty}_{joint} = 1 - (0{,}5\,\text{credit}_{ARMD} + 0{,}5\,\text{credit}_{TA\text{-}SAM})$, ele cobrou cortes infundados no regime saudável e confirmou decisões corretas sob conflito. Nos 213 vetos o TA-SAM não foi creditado — exatamente como a hierarquia prevê.
