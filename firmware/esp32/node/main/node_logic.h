/*
 * node_logic - the ESP32's decisions that need no ESP-IDF (portable C, host tested):
 *   node map      kid (from NVS) -> site, machines, actuators (contract/site.example.json,
 *                 docs/uart.md section 5.1); one code base for esp32-01 and esp32-02
 *   setpoints     the keeper's JSON on argonauts/<site>/<machine>/setpoint
 *                 (docs/dashboard-api.md section 10) -> validated -> UART setpoint frame 0x20.
 *                 The ESP32 forwards, it never interprets plans; the STM32 still clips.
 *   publish gate  no valid UART frame for 3 s -> publish nothing (telemetry AND heartbeats), so
 *                 the gateway shows the node offline instead of stale values; never publish
 *                 before SNTP (Unix time < 1700000000: the gateway rejects clocks off by > 5 min)
 *   topics        argonauts/<site>/<machine>/<telemetry|heartbeat|setpoint>
 */
#ifndef ARGONAUTS_NODE_LOGIC_H
#define ARGONAUTS_NODE_LOGIC_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "uart_proto.h"

#ifdef __cplusplus
extern "C" {
#endif

/* ---------------------------------------------------------------- node map */
#define NODE_MAX_MACHINES 6

typedef struct {
    const char *kid;    /* esp32-01 | esp32-02 */
    const char *site;   /* site1 | site2 */
    uint8_t telemetry_type; /* UP_TYPE_TLM_NODE1 | UP_TYPE_TLM_NODE2 */
    const char *machines[NODE_MAX_MACHINES]; /* site.json order = machine_idx (section 5.1) */
    uint8_t n_machines;
} node_info;

const node_info *node_by_kid(const char *kid); /* NULL for an unknown kid (refuse to start) */
int node_machine_idx(const node_info *n, const char *machine); /* -1 if not this node's */
bool node_is_actuator(const node_info *n, const char *machine); /* machine_idx 0 or 2 */

/* ---------------------------------------------------------------- setpoints */
typedef enum {
    SP_OK = 0,
    SP_BAD_JSON,      /* not a flat JSON object, or a field of the wrong type */
    SP_BAD_VERSION,   /* "v" missing or not 1 */
    SP_WRONG_MACHINE, /* payload machine != topic machine */
    SP_NOT_ACTUATOR,  /* not one of this node's actuators */
    SP_BAD_VAR,       /* "var" != "duty" */
    SP_BAD_VALUE,     /* value missing, not a number, or outside 0..1 */
    SP_MIRROR,        /* mirror_of set: a twin setpoint, never for a real board */
    SP_BAD_ID,        /* setpoint_id missing or not a non-negative integer */
    SP_EXPIRED,       /* valid_until (Unix ms) already passed on the SNTP clock */
} sp_result;

#define SP_FRAME_TTL_S 60 /* control.setpoint_timeout_s: the ttl_s of every setpoint frame */

const char *sp_result_name(sp_result r);
/* topic_machine = the <machine> of the topic the message came on. setpoint_id is carried
 * modulo 65536 (16-bit field of the frame; it is only echoed in the ack). now_unix_ms = the
 * SNTP clock: a message whose valid_until is earlier is refused (0 = clock unknown, not
 * checked). The keeper already stops sending at valid_until: belt and braces. */
sp_result setpoint_from_json(const node_info *n, const char *topic_machine, const char *json, size_t len,
                             int64_t now_unix_ms, up_setpoint *out);

/* ---------------------------------------------------------------- publish gate */
#define LINK_TIMEOUT_MS 3000
#define MIN_VALID_UNIX_S 1700000000LL

typedef struct {
    bool have_frame;
    uint32_t last_frame_ms; /* monotonic ms of the last valid telemetry frame */
} link_state;

typedef enum { PUB_OK = 0, PUB_LINK_DOWN, PUB_NO_CLOCK, PUB_NO_DATA } pub_gate;

void link_on_frame(link_state *l, uint32_t now_ms);
bool link_up(const link_state *l, uint32_t now_ms);
pub_gate publish_gate(const link_state *l, uint32_t now_ms, int64_t unix_s, uint16_t window_frames);

/* ---------------------------------------------------------------- topics */
/* "argonauts/<site>/<machine>/<kind>"; returns the length, 0 if it does not fit */
size_t topic_for(const char *site, const char *machine, const char *kind, char *out, size_t cap);

#ifdef __cplusplus
}
#endif
#endif /* ARGONAUTS_NODE_LOGIC_H */
