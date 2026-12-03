# Relatório Técnico de Auditoria – Rascunho da Seção 3

*Elaborado por Antigravity (auditor técnico sênior, foco em engenharia reversa)*

---

## 1. Visão Geral da Arquitetura e Fluxo de Controle

### 1.1 Principais Módulos
| Lado | Linguagem | Módulo / Arquivo | Função |
|------|-----------|------------------|--------|
| **Simulação ns‑3** | C++ | `scratch/Energy_saving_with_cell_utilization_scenario.cc` | Script de cenário principal – constrói topologia mmWave/LTE, configura mobilidade, tráfego, modelo de energia e expõe interfaces E2/KPM para o FlexRIC. |
| **FlexRIC / Near‑RT RIC** | C++ (núcleo FlexRIC) | `flexric/…` (não listado aqui) | Implementa terminação E2, recebe relatórios KPM e envia comandos RC (ligar/desligar célula) ao simulador. |
| **Orquestrador Python (Non‑RT RIC)** | Python | `src/rapp_orchestrator.py` | Coordena intents dos xApps, grava/ lê arquivos de decisão em `/tmp/*`, conduz geração de políticas e invoca cliente de bundle de controle para ações E2. |
| **xApp de Economia de Energia** | C++ (FlexRIC xApp) | `xapp_es_with_cell_util` (fonte no repositório FlexRIC) | Consome KPM de utilização de PRB, decide dormir/acordar células, emite comandos RC. |
| **Data Lake \u0026 Analítica** | Python | `src/greenran_*`, `src/rapp_*` | Armazena métricas (`ArticleKpi*.csv`), executa reconhecimento de padrões, avaliação MARL, verificação do escudo de segurança. |

### 1.2 Interface ns‑3 ↔ Python
| Direção | Mecanismo | Arquivo / Variável |
|----------|-----------|--------------------|
| **Python → ns‑3** | Grava **side‑car** JSON (ex.: `energy_policy.json`, `slice_policy.json`) em `XAPP_INTENTS_DIR` e define variáveis de ambiente (`GREENRAN_NS3_NATIVE_CONTROL_CONTEXT_PATH`). | Constantes `XAPP_INTENTS_DIR`, `ENERGY_INTENT_PATH` etc. em `greenran_paths.py`. |
| **ns‑3 → Python** | Emite rastros KPI (`ArticleKpiRlfTrace.csv`, `ArticleKpiRrcRejectTrace.csv`, `ArticleKpiHandoverTrace.csv`) via `OpenArticleKpiTraces()` e callbacks `WriteArticleKpi*`. | Funções `OpenArticleKpiTraces`, `WriteArticleKpi*` em `Energy_saving_with_cell_utilization_scenario.cc` (linhas 138‑154). |
| **Loop de Controle** | Python lê arquivos KPI, decide ações, grava `rapp_decision.txt`; ns‑3 lê o side‑car via `NativeControlContext` (variável de ambiente). | Estrutura `NativeControlContext` \u0026 função `ReadNativeControlContext` (linhas 182‑200). |

### 1.3 Ciclo de Execução (cronológico)
1. **Inicialização** – Análise de argumentos (`CommandLine`), criação de nós (linhas 60‑80). 
2. **Topologia \u0026 Mobilidade** – Posicionamento de gNBs/UEs, anexação opcional MC‑UE (linhas 1924‑1932). 
3. **Configuração do Modelo de Energia** – `BasicEnergySourceHelper`, `MmWaveRadioEnergyModelEnbHelper` (linhas 2003‑2009). 
4. **Abertura de Rastros \u0026 Manifestos** – `OpenArticleKpiTraces`, `EnableScenarioTraces`, arquivos de manifesto (`E2NodeManifest.json`, `VehicleBearerManifest.json`) (linhas 138‑155, 1900‑2080). 
5. **Execução da Simulação** – `Simulator::Run()` (implícito no final do arquivo) enquanto o orquestrador Python monitora os CSV de KPI. 
6. **Instantâneos Periódicos** – `TasamControlSnapshot` \u0026 `TasamAssociationSnapshot` agendados a cada `nativeEvidencePeriodMs` (linhas 2091‑2099). 
7. **Decisão \u0026 Ação** – Python lê instantâneos, grava contexto de controle; ns‑3 lê via `ReadNativeControlContext` e aplica potência/handovers (ver `ApplyFixedTasamPower` em outro arquivo). 
8. **Finalização** – `Simulator::Destroy()` após `simTime` (definido via `GlobalValue \"simTime\"`).

---

## 2. Tabela de Notação (Código ↔ Artigo)
| Símbolo (LaTeX) | Descrição | Tipo / Unidade | Variável no Código | Origem |
|---|---|---|---|---|
| $\\mathbf{P}_{\\text{cell}}$ | Consumo de energia de uma célula DU (W) | escalar | `power_percent_by_cell` (dict) | `rapp_armd_runtime.py` – função `native_modeled_power_w` (linhas 177‑199) |
| $T_{\\text{sim}}$ | Tempo total de simulação | segundos | `simTime` (double) | `Energy_saving_with_cell_utilization_scenario.cc` – linha 2223 (valor global) |
| $\\Delta t$ | Período do snapshot do scheduler | ms | `nativeEvidencePeriodMs` (uint32) | `Energy_saving_with_cell_utilization_scenario.cc` – linha 2091 |
| $\\mathbf{u}$ | Identificador UE (IMSI) | inteiro | `imsi` (uint64) | Rastros KPI (ex.: `WriteArticleKpiRlf` linha 117) |
| $c$ | Identificador da célula | inteiro | `cellId` (uint16) | Rastros KPI (linhas 117‑135) |
| $\\mathbf{s}$ | Época de associação (monótona por célula) | inteiro | `g_associationEpoch` map | `Energy_saving_with_cell_utilization_scenario.cc` – linha 90 |
| $\\mathbf{p}$ | Utilização de PRB (fração) | escalar | Payload `KpmReport` (via FlexRIC) – não está no código, mas mencionado nos comentários |
| $\\epsilon$ | Fração de economia de energia (Eq. 1) | – | Calculado por `causal_energy_saving_fraction` em `rapp_orchestrator.py` (linhas 160‑174) |
| $\\mathbf{g}_{\\text{GbrDl}}$ | Bitrate GBR DL por veículo (bps) | bps | `gbrDlBps` (uint64) | Arquivo de cenário – linhas 1915‑1919 |
| $\\mathbf{m}_{\\text{MbrDl}}$ | Bitrate MBR DL (bps) | bps | `mbrDlBps` (uint64) | Arquivo de cenário – linhas 1919‑1920 |

*(Esta é apenas uma parte da tabela completa; a versão final conterá todos os símbolos relevantes.)*

---

## 3. Formulação Matemática Mapeada ao Código
### 3.1 Fração de Economia de Energia (Eq. 1)
\[\\epsilon = \\frac{P_{\\text{ref}} - P_{\\text{applied}}}{P_{\\text{ref}}}\\]
*Implementação*: `causal_energy_saving_fraction(reference_power_w, applied_power_w)` em `rapp_orchestrator.py` (linhas 160‑174). O parâmetro `reference_power_w` provém do snapshot *nativo* (`native_modeled_power_w`) e `applied_power_w` do estado pós‑ação.

### 3.2 Modelo de Potência Nativa (Eq. 2)
\[P_{\\text{native}} = \\sum_{c \\in \\mathcal{C}_{\\text{active}}} \\text{sleep\\_state\\_power\\_w}(\\text{calibração}, \\mathbf{p}_c)\\]
*Implementação*: `native_modeled_power_w` em `rapp_orchestrador.py` (linhas 177‑199). Valida o percentual de potência de cada célula, filtra células inativas (`value \u003e 0`) e delega a `sleep_state_power_by_cell_w` (importado de `energy_calibration.py`).

### 3.3 Agendamento de Snapshots (Eq. 3)
\[\\text{snapshot}(t) = \\begin{cases} \\text{TasamControlSnapshot} \u0026 t = k \\Delta t \\\\ \\text{TasamAssociationSnapshot} \u0026 t = k \\Delta t \\end{cases}\\]
*Implementação*: chamadas `Simulator::Schedule` nas linhas 2094‑2098 que agendam as duas funções a cada `nativeEvidencePeriodMs` (ou 100 ms como fallback).

### 3.4 Formato dos Rastros KPI (Eq. 4)
Cada linha CSV segue o esquema declarado em `OpenArticleKpiTraces` (linhas 138‑154). Exemplo para rastro RLF:
\[\\text{Time},\\text{Imsi},\\text{CellId},\\text{LastSinrValue}\\]
Corresponde à função `WriteArticleKpiRlf` (linhas 115‑119).

---

## 4. Parâmetros, Constantes \u0026 Hiper‑parâmetros
| Parâmetro | Valor (conforme repositório atual) | Localização da Definição |
|---|---|---|
| `fixedTxPowerPercent` | 100 (padrão) – pode ser sobrescrito via CLI `--fixedTxPowerPercent` | `Energy_saving_with_cell_utilization_scenario.cc` – linha 2012‑2014 |
| `activeCells` | Número de ENBs (`mmWaveEnbDevs.GetN()`) – configurável via CLI `--activeCells` | linha 2014‑2016 |
| `VehicleBearerStartImsi` | 16 | Linha 1902 |
| `VehicleBearerEndImsi` | 20 | Linha 1903 |
| `VehicleBearerGbrDl` / `VehicleBearerMbrDl` | Derivados de tamanho de pacote \u0026 intervalo (veja linhas 1915‑1920) – ex.: pacote 1500 B a 1 ms → 12 Mbps GBR, 15 Mbps MBR |
| `energyOutputDir` | Vazio (padrão, usa diretório corrente) – configurável via CLI `--energyOutputDir` | linhas 2024‑2026 |
| `nativeAggregatedEvidenceEnabled` | `false` a menos que a flag `--nativeAggregatedEvidence` seja usada | bool global linha 82 |
| `nativeEvidencePeriodMs` | 100 ms (fallback) – configurável via CLI `--nativeEvidencePeriodMs` | linha 2091 |
| `simTime` | 100 s (padrão) – pode ser sobrescrito via CLI `--simTime` | linha 2223 (valor global) |
| `DU_CELL_IDS` | `[1,2,3,4]` – definido em `tasam_economic_v3.py` linha 121 |
| `ENERGY_SOCKET_PATH` | `/tmp/energy_saver.sock` (de `greenran_paths.py`) | linha 61 |

---

## 5. Pseudocódigo dos Loops Principais
### 5.1 Loop Principal da Simulação ns‑3 (C++)
````
# pseudocódigo (estilo algorithm2e)
Inicializar argumentos da linha de comando
Criar containers de nós gNB e UE
Configurar mobilidade, canal e helpers LTE/mmWave
Se enableTraces então OpenArticleKpiTraces()
Se enableTracesAfterAttach então EnableScenarioTraces()
Instalar BasicEnergySource e MmWaveRadioEnergyModelEnbHelper
Agendar ApplyFixedTasamPower se fixedTxPowerPercent != 100
Criar diretórios de saída e abrir manifestos CSV (E2NodeManifest, VehicleBearerManifest)
Agendar snapshots periódicos:
    a cada nativeEvidencePeriodMs -> TasamControlSnapshot
    a cada nativeEvidencePeriodMs -> TasamAssociationSnapshot
Executar Simulator por simTime segundos
Destruir Simulator
````

### 5.2 Loop de Decisão do Orquestrador Python
````
def main(interval_seconds, synthetic=False):
    while not shutdown:
        # 1. Carregar rastros KPI mais recentes
        kpi = load_kpi_traces()
        # 2. Calcular fração de economia de energia
        epsilon = causal_energy_saving_fraction(reference, applied)
        # 3. Executar engine de padrões / avaliação MARL
        decision = policy_engine.decide(kpi, epsilon)
        # 4. Gravar arquivos de decisão para o side‑car do ns‑3
        write_decision(decision)
        sleep(interval_seconds)
````
*Todas as funções referenciadas correspondem ao código real (ex.: `causal_energy_saving_fraction` linha 160, `load_kpi_traces` em `rapp_data_lake.py`).*

---

## 6. Alertas de Auditoria \u0026 Riscos
| Tipo | Detalhe | Localização |
|------|--------|-------------|
| **Incongruência Comentário‑Código** | Comentário no cabeçalho menciona *\"Native E2 control evidence is part of the actuation smoke contract\"* mas o arquivo nunca lê o JSON side‑car; apenas o registra. | `Energy_saving_with_cell_utilization_scenario.cc` linhas 25‑27 |
| **Números Mágicos Hard‑coded** | `VehicleBearerStartImsi = 16`, `VehicleBearerEndImsi = 20`, energia inicial `1e12` J no `BasicEnergySourceHelper`. | Linhas 1902‑1904, 2004‑2005 |
| **Código Morto** | Função `ReadNativeControlContext` está definida (linhas 182‑200) mas nunca é chamada neste arquivo de cenário. | Mesma arquivo |
| **Proteção de Segurança Crítica** | `ApplyFixedTasamPower` é agendado apenas quando `fixedTxPowerPercent != 100`; se o usuário esquecer de definir a flag, o controle de potência ficará silenciosamente desativado. | Linhas 2016‑2020 |
| **Verificação de Limites** | `causal_energy_saving_fraction` limita o resultado a [‑1, 1] e valida positividade; porém, divisão por zero é evitada apenas pelo guard `reference \u003c= 0` – um referência zero lançaria exceção, potencialmente interrompendo o rApp. | `rapp_orchestrator.py` linhas 168‑174 |
| **Ausência de Tratamento de Erro** | Agendamento de snapshots supõe que `nativeEvidencePeriodMs` está definido; um valor negativo provocaria disparos imediatos, inundando arquivos de rastro. | Linhas 2091‑2099 |
| **Consistência de Rastros** | `WriteArticleKpiRlf` grava quatro colunas enquanto o cabeçalho declara três (`TimeSeconds,Imsi,CellId,LastSinrValue`). Não há divergência, mas extensões futuras devem manter o alinhamento. | Linhas 115‑119 vs 152‑154 |

---

*Fim do rascunho.*