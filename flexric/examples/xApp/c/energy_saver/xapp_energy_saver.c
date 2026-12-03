/*
 * GreenRAN O-RAN - xApp ENERGY SAVER (Pure Actuator)
 * 
 * ARQUITETURA: Atuador Puro Controlado pelo rApp
 * 
 * Responsabilidade:
 * - Executar comandos recebidos do rApp via JSON
 * - Monitorar watchdog (se rApp falhar → FULL_POWER)
 * - Reportar status de execução para rApp
 * 
 * NÃO FAZ:
 * - Não decide quando economizar (rApp decide)
 * - Não analisa métricas (rApp analisa)
 * - Não calcula tendências (rApp calcula)
 * 
 * Interface:
 * - Lê comandos: /tmp/xapp_intents/energy_command.json
 * - Reporta status: /tmp/xapp_intents/energy_saver.txt
 * 
 * Protocolo JSON (rApp → xApp):
 * {
 *   "action": "FULL_POWER|REDUCE_POWER|CONDITIONAL_REDUCE|POWER_DOWN|POWER_DOWN_ECO|MAINTAIN",
 *   "power_level": 0-100,
 *   "timestamp": unix_timestamp,
 *   "ttl_seconds": 5,
 *   "reason": "string"
 * }
 * 
 * Watchdog:
 * - Se não receber comando em TTL segundos → FULL_POWER (fail-safe)
 * - Quando rApp voltar, enviará novo comando automaticamente
 */

#include "../../../../src/xApp/e42_xapp_api.h"
#include "../../../../src/sm/rc_sm/ie/ir/ran_param_struct.h"
#include "../../../../src/sm/rc_sm/ie/ir/ran_param_list.h"
#include "../../../../src/sm/rc_sm/ie/ir/ran_parameter_value.h"
#include "../../../../src/sm/rc_sm/rc_sm_id.h"
#include "../../../../src/util/time_now_us.h"
#include "../../../../src/util/alg_ds/ds/lock_guard/lock_guard.h"
#include "../../../../src/util/e.h"
#include <stdlib.h>
#include <stdio.h>
#include <time.h>
#include <unistd.h>
#include <pthread.h>
#include <stdint.h>
#include <stdbool.h>
#include <string.h>
#include <errno.h>
#include <signal.h>
#include <sys/wait.h>
#include <sys/time.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>

/*******************************************************************************
 * RUNTIME
 ******************************************************************************/
static uint64_t get_max_runtime_seconds(void)
{
    const char* raw = getenv("GREENRAN_XAPP_MAX_RUNTIME_S");
    if (raw == NULL || raw[0] == '\0') {
        return 0;  // 0 = sem limite
    }

    char* endptr = NULL;
    unsigned long long value = strtoull(raw, &endptr, 10);
    if (endptr == raw || (endptr && *endptr != '\0')) {
        return 0;
    }
    return (uint64_t)value;
}

/*******************************************************************************
 * CONFIGURAÇÕES
 ******************************************************************************/
#define CONTROL_LOOP_INTERVAL_MS    500     // 500ms loop principal
#define COMMAND_FILE_PATH           "/tmp/xapp_intents/energy_command.json"
#define STATUS_FILE_PATH            "/tmp/xapp_intents/energy_saver.txt"
#define SOCKET_FILE_PATH            "energy_saver.sock"

static const char* state_dir_or_tmp(void)
{
    const char* configured = getenv("GREENRAN_STATE_DIR");
    return (configured && configured[0]) ? configured : "/tmp";
}

static const char* energy_command_path(void)
{
    static char buf[512];
    const char* configured = getenv("GREENRAN_ENERGY_COMMAND_PATH");
    if (configured && configured[0]) return configured;
    snprintf(buf, sizeof(buf), "%s/xapp_intents/energy_command.json", state_dir_or_tmp());
    return buf;
}

static const char* energy_status_path(void)
{
    static char buf[512];
    const char* configured = getenv("GREENRAN_ENERGY_STATUS_PATH");
    if (configured && configured[0]) return configured;
    snprintf(buf, sizeof(buf), "%s/xapp_intents/energy_saver.txt", state_dir_or_tmp());
    return buf;
}

static const char* energy_socket_path(void)
{
    static char buf[108];
    const char* configured = getenv("GREENRAN_ENERGY_SOCKET_PATH");
    if (configured && configured[0]) return configured;
    const char* sock_dir = getenv("GREENRAN_SOCKET_DIR");
    if (sock_dir && sock_dir[0]) {
        snprintf(buf, sizeof(buf), "%s/energy_saver.sock", sock_dir);
        return buf;
    }
    snprintf(buf, sizeof(buf), "%s/sockets/energy_saver.sock", state_dir_or_tmp());
    return buf;
}

static void ensure_parent_dir(const char* filepath)
{
    if (!filepath || !filepath[0]) return;
    char tmp[512];
    snprintf(tmp, sizeof(tmp), "%s", filepath);
    char* slash = strrchr(tmp, '/');
    if (!slash) return;
    *slash = '\0';
    for (char* p = tmp + 1; *p; ++p) {
        if (*p == '/') {
            *p = '\0';
            mkdir(tmp, 0775);
            *p = '/';
        }
    }
    if (tmp[0]) mkdir(tmp, 0775);
}
#define COMMAND_POLL_INTERVAL_MS    200     // 200ms polling para comandos
#define DEFAULT_TTL_SECONDS         5       // Watchdog timeout

/*******************************************************************************
 * AÇÕES DO ATUADOR
 ******************************************************************************/
typedef enum {
    ACTION_FULL_POWER = 0,          // RU=1, mmWave=1, 100%
    ACTION_CONDITIONAL_REDUCE = 1,  // RU=1, mmWave=1, 60%
    ACTION_POWER_DOWN = 2,          // RU=1, mmWave=1, 50%
    ACTION_POWER_DOWN_ECO = 3,      // RU=1, mmWave=1, 25%
    ACTION_MAINTAIN = 4,            // Manter estado atual
    ACTION_NONE = 5                 // Nenhum comando recebido
} energy_action_e;

/*******************************************************************************
 * ESTADO GLOBAL DO ATUADOR
 ******************************************************************************/
static struct {
    energy_action_e current_action;
    energy_action_e previous_action;
    int ru_count;               // RUs ativos (1 ou 2)
    int mmwave_count;           // mmWave ativo (0 ou 1)
    int power_level;            // Nível de potência 0-100%
    
    time_t last_command_time;   // Timestamp do último comando válido
    int ttl_seconds;            // Timeout do watchdog
    bool watchdog_triggered;    // Se watchdog foi ativado
    
    bool running;
    FILE* status_file;
    
    uint64_t last_command_timestamp;  // Timestamp do comando (para deduplicação)
    
    // Estatísticas
    int commands_received;
    int watchdog_triggers;
    int full_power_count;
    int conditional_reduce_count;
    int power_down_count;
    int power_down_eco_count;
    int maintain_count;
} g_xapp_state = {0};

static pthread_mutex_t g_mtx = PTHREAD_MUTEX_INITIALIZER;

/*******************************************************************************
 * FUNÇÕES AUXILIARES
 ******************************************************************************/
static const char* action_to_string(energy_action_e action)
{
    switch (action) {
        case ACTION_FULL_POWER:          return "FULL_POWER";
        case ACTION_CONDITIONAL_REDUCE:  return "CONDITIONAL_REDUCE";
        case ACTION_POWER_DOWN:          return "POWER_DOWN";
        case ACTION_POWER_DOWN_ECO:      return "POWER_DOWN_ECO";
        case ACTION_MAINTAIN:            return "MAINTAIN";
        case ACTION_NONE:                return "NO_COMMAND";
        default:                         return "UNKNOWN";
    }
}

static const char* action_to_color(energy_action_e action)
{
    switch (action) {
        case ACTION_FULL_POWER:          return "\033[1;31m";  // Vermelho
        case ACTION_CONDITIONAL_REDUCE:  return "\033[1;33m";  // Amarelo
        case ACTION_POWER_DOWN:          return "\033[1;32m";  // Verde
        case ACTION_POWER_DOWN_ECO:      return "\033[1;92m";  // Verde claro
        case ACTION_MAINTAIN:            return "\033[1;36m";  // Ciano
        case ACTION_NONE:                return "\033[0;90m";  // Cinza
        default:                         return "\033[0m";
    }
}

#define COLOR_RESET "\033[0m"

static int g_sockfd = -1;

static int init_socket(void)
{
    int sockfd = socket(AF_UNIX, SOCK_STREAM, 0);
    if (sockfd == -1) {
        perror("socket");
        return -1;
    }

    struct sockaddr_un addr;
    memset(&addr, 0, sizeof(addr));
    addr.sun_family = AF_UNIX;
    const char* socket_path = energy_socket_path();
    ensure_parent_dir(socket_path);
    strncpy(addr.sun_path, socket_path, sizeof(addr.sun_path) - 1);

    unlink(socket_path);
    if (bind(sockfd, (struct sockaddr*)&addr, sizeof(addr)) == -1) {
        perror("bind");
        close(sockfd);
        return -1;
    }

    if (listen(sockfd, 5) == -1) {
        perror("listen");
        close(sockfd);
        return -1;
    }

    printf("[XAPP-ENERGY] Socket server listening on %s\n", socket_path);
    return sockfd;
}

/*******************************************************************************
 * PARSING DO COMANDO JSON
 ******************************************************************************/
typedef struct {
    energy_action_e action;
    int power_level;
    int ru_count;
    int mmwave_count;
    uint64_t timestamp;
    uint64_t timestamp_ns;     // Resolução de nanossegundos (transaction hint)
    int ttl_seconds;
    char reason[256];
    bool valid;
} energy_command_t;

static energy_command_t parse_command_buffer(const char* buffer)
{
    energy_command_t cmd = {0};
    cmd.valid = false;
    cmd.action = ACTION_NONE;

    // Parse manual do JSON (sem dependências externas)
    char* ptr;
    
    // action
    ptr = strstr(buffer, "\"action\"");
    if (ptr) {
        char* colon = strchr(ptr, ':');
        if (colon) {
            char* start = strchr(colon, '"');
            if (start) {
                start++;
                char* end = strchr(start, '"');
                if (end) {
                    char action_str[32];
                    int len = end - start;
                    if (len < 32) {
                        strncpy(action_str, start, len);
                        action_str[len] = '\0';
                        
                        if (strcmp(action_str, "FULL_POWER") == 0)
                            cmd.action = ACTION_FULL_POWER;
                        else if (strcmp(action_str, "REDUCE_POWER") == 0)
                            cmd.action = ACTION_CONDITIONAL_REDUCE;
                        else if (strcmp(action_str, "CONDITIONAL_REDUCE") == 0)
                            cmd.action = ACTION_CONDITIONAL_REDUCE;
                        else if (strcmp(action_str, "POWER_DOWN") == 0)
                            cmd.action = ACTION_POWER_DOWN;
                        else if (strcmp(action_str, "POWER_DOWN_ECO") == 0)
                            cmd.action = ACTION_POWER_DOWN_ECO;
                        else if (strcmp(action_str, "MAINTAIN") == 0)
                            cmd.action = ACTION_MAINTAIN;
                        else
                            cmd.action = ACTION_NONE;
                    }
                }
            }
        }
    }
    
    // power_level
    ptr = strstr(buffer, "\"power_level\"");
    if (ptr) {
        char* colon = strchr(ptr, ':');
        if (colon) {
            cmd.power_level = atoi(colon + 1);
        }
    }
    
    // ru_count
    ptr = strstr(buffer, "\"ru_count\"");
    if (ptr) {
        char* colon = strchr(ptr, ':');
        if (colon) {
            cmd.ru_count = atoi(colon + 1);
        }
    }
    
    // mmwave_count
    ptr = strstr(buffer, "\"mmwave_count\"");
    if (ptr) {
        char* colon = strchr(ptr, ':');
        if (colon) {
            cmd.mmwave_count = atoi(colon + 1);
        }
    }
    
    // timestamp
    ptr = strstr(buffer, "\"timestamp\"");
    if (ptr) {
        char* colon = strchr(ptr, ':');
        if (colon) {
            cmd.timestamp = strtoull(colon + 1, NULL, 10);
        }
    }
    
    // timestamp_ns (usado como hint do transactionId E2SM-RC)
    ptr = strstr(buffer, "\"timestamp_ns\"");
    if (ptr) {
        char* colon = strchr(ptr, ':');
        if (colon) {
            cmd.timestamp_ns = strtoull(colon + 1, NULL, 10);
        }
    }
    
    // ttl_seconds
    ptr = strstr(buffer, "\"ttl_seconds\"");
    if (ptr) {
        char* colon = strchr(ptr, ':');
        if (colon) {
            cmd.ttl_seconds = atoi(colon + 1);
        }
    }
    
    // reason
    ptr = strstr(buffer, "\"reason\"");
    if (ptr) {
        char* colon = strchr(ptr, ':');
        if (colon) {
            char* start = strchr(colon, '"');
            if (start) {
                start++;
                char* end = strchr(start, '"');
                if (end) {
                    int len = end - start;
                    if (len < 256) {
                        strncpy(cmd.reason, start, len);
                        cmd.reason[len] = '\0';
                    }
                }
            }
        }
    }
    
    // Validar comando
    if (cmd.action != ACTION_NONE && cmd.timestamp > 0) {
        cmd.valid = true;
    }
    
    // Defaults
    if (cmd.ttl_seconds <= 0) {
        cmd.ttl_seconds = DEFAULT_TTL_SECONDS;
    }
    
    return cmd;
}

static energy_command_t parse_command_json(const char* filepath)
{
    FILE* f = fopen(filepath, "r");
    if (!f) {
        energy_command_t cmd = {0};
        cmd.action = ACTION_NONE;
        return cmd;
    }
    
    char buffer[4096];
    size_t bytes_read = fread(buffer, 1, sizeof(buffer) - 1, f);
    buffer[bytes_read] = '\0';
    fclose(f);
    
    return parse_command_buffer(buffer);
}

static energy_command_t recv_command_from_socket(int sockfd)
{
    struct sockaddr_un addr;
    socklen_t addr_len = sizeof(addr);
    
    // Set non-blocking for accept to prevent thread block
    struct timeval tv;
    tv.tv_sec = 0;
    tv.tv_usec = 100000; // 100ms
    setsockopt(sockfd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
    
    int client_fd = accept(sockfd, (struct sockaddr*)&addr, &addr_len);
    if (client_fd == -1) {
        energy_command_t cmd = {0};
        cmd.action = ACTION_NONE;
        return cmd;
    }

    char buffer[4096];
    ssize_t bytes_read = recv(client_fd, buffer, sizeof(buffer) - 1, 0);
    if (bytes_read <= 0) {
        close(client_fd);
        energy_command_t cmd = {0};
        cmd.action = ACTION_NONE;
        return cmd;
    }
    buffer[bytes_read] = '\0';
    energy_command_t cmd = parse_command_buffer(buffer);
    if (cmd.action != ACTION_NONE) {
        const char* ack = "{\"ack\":true,\"component\":\"energy_saver\"}";
        send(client_fd, ack, strlen(ack), 0);
    }
    close(client_fd);
    return cmd;
}


/*******************************************************************************
 * E2SM-RC — CONTROLE REAL DE POTÊNCIA (CMF fix 2026-11-18)
 *
 * Portado de tasam_actuator/xapp_tasam_actuator.c, a referência validada
 * para o protocolo que o mmwave-enb-net-device.cc espera:
 *   style 300 (Energy_state), action 2 (SET_POWER)
 *   RAN parameters: 7=TARGET_CELL_ID, 8=POWER_PERCENT,
 *                   4=TRANSACTION_ID, 6=TTL_MS
 *   proc_id = NULL (o encoder de CallProcessID deste build não é usado;
 *                   a transação viaja nos próprios RAN parameters)
 ******************************************************************************/
#define RC_STYLE_ENERGY         300     // RicControlMessage::Energy_state
#define RC_ACTION_SET_POWER     2       // SET_POWER
#define MANAGED_CELL_FIRST      2
#define MANAGED_CELL_LAST       4
#define RC_MIN_POWER_PERCENT    25
#define RC_MAX_POWER_PERCENT    100
#define RC_MIN_TTL_MS           100
#define RC_MAX_TTL_MS           60000

enum {
    RAN_PARAM_TRANSACTION_ID = 4,
    RAN_PARAM_TTL_MS         = 6,
    RAN_PARAM_TARGET_CELL_ID = 7,
    RAN_PARAM_POWER_PERCENT  = 8
};

/* logical cell_id -> ns3_node_id, lido do E2NodeManifest.json */
static uint32_t g_native_node_id_by_cell[MANAGED_CELL_LAST + 1] = {0};
static bool g_manifest_loaded = false;

/* Garante transactionId positivo, único e estritamente crescente. */
static uint64_t g_last_energy_transaction = 0;

static bool parse_e2_node_manifest(const char* buffer)
{
    if (buffer == NULL) return false;
    if (strstr(buffer, "greenran.ns3.e2_node_manifest.v1") == NULL) return false;

    bool found = false;
    for (int cell = MANAGED_CELL_FIRST; cell <= MANAGED_CELL_LAST; ++cell) {
        char cell_key[32];
        snprintf(cell_key, sizeof(cell_key), "\"cell_id\":%d", cell);

        const char* cell_entry = strstr(buffer, cell_key);
        if (cell_entry == NULL) continue;

        const char* node_key = strstr(cell_entry, "\"ns3_node_id\"");
        if (node_key == NULL) continue;

        const char* colon = strchr(node_key, ':');
        if (colon == NULL) continue;

        unsigned long node_id = strtoul(colon + 1, NULL, 10);
        if (node_id == 0 || node_id > UINT32_MAX) continue;

        g_native_node_id_by_cell[cell] = (uint32_t)node_id;
        found = true;
    }
    return found;
}

static bool load_e2_node_manifest(void)
{
    if (g_manifest_loaded) return true;

    const char* candidates[4] = {0};
    char energy_dir_path[512] = {0};
    char state_energy_path[512] = {0};
    char state_ns3_path[512] = {0};
    size_t count = 0;

    const char* explicit_path = getenv("GREENRAN_E2_NODE_MANIFEST");
    if (explicit_path && explicit_path[0]) {
        candidates[count++] = explicit_path;
    }
    const char* energy_dir = getenv("GREENRAN_NS3_ENERGY_OUTPUT_DIR");
    if (energy_dir && energy_dir[0] && count < 4) {
        snprintf(energy_dir_path, sizeof(energy_dir_path),
                 "%s/E2NodeManifest.json", energy_dir);
        candidates[count++] = energy_dir_path;
    }
    const char* state_dir = getenv("GREENRAN_STATE_DIR");
    if (state_dir && state_dir[0]) {
        if (count < 4) {
            snprintf(state_energy_path, sizeof(state_energy_path),
                     "%s/energy/E2NodeManifest.json", state_dir);
            candidates[count++] = state_energy_path;
        }
        if (count < 4) {
            snprintf(state_ns3_path, sizeof(state_ns3_path),
                     "%s/ns3_energy/E2NodeManifest.json", state_dir);
            candidates[count++] = state_ns3_path;
        }
    }

    char buffer[16384];
    for (size_t i = 0; i < count; ++i) {
        FILE* file = fopen(candidates[i], "r");
        if (file == NULL) continue;
        size_t used = fread(buffer, 1, sizeof(buffer) - 1, file);
        fclose(file);
        buffer[used] = '\0';
        if (parse_e2_node_manifest(buffer)) {
            printf("[XAPP-ENERGY][E2] Manifest carregado de %s (cell2->%u, cell3->%u, cell4->%u)\n",
                   candidates[i],
                   g_native_node_id_by_cell[2],
                   g_native_node_id_by_cell[3],
                   g_native_node_id_by_cell[4]);
            g_manifest_loaded = true;
            return true;
        }
    }

    printf("[XAPP-ENERGY][E2] AVISO: E2NodeManifest.json não encontrado; "
           "usando mapeamento por nb_id\n");
    return false;
}

static int64_t logical_cell_from_node(const global_e2_node_id_t* node)
{
    if (node == NULL) return -1;
    uint32_t raw = node->nb_id.nb_id;

    for (int cell = MANAGED_CELL_FIRST; cell <= MANAGED_CELL_LAST; ++cell) {
        uint32_t manifest_id = g_native_node_id_by_cell[cell];
        if (manifest_id != 0 &&
            (raw == manifest_id || ((raw >> 24) & 0xffU) == manifest_id)) {
            return (int64_t)cell;
        }
    }
    // FlexRIC codifica o dígito lógico da célula como byte ASCII em nb_id.
    uint32_t high_byte = (raw >> 24) & 0xffU;
    if (high_byte >= (uint32_t)'2' && high_byte <= (uint32_t)'4') {
        return (int64_t)(high_byte - (uint32_t)'0');
    }
    if (raw >= MANAGED_CELL_FIRST && raw <= MANAGED_CELL_LAST) {
        return (int64_t)raw;
    }
    return -1;
}

static uint64_t next_energy_transaction(uint64_t preferred)
{
    uint64_t candidate = preferred;
    if (candidate == 0) {
        struct timespec ts;
        if (clock_gettime(CLOCK_REALTIME, &ts) == 0) {
            candidate = (uint64_t)ts.tv_sec * 1000000000ull + (uint64_t)ts.tv_nsec;
        }
    }
    if (candidate <= g_last_energy_transaction) {
        candidate = g_last_energy_transaction + 1;
    }
    g_last_energy_transaction = candidate;
    return candidate;
}

static ue_id_e2sm_t make_ue_id(uint64_t imsi)
{
    ue_id_e2sm_t ue = {0};
    ue.type = GNB_UE_ID_E2SM;
    ue.gnb.ran_ue_id = calloc(1, sizeof(uint64_t));
    if (ue.gnb.ran_ue_id != NULL) {
        *ue.gnb.ran_ue_id = imsi;
    }
    return ue;
}

static e2sm_rc_ctrl_hdr_t make_rc_header(uint64_t imsi, uint32_t style, uint16_t action)
{
    e2sm_rc_ctrl_hdr_t header = {0};
    header.format = FORMAT_1_E2SM_RC_CTRL_HDR;
    ue_id_e2sm_t ue = make_ue_id(imsi);
    header.frmt_1.ue_id = cp_ue_id_e2sm(&ue);
    free_ue_id_e2sm(&ue);
    header.frmt_1.ric_style_type = style;
    header.frmt_1.ctrl_act_id = action;
    return header;
}

static e2sm_rc_ctrl_msg_t make_rc_integer_message(const uint32_t* ids,
                                                  const int64_t* values,
                                                  size_t count)
{
    e2sm_rc_ctrl_msg_t message = {0};
    message.format = FORMAT_1_E2SM_RC_CTRL_MSG;
    message.frmt_1.sz_ran_param = count;
    message.frmt_1.ran_param = calloc(count, sizeof(seq_ran_param_t));
    if (message.frmt_1.ran_param == NULL) {
        message.frmt_1.sz_ran_param = 0;
        return message;
    }

    for (size_t i = 0; i < count; ++i) {
        seq_ran_param_t* parameter = &message.frmt_1.ran_param[i];
        parameter->ran_param_id = ids[i];
        parameter->ran_param_val.type = ELEMENT_KEY_FLAG_FALSE_RAN_PARAMETER_VAL_TYPE;
        parameter->ran_param_val.flag_false = calloc(1, sizeof(ran_parameter_value_t));
        if (parameter->ran_param_val.flag_false == NULL) continue;
        parameter->ran_param_val.flag_false->type = INTEGER_RAN_PARAMETER_VALUE;
        parameter->ran_param_val.flag_false->int_ran = values[i];
    }
    return message;
}

/* Envia um RIC_controlRequest SET_POWER para um E2 node. */
static bool send_power_control(global_e2_node_id_t* node,
                               int64_t cell_id,
                               int power_percent,
                               uint64_t transaction,
                               int ttl_ms)
{
    rc_ctrl_req_data_t control = {0};
    control.hdr = make_rc_header(1, RC_STYLE_ENERGY, RC_ACTION_SET_POWER);

    uint32_t ids[4] = {
        RAN_PARAM_TARGET_CELL_ID,
        RAN_PARAM_POWER_PERCENT,
        RAN_PARAM_TRANSACTION_ID,
        RAN_PARAM_TTL_MS
    };
    int64_t values[4] = {
        cell_id,
        (int64_t)power_percent,
        (int64_t)transaction,
        (int64_t)ttl_ms
    };
    control.msg = make_rc_integer_message(ids, values, 4);

    // O encoder de CallProcessID deste build do FlexRIC não é usado; a
    // transação canônica viaja no RAN parameter 4 (TRANSACTION_ID).
    control.proc_id = NULL;

    printf("[XAPP-ENERGY][E2SM-RC] tx cell=%lld power=%d%% transaction=%llu ttl=%dms\n",
           (long long)cell_id, power_percent,
           (unsigned long long)transaction, ttl_ms);
    fflush(stdout);

    sm_ans_xapp_t answer = control_sm_xapp_api(node, SM_RC_ID, &control);

    printf("[XAPP-ENERGY][E2SM-RC] rx cell=%lld transaction=%llu success=%d\n",
           (long long)cell_id, (unsigned long long)transaction,
           answer.success ? 1 : 0);
    fflush(stdout);

    free_rc_ctrl_req_data(&control);
    return answer.success;
}

/* Aplica a potência em todas as células gerenciadas (2..4). */
static int apply_power_to_radio(int power_percent, int ttl_ms, uint64_t transaction)
{
    load_e2_node_manifest();

    e2_node_arr_xapp_t nodes = e2_nodes_xapp_api();
    bool seen[MANAGED_CELL_LAST + 1] = {false};
    int sent = 0;

    for (size_t i = 0; i < nodes.len; ++i) {
        uint32_t raw = nodes.n[i].id.nb_id.nb_id;
        if (raw == 0) continue;

        int64_t cell = logical_cell_from_node(&nodes.n[i].id);
        printf("[XAPP-ENERGY][E2] E2 node raw=%u logical_cell=%lld\n",
               raw, (long long)cell);

        if (cell < MANAGED_CELL_FIRST || cell > MANAGED_CELL_LAST) continue;
        if (seen[cell]) continue;
        seen[cell] = true;

        if (send_power_control(&nodes.n[i].id, cell, power_percent,
                               transaction, ttl_ms)) {
            sent++;
        }
    }

    free_e2_node_arr_xapp(&nodes);

    if (sent == 0) {
        printf("[XAPP-ENERGY][E2] AVISO: nenhum E2 node compatível encontrado; "
               "controle de potência não transmitido\n");
    } else {
        printf("[XAPP-ENERGY][E2] Controle transmitido para %d célula(s)\n", sent);
    }
    fflush(stdout);
    return sent;
}

/*******************************************************************************
 * EXECUÇÃO DE COMANDO
 ******************************************************************************/
static void execute_action(energy_action_e action, int ru_count, int mmwave_count,
                           int power_level, int ttl_seconds, uint64_t transaction_hint)
{
    // Aplicar estado
    if (ru_count >= 0) {
        g_xapp_state.ru_count = ru_count;
    }
    if (mmwave_count >= 0) {
        g_xapp_state.mmwave_count = mmwave_count;
    }
    if (power_level >= 0) {
        g_xapp_state.power_level = power_level;
    }
    
    // Atualizar ação
    g_xapp_state.previous_action = g_xapp_state.current_action;
    g_xapp_state.current_action = action;
    
    // Log de execução
    printf("\033[1;36m      - Executing: \033[0m%s\n", action_to_string(action));
    printf("\033[1;36m      - State: \033[0mRU=%d, mmWave=%d, Power=%d%%\n",
           g_xapp_state.ru_count, g_xapp_state.mmwave_count, g_xapp_state.power_level);

    // MAINTAIN não altera a potência do rádio: não gera controle E2.
    if (action == ACTION_MAINTAIN) {
        printf("\033[1;36m      - E2: \033[0mMAINTAIN (sem controle de potência)\n");
        return;
    }

    if (power_level < 0) {
        printf("\033[1;33m      - E2: \033[0mcomando sem power_level válido; "
               "controle não transmitido\n");
        return;
    }

    // Validar faixa e granularidade exigidas pelo ns-3
    // (mmwave-enb-net-device.cc: 25..100, múltiplo de 5).
    int power = power_level;
    if (power < RC_MIN_POWER_PERCENT) {
        printf("\033[1;33m      - E2: \033[0mpower=%d%% abaixo do mínimo; "
               "ajustado para %d%%\n", power, RC_MIN_POWER_PERCENT);
        power = RC_MIN_POWER_PERCENT;
    }
    if (power > RC_MAX_POWER_PERCENT) {
        power = RC_MAX_POWER_PERCENT;
    }
    power = ((power + 2) / 5) * 5;
    if (power > RC_MAX_POWER_PERCENT) {
        power = RC_MAX_POWER_PERCENT;
    }

    int ttl_ms = (ttl_seconds > 0 ? ttl_seconds : DEFAULT_TTL_SECONDS) * 1000;
    if (ttl_ms < RC_MIN_TTL_MS) ttl_ms = RC_MIN_TTL_MS;
    if (ttl_ms > RC_MAX_TTL_MS) ttl_ms = RC_MAX_TTL_MS;

    uint64_t transaction = next_energy_transaction(transaction_hint);

    printf("\033[1;36m      - E2: \033[0mSET_POWER power=%d%% transaction=%llu ttl=%dms\n",
           power, (unsigned long long)transaction, ttl_ms);

    apply_power_to_radio(power, ttl_ms, transaction);
}

/*******************************************************************************
 * WATCHDOG
 ******************************************************************************/
static bool check_watchdog(void)
{
    time_t now = time(NULL);
    time_t elapsed = now - g_xapp_state.last_command_time;
    
    if (elapsed > g_xapp_state.ttl_seconds) {
        // WATCHDOG TRIGGER!
        if (!g_xapp_state.watchdog_triggered) {
            printf("\n\033[1;31m[WATCHDOG] SEM COMANDO DO rApp POR %ld SEGUNDOS!\033[0m\n", elapsed);
            printf("\033[1;33m[WATCHDOG] Executando FULL_POWER (fail-safe)\033[0m\n");
            g_xapp_state.watchdog_triggers++;
            g_xapp_state.watchdog_triggered = true;
            
            // Executar FULL_POWER
            execute_action(ACTION_FULL_POWER, 1, 1, 100,
                           DEFAULT_TTL_SECONDS, 0);
            g_xapp_state.full_power_count++;
        }
        return false;  // Watchdog ativo
    }
    
    // Se watchdog estava ativo e agora recebeu comando, resetar
    if (g_xapp_state.watchdog_triggered) {
        printf("\033[1;32m[WATCHDOG] rApp recuperou! Watchdog desativado\033[0m\n");
        g_xapp_state.watchdog_triggered = false;
    }
    
    return true;  // Normal
}

/*******************************************************************************
 * THREAD DE MONITORAMENTO DE COMANDOS
 ******************************************************************************/
static void* command_monitor_thread(void* arg)
{
    (void)arg;
    
    int cycle = 0;
    
    while (g_xapp_state.running) {
        usleep(COMMAND_POLL_INTERVAL_MS * 1000);
        cycle++;
        
        // Ler comando do rApp (via socket agora)
        energy_command_t cmd = recv_command_from_socket(g_sockfd);
        
        if (cmd.valid) {
            pthread_mutex_lock(&g_mtx);
            
            // Verificar se é um comando novo (timestamp diferente)
            if (cmd.timestamp != g_xapp_state.last_command_timestamp) {
                g_xapp_state.last_command_timestamp = cmd.timestamp;
                g_xapp_state.last_command_time = time(NULL);
                g_xapp_state.ttl_seconds = cmd.ttl_seconds;
                g_xapp_state.commands_received++;
                
                // Log do comando recebido
                printf("\n\033[1;33m[ENERGY-ACTUATOR]\033[0m Novo comando recebido!\n");
                printf("  Ação: %s\n", action_to_string(cmd.action));
                printf("  Power: %d%%\n", cmd.power_level);
                printf("  RU: %d, mmWave: %d\n", cmd.ru_count, cmd.mmwave_count);
                printf("  Motivo: %s\n", cmd.reason);
                printf("  TTL: %ds\n", cmd.ttl_seconds);
                
                // Executar comando (inclui o controle E2SM-RC)
                execute_action(cmd.action, cmd.ru_count, cmd.mmwave_count,
                               cmd.power_level, cmd.ttl_seconds,
                               cmd.timestamp_ns);
                
                // Atualizar estatísticas
                switch (cmd.action) {
                    case ACTION_FULL_POWER:         g_xapp_state.full_power_count++; break;
                    case ACTION_CONDITIONAL_REDUCE: g_xapp_state.conditional_reduce_count++; break;
                    case ACTION_POWER_DOWN:         g_xapp_state.power_down_count++; break;
                    case ACTION_POWER_DOWN_ECO:     g_xapp_state.power_down_eco_count++; break;
                    case ACTION_MAINTAIN:           g_xapp_state.maintain_count++; break;
                    default: break;
                }
            }
            
            pthread_mutex_unlock(&g_mtx);
        }
        
        // Verificar watchdog
        pthread_mutex_lock(&g_mtx);
        check_watchdog();
        pthread_mutex_unlock(&g_mtx);
    }
    
    return NULL;
}

/*******************************************************************************
 * ESCRITA DE STATUS
 ******************************************************************************/
static void write_status_file(void)
{
    if (g_xapp_state.status_file) {
        rewind(g_xapp_state.status_file);
        time_t now = time(NULL);
        
        const char* action_str = action_to_string(g_xapp_state.current_action);
        const char* watchdog_str = g_xapp_state.watchdog_triggered ? "YES" : "NO";
        time_t since_last_cmd = now - g_xapp_state.last_command_time;
        
        fprintf(g_xapp_state.status_file,
                "================================================================\n"
                "              xApp ENERGY SAVER (Pure Actuator)\n"
                "================================================================\n"
                "\n"
                "STATUS:\n"
                "  Ação Atual: %s\n"
                "  RU Ativos: %d\n"
                "  mmWave Ativo: %d\n"
                "  Power Level: %d%%\n"
                "\n"
                "WATCHDOG:\n"
                "  Ativado: %s\n"
                "  Último Comando: %ld segundos atrás\n"
                "  TTL: %d segundos\n"
                "\n"
                "ESTATÍSTICAS:\n"
                "  Comandos Recebidos: %d\n"
                "  Watchdog Triggers: %d\n"
                "  FULL_POWER: %d\n"
                "  CONDITIONAL_REDUCE: %d\n"
                "  POWER_DOWN: %d\n"
                "  POWER_DOWN_ECO: %d\n"
                "  MAINTAIN: %d\n"
                "\n"
                "================================================================\n"
                "\n"
                "XAPP=energy_saver\n"
                "ACTION=%s\n"
                "RU_COUNT=%d\n"
                "MMWAVE_COUNT=%d\n"
                "POWER_LEVEL=%d\n"
                "WATCHDOG_TRIGGERED=%s\n"
                "LAST_COMMAND_AGE=%ld\n"
                "COMMANDS_RECEIVED=%d\n"
                "WATCHDOG_TRIGGERS=%d\n"
                "TIMESTAMP=%ld\n",
                action_str,
                g_xapp_state.ru_count,
                g_xapp_state.mmwave_count,
                g_xapp_state.power_level,
                watchdog_str,
                (long)since_last_cmd,
                g_xapp_state.ttl_seconds,
                g_xapp_state.commands_received,
                g_xapp_state.watchdog_triggers,
                g_xapp_state.full_power_count,
                g_xapp_state.conditional_reduce_count,
                g_xapp_state.power_down_count,
                g_xapp_state.power_down_eco_count,
                g_xapp_state.maintain_count,
                action_str,
                g_xapp_state.ru_count,
                g_xapp_state.mmwave_count,
                g_xapp_state.power_level,
                watchdog_str,
                (long)since_last_cmd,
                g_xapp_state.commands_received,
                g_xapp_state.watchdog_triggers,
                (long)now);
        fflush(g_xapp_state.status_file);
    }
}

static void init_status_file(void)
{
    const char* status_path = energy_status_path();
    ensure_parent_dir(status_path);
    g_xapp_state.status_file = fopen(status_path, "w");
    if (!g_xapp_state.status_file) {
        fprintf(stderr, "[XAPP-ENERGY] WRN: Não foi possível criar %s\n", status_path);
    }
}

static void close_status_file(void)
{
    if (g_xapp_state.status_file) {
        fclose(g_xapp_state.status_file);
        g_xapp_state.status_file = NULL;
    }
}

/*******************************************************************************
 * MAIN
 ******************************************************************************/
int main(int argc, char* argv[])
{
    fr_args_t args = init_fr_args(argc, argv);
    init_xapp_api(&args);
    
    printf("\n");
    printf("╔══════════════════════════════════════════════════════════════╗\n");
    printf("║       ENERGY SAVER xApp - Pure Actuator (GreenRAN)       ║\n");
    printf("╠══════════════════════════════════════════════════════════════╣\n");
    printf("║  ARQUITETURA: Atuador Puro Controlado pelo rApp          ║\n");
    printf("╠══════════════════════════════════════════════════════════════╣\n");
    printf("║  - Lê comandos JSON do rApp                              ║\n");
    printf("║  - Executa comandos sem decisão própria                   ║\n");
    printf("║  - Watchdog: %ds sem comando → FULL_POWER               ║\n", DEFAULT_TTL_SECONDS);
    printf("╠══════════════════════════════════════════════════════════════╣\n");
    printf("║  Comandos:                                                ║\n");
    printf("║    FULL_POWER         → RU=1, mmWave=1, 100%%             ║\n");
    printf("║    CONDITIONAL_REDUCE → RU=1, mmWave=1, 60%%              ║\n");
    printf("║    POWER_DOWN         → RU=1, mmWave=1, 50%%              ║\n");
    printf("║    POWER_DOWN_ECO     → RU=1, mmWave=1, 25%%              ║\n");
    printf("║    MAINTAIN     → Manter estado atual                     ║\n");
    printf("╚══════════════════════════════════════════════════════════════╝\n\n");
    
    // Inicializar estado
    g_xapp_state.current_action = ACTION_NONE;
    g_xapp_state.previous_action = ACTION_NONE;
    g_xapp_state.ru_count = 1;          // Começa em FULL_POWER (safe)
    g_xapp_state.mmwave_count = 1;
    g_xapp_state.power_level = 100;
    g_xapp_state.last_command_time = time(NULL);
    g_xapp_state.ttl_seconds = DEFAULT_TTL_SECONDS;
    g_xapp_state.watchdog_triggered = false;
    g_xapp_state.running = true;
    g_xapp_state.last_command_timestamp = 0;
    
    g_sockfd = init_socket();
    if (g_sockfd == -1) {
        fprintf(stderr, "[XAPP-ENERGY] ERRO: Falha ao inicializar socket\n");
        return 1;
    }
    
    init_status_file();
    ensure_parent_dir(energy_command_path());
    
    // Criar thread de monitoramento de comandos
    pthread_t cmd_thread;
    if (pthread_create(&cmd_thread, NULL, command_monitor_thread, NULL) != 0) {
        fprintf(stderr, "[XAPP-ENERGY] ERRO: Falha ao criar thread\n");
        return 1;
    }
    
    printf("[XAPP-ENERGY] Thread de monitoramento de comandos iniciada\n");
    printf("[XAPP-ENERGY] Aguardando comandos do rApp...\n\n");
    
    uint64_t start_time = time_now_us();
    const uint64_t max_runtime_s = get_max_runtime_seconds();
    int cycle = 0;
    
    while (g_xapp_state.running) {
        usleep(CONTROL_LOOP_INTERVAL_MS * 1000);
        cycle++;
        uint64_t elapsed = (time_now_us() - start_time) / 1000000;
        
        pthread_mutex_lock(&g_mtx);
        
        energy_action_e action = g_xapp_state.current_action;
        int ru = g_xapp_state.ru_count;
        int mmwave = g_xapp_state.mmwave_count;
        int power = g_xapp_state.power_level;
        bool watchdog = g_xapp_state.watchdog_triggered;
        int cmds = g_xapp_state.commands_received;
        int wd_triggers = g_xapp_state.watchdog_triggers;
        time_t since_last = time(NULL) - g_xapp_state.last_command_time;
        
        pthread_mutex_unlock(&g_mtx);
        
        // Escrever status
        write_status_file();
        
        // Display a cada 5 ciclos ou quando watchdog ativa
        if (cycle % 5 == 0 || watchdog) {
            const char* action_color = action_to_color(action);
            
            printf("\n");
            printf("================================================================\n");
            printf("           xApp ENERGY SAVER (Pure Actuator)\n");
            printf("================================================================\n");
            printf("\n");
            printf("  Ação: %s[%s]%s\n", action_color, action_to_string(action), COLOR_RESET);
            printf("\n");
            printf("  Estado:\n");
            printf("    RUs ativos: %d\n", ru);
            printf("    mmWave ativo: %d\n", mmwave);
            printf("    Power Level: %d%%\n", power);
            printf("\n");
            printf("  Watchdog:\n");
            printf("    Último comando: %ld segundos atrás\n", (long)since_last);
            printf("    TTL: %d segundos\n", g_xapp_state.ttl_seconds);
            
            if (watchdog) {
                printf("    \033[1;31m>>> WATCHDOG ATIVO - rApp pode estar offline!\033[0m\n");
            } else {
                printf("    \033[1;32m<<< NORMAL - rApp conectado\033[0m\n");
            }
            
            printf("\n");
            printf("  Estatísticas:\n");
            printf("    Comandos recebidos: %d\n", cmds);
            printf("    Watchdog triggers: %d\n", wd_triggers);
            printf("================================================================\n");
        }
        
        // Timeout de execução
        if (max_runtime_s > 0 && elapsed >= max_runtime_s) {
            printf("[XAPP-ENERGY] Tempo máximo (%llus). Encerrando...\n",
                   (unsigned long long)max_runtime_s);
            g_xapp_state.running = false;
        }
    }
    
    printf("\n[XAPP-ENERGY] Finalizando...\n");
    
    pthread_join(cmd_thread, NULL);
    
    while (try_stop_xapp_api() == false) usleep(1000);
    
    close_status_file();
    if (g_sockfd >= 0) {
        close(g_sockfd);
        unlink(energy_socket_path());
        g_sockfd = -1;
    }
    
    printf("\n╔══════════════════════════════════════════════════════════════╗\n");
    printf("║       ENERGY SAVER xApp - FINALIZADO                    ║\n");
    printf("╠══════════════════════════════════════════════════════════════╣\n");
    printf("║  Comandos Recebidos: %d                                 ║\n", g_xapp_state.commands_received);
    printf("║  Watchdog Triggers: %d                                  ║\n", g_xapp_state.watchdog_triggers);
    printf("║  FULL_POWER: %d | REDUCE: %d | DOWN: %d | MAINT: %d  ║\n",
           g_xapp_state.full_power_count,
           g_xapp_state.conditional_reduce_count,
           g_xapp_state.power_down_count,
           g_xapp_state.maintain_count);
    printf("╚══════════════════════════════════════════════════════════════╝\n");
    
    return 0;
}
