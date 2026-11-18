/*
 * fwnode - one ARGONAUTS board (STM32 + ESP32) as a PC process, built from the firmware's own
 * portable C, unchanged:
 *   STM32  control.c (modes, interlocks, local_fallback thermostat), node_app.c (telemetry
 *          frame from the sensor values, setpoint frames -> acks)
 *   ESP32  uart_proto.c (the frame decoder), window.c (5 s window -> values JSON per machine),
 *          node_logic.c (keeper JSON -> setpoint frame, publish gate, topics), and the signing
 *          component argonauts_sign (Ed25519 envelope, libsodium)
 * Every byte between the two MCUs goes through the real UART frame codec (CRC, decoder). Only
 * the plant (sensors, actuators) and the network stay outside: virtual_board.py drives this
 * process over stdin / stdout and talks MQTT/TLS to the stack like the board would.
 *
 *   fwnode <kid>            esp32-01 (site1) or esp32-02 (site2)
 *
 * stdin, one command per line:
 *   K <key file>            the board's Ed25519 seed, a base64 file as security/keys/<kid>.key;
 *                           read here, never echoed (the dev key: never a deployment key)
 *   S <unix_ms> <values>    one 1 Hz sensor sample, "nan" = the sensor did not answer
 *                             node 1: p_heater cutoff(0|1) t_top t_upper t_lower t_bot flow
 *                                     t_supply t_return t_amb vib_rms v_teg
 *                             node 2: t_cold flow t_supply t_return t_amb
 *   W <unix_ms> <seq_first> close the 5 s window: sign every packet (seq_first, +1, ...)
 *   J <machine> <json>      a message received on argonauts/<site>/<machine>/setpoint
 * stdout:
 *   D <main> <pump> <mode>  after every S: the duties the STM32 applies (its PWM outputs)
 *   P <topic> <envelope>    after W, one line per signed packet (heartbeat then telemetry)
 *   E <packets> <gate>      end of the window: packets signed, publish gate (ok | ...)
 *   A <setpoint_id> <status> <applied>  the STM32's ack, as the ESP32 decodes it (applied -1 = missing)
 *   R <machine> <reason>    a setpoint the ESP32 refused (node_logic.c)
 */
#include <inttypes.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "argonauts_sign.h"
#include "node_app.h"
#include "node_logic.h"
#include "sodium.h"
#include "uart_proto.h"
#include "window.h"

static const node_info *NODE;
static bool node1;
static node_app STM;              /* the STM32 */
static up_decoder ESP_RX;         /* the ESP32's UART2 decoder */
static link_state LINK;
static win_node1 W1;
static win_node2 W2;
static uint8_t esp_tx_seq;        /* ESP32 -> STM32 frame seq */
static unsigned char SK[crypto_sign_SECRETKEYBYTES];
static bool have_key;
static int64_t t0_ms = -1, last_ms;
/* chiller_1.COP_nominal, meter_in_2.rho / c_p (contract v4; the board keeps them in NVS) */
static const win_chiller_params CHILLER = {0.7, 1.0, 4186.0};

static uint32_t uptime(int64_t unix_ms)
{
    if (t0_ms < 0) t0_ms = unix_ms;
    return (uint32_t)(unix_ms - t0_ms);
}

/* bytes on the STM32 -> ESP32 wire: decode like the ESP32 does */
static void esp32_rx(const uint8_t *b, size_t n, uint32_t now)
{
    up_frame f;
    for (size_t i = 0; i < n; i++) {
        up_decoder_push(&ESP_RX, b[i]);
        while (up_decoder_pop(&ESP_RX, &f)) {
            if (f.type == UP_TYPE_TLM_NODE1 && node1) {
                up_tlm_node1 t;
                if (up_unpack_node1(f.payload, f.len, &t)) {
                    win_node1_add(&W1, &t);
                    link_on_frame(&LINK, now);
                }
            } else if (f.type == UP_TYPE_TLM_NODE2 && !node1) {
                up_tlm_node2 t;
                if (up_unpack_node2(f.payload, f.len, &t)) {
                    win_node2_add(&W2, &t);
                    link_on_frame(&LINK, now);
                }
            } else if (f.type == UP_TYPE_ACK) {
                up_ack a;
                if (up_unpack_ack(f.payload, f.len, &a)) {
                    double applied = -1.0; /* -1: the ack carries the missing marker */
                    up_raw_u16(a.applied, UP_SCALE_RATIO, &applied);
                    printf("A %u %u %.4f\n", a.setpoint_id, a.status, applied);
                }
            }
        }
    }
}

static double num(char **p)
{
    char *end;
    double v = strtod(*p, &end);
    if (end == *p) return NAN;
    *p = end;
    return v;
}

static void cmd_sample(char *p)
{
    int64_t unix_ms = (int64_t)num(&p);
    last_ms = unix_ms;
    uint32_t now = uptime(unix_ms);
    uint8_t frame[UP_MAX_FRAME];
    size_t n;
    if (node1) {
        node1_meas m;
        m.p_heater = num(&p);
        m.cutoff_tripped = num(&p) > 0.5;
        m.t_top = num(&p);
        m.t_upper = num(&p);
        m.t_lower = num(&p);
        m.t_bot = num(&p);
        m.flow = num(&p);
        m.t_supply = num(&p);
        m.t_return = num(&p);
        m.t_amb = num(&p);
        m.vib_rms = num(&p);
        m.v_teg = num(&p);
        m.vib_fitted = isfinite(m.vib_rms);
        m.teg_fitted = isfinite(m.v_teg);
        n = node_app_tick_node1(&STM, now, &m, frame, sizeof frame);
    } else {
        node2_meas m;
        m.t_cold = num(&p);
        m.flow = num(&p);
        m.t_supply = num(&p);
        m.t_return = num(&p);
        m.t_amb = num(&p);
        n = node_app_tick_node2(&STM, now, &m, frame, sizeof frame);
    }
    esp32_rx(frame, n, now);
    printf("D %.4f %.4f %s\n", ctl_applied(&STM.ctl, CTL_MAIN), ctl_applied(&STM.ctl, CTL_PUMP),
           up_mode_name(STM.ctl.mode));
}

static const char *GATE[] = {"ok", "link_down", "no_clock", "no_data"};

static void sign_and_print(const char *machine, const char *kind, uint64_t seq, int64_t ts, const char *json)
{
    static char env[ARGONAUTS_ENVELOPE_MAX];
    char topic[96];
    if (!topic_for(NODE->site, machine, kind, topic, sizeof topic)) return;
    esp_err_t e = argonauts_build_envelope(SK, NODE->kid, machine, seq, ts, "measured", json, env, sizeof env);
    if (e != ESP_OK) {
        printf("X sign %s %d\n", machine, (int)e);
        return;
    }
    printf("P %s %s\n", topic, env);
}

static void cmd_window(char *p)
{
    int64_t unix_ms = (int64_t)num(&p);
    uint64_t seq = (uint64_t)strtoull(p, NULL, 10);
    uint32_t now = uptime(unix_ms);
    uint16_t frames = node1 ? W1.frames : W2.frames;
    uint8_t mode = node1 ? W1.mode : W2.mode;
    pub_gate g = publish_gate(&LINK, now, unix_ms / 1000, frames);
    unsigned used = 0;
    if (g == PUB_OK && have_key) {
        win_machine m[WIN_MAX_MACHINES];
        size_t dropped = 0;
        size_t k = node1 ? win_node1_render(&W1, m, &dropped) : win_node2_render(&W2, &CHILLER, m, &dropped);
        char hb[64];
        bool have_hb = win_heartbeat_json(frames, mode, hb, sizeof hb);
        for (uint8_t i = 0; i < NODE->n_machines; i++) {   /* site.json order, like the boards */
            const char *mach = NODE->machines[i];
            /* the heartbeat (the mode) BEFORE the telemetry: the gateway must know a board is in
             * local_fallback before it compares that window's duty with the twin */
            if (have_hb) sign_and_print(mach, "heartbeat", seq + used++, unix_ms, hb);
            for (size_t j = 0; j < k; j++)
                if (!strcmp(m[j].machine, mach)) sign_and_print(mach, "telemetry", seq + used++, unix_ms, m[j].json);
        }
        if (dropped) printf("X dropped %zu\n", dropped);
    }
    printf("E %u %s\n", used, have_key ? GATE[g] : "no_key");
    if (node1) win_node1_reset(&W1);
    else win_node2_reset(&W2);
}

static void cmd_setpoint(char *p)
{
    char machine[40] = "";
    int off = 0;
    if (sscanf(p, "%39s %n", machine, &off) < 1) return;
    const char *json = p + off;
    size_t len = strcspn(json, "\r\n");
    up_setpoint sp;
    sp_result r = setpoint_from_json(NODE, machine, json, len, last_ms, &sp);
    if (r != SP_OK) {
        printf("R %s %s\n", machine, sp_result_name(r));
        return;
    }
    uint8_t payload[UP_LEN_SETPOINT], frame[UP_MAX_FRAME], back[4 * UP_MAX_FRAME];
    size_t n = up_frame_build(UP_TYPE_SETPOINT, esp_tx_seq++, payload, (uint8_t)up_pack_setpoint(&sp, payload),
                              frame, sizeof frame);
    uint32_t now = uptime(last_ms);
    size_t k = node_app_rx(&STM, now, frame, n, back, sizeof back);  /* ESP32 -> STM32 -> ack */
    esp32_rx(back, k, now);
}

static void cmd_key(char *p)
{
    p[strcspn(p, "\r\n")] = 0;
    FILE *f = fopen(p, "r");
    char b64[128] = "";
    if (!f || !fgets(b64, sizeof b64, f)) {
        printf("X key unreadable\n");
        if (f) fclose(f);
        return;
    }
    fclose(f);
    unsigned char seed[crypto_sign_SEEDBYTES], pk[crypto_sign_PUBLICKEYBYTES];
    size_t n = 0;
    if (sodium_base642bin(seed, sizeof seed, b64, strcspn(b64, "\r\n"), NULL, &n, NULL,
                          sodium_base64_VARIANT_ORIGINAL) != 0 || n != sizeof seed) {
        printf("X key bad\n");
    } else {
        crypto_sign_seed_keypair(pk, SK, seed);
        have_key = true;
        char hex[2 * sizeof pk + 1];
        printf("K %s\n", sodium_bin2hex(hex, sizeof hex, pk, sizeof pk)); /* the PUBLIC key only */
    }
    sodium_memzero(seed, sizeof seed);
    sodium_memzero(b64, sizeof b64);
}

int main(int argc, char **argv)
{
    if (argc < 2 || !(NODE = node_by_kid(argv[1]))) {
        fprintf(stderr, "usage: fwnode esp32-01|esp32-02\n");
        return 2;
    }
    if (sodium_init() < 0) return 2;
    node1 = NODE->telemetry_type == UP_TYPE_TLM_NODE1;
    ctl_config cfg;
    if (node1) ctl_config_node1(&cfg);
    else ctl_config_node2(&cfg);
    node_app_init(&STM, &cfg);
    up_decoder_init(&ESP_RX);
    win_node1_reset(&W1);
    win_node2_reset(&W2);
    setvbuf(stdout, NULL, _IOLBF, 0);
    static char line[8192];
    while (fgets(line, sizeof line, stdin)) {
        char *p = line + 2;
        switch (line[0]) {
        case 'K': cmd_key(p); break;
        case 'S': cmd_sample(p); break;
        case 'W': cmd_window(p); break;
        case 'J': cmd_setpoint(p); break;
        default: break;
        }
        fflush(stdout);
    }
    sodium_memzero(SK, sizeof SK);
    return 0;
}
