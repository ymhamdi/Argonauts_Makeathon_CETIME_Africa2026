/*
 * node_logic.c - see node_logic.h.
 */
#include "node_logic.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* ---------------------------------------------------------------- node map (contract v4) */
static const node_info NODES[] = {
    {"esp32-01", "site1", UP_TYPE_TLM_NODE1,
     {"heater_1", "tank_hot_1", "pump_1", "meter_out_1", "ambient_1", "teg_1"}, 6},
    {"esp32-02", "site2", UP_TYPE_TLM_NODE2,
     {"chiller_1", "tank_cold_1", "pump_2", "meter_in_2", "ambient_2"}, 5},
};

const node_info *node_by_kid(const char *kid)
{
    for (size_t i = 0; kid && i < sizeof NODES / sizeof NODES[0]; i++)
        if (strcmp(NODES[i].kid, kid) == 0) return &NODES[i];
    return NULL;
}

int node_machine_idx(const node_info *n, const char *machine)
{
    for (uint8_t i = 0; machine && i < n->n_machines; i++)
        if (strcmp(n->machines[i], machine) == 0) return i;
    return -1;
}

bool node_is_actuator(const node_info *n, const char *machine)
{
    int i = node_machine_idx(n, machine);
    return i == UP_IDX_HEATER_OR_CHILLER || i == UP_IDX_PUMP;
}

/* ---------------------------------------------------------------- a flat JSON object */
typedef enum { JV_STRING, JV_NUMBER, JV_TRUE, JV_FALSE, JV_NULL } jv_type;

typedef struct {
    char key[24];
    jv_type type;
    char str[72];
    double num;
    bool is_int;
} jpair;

#define JMAX 16

static const char *skip_ws(const char *p, const char *end)
{
    while (p < end && (*p == ' ' || *p == '\t' || *p == '\n' || *p == '\r')) p++;
    return p;
}

/* a JSON string at p (after the opening quote) into out; returns the char after the closing
 * quote, NULL on error. \uXXXX is refused (no machine id or var needs it). */
static const char *parse_string(const char *p, const char *end, char *out, size_t cap)
{
    size_t n = 0;
    while (p < end && *p != '"') {
        char c = *p++;
        if (c == '\\') {
            if (p >= end) return NULL;
            char e = *p++;
            switch (e) {
            case '"': case '\\': case '/': c = e; break;
            case 'n': c = '\n'; break;
            case 't': c = '\t'; break;
            case 'r': c = '\r'; break;
            case 'b': c = '\b'; break;
            case 'f': c = '\f'; break;
            default: return NULL;
            }
        } else if ((unsigned char)c < 0x20) {
            return NULL;
        }
        if (n + 1 >= cap) return NULL;
        out[n++] = c;
    }
    if (p >= end) return NULL;
    out[n] = 0;
    return p + 1;
}

static int parse_flat(const char *json, size_t len, jpair *pairs, int max)
{
    const char *p = json, *end = json + len;
    int n = 0;
    p = skip_ws(p, end);
    if (p >= end || *p++ != '{') return -1;
    p = skip_ws(p, end);
    if (p < end && *p == '}') return 0;
    for (;;) {
        if (n == max) return -1;
        jpair *j = &pairs[n];
        memset(j, 0, sizeof *j);
        p = skip_ws(p, end);
        if (p >= end || *p++ != '"') return -1;
        if (!(p = parse_string(p, end, j->key, sizeof j->key))) return -1;
        p = skip_ws(p, end);
        if (p >= end || *p++ != ':') return -1;
        p = skip_ws(p, end);
        if (p >= end) return -1;
        if (*p == '"') {
            j->type = JV_STRING;
            if (!(p = parse_string(p + 1, end, j->str, sizeof j->str))) return -1;
        } else if ((size_t)(end - p) >= 4 && !strncmp(p, "null", 4)) {
            j->type = JV_NULL;
            p += 4;
        } else if ((size_t)(end - p) >= 4 && !strncmp(p, "true", 4)) {
            j->type = JV_TRUE;
            p += 4;
        } else if ((size_t)(end - p) >= 5 && !strncmp(p, "false", 5)) {
            j->type = JV_FALSE;
            p += 5;
        } else if (*p == '-' || (*p >= '0' && *p <= '9')) {
            char tok[40];
            size_t k = 0;
            bool frac = false;
            while (p < end && k + 1 < sizeof tok && strchr("+-0123456789.eE", *p)) {
                if (*p == '.' || *p == 'e' || *p == 'E') frac = true;
                tok[k++] = *p++;
            }
            tok[k] = 0;
            char *stop;
            j->num = strtod(tok, &stop);
            if (*stop || !isfinite(j->num)) return -1;
            j->type = JV_NUMBER;
            j->is_int = !frac;
        } else {
            return -1; /* nested objects / arrays: not in a setpoint */
        }
        n++;
        p = skip_ws(p, end);
        if (p >= end) return -1;
        if (*p == ',') { p++; continue; }
        if (*p == '}') {
            p = skip_ws(p + 1, end);
            return p == end ? n : -1;
        }
        return -1;
    }
}

static const jpair *get(const jpair *pairs, int n, const char *key)
{
    for (int i = 0; i < n; i++)
        if (!strcmp(pairs[i].key, key)) return &pairs[i];
    return NULL;
}

/* ---------------------------------------------------------------- setpoints */
const char *sp_result_name(sp_result r)
{
    static const char *names[] = {"ok", "bad_json", "bad_version", "wrong_machine", "not_an_actuator",
                                  "bad_var", "bad_value", "mirror", "bad_id", "expired"};
    return (unsigned)r < sizeof names / sizeof names[0] ? names[r] : "?";
}

sp_result setpoint_from_json(const node_info *n, const char *topic_machine, const char *json, size_t len,
                             int64_t now_unix_ms, up_setpoint *out)
{
    jpair pairs[JMAX];
    int np = parse_flat(json, len, pairs, JMAX);
    if (np < 0) return SP_BAD_JSON;
    const jpair *v = get(pairs, np, "v"), *mach = get(pairs, np, "machine"), *var = get(pairs, np, "var"),
                *val = get(pairs, np, "value"), *id = get(pairs, np, "setpoint_id"),
                *mirror = get(pairs, np, "mirror_of"), *until = get(pairs, np, "valid_until");
    if (!v || v->type != JV_NUMBER || v->num != 1.0) return SP_BAD_VERSION;
    if (!mach || mach->type != JV_STRING || !topic_machine || strcmp(mach->str, topic_machine)) return SP_WRONG_MACHINE;
    if (!node_is_actuator(n, mach->str)) return SP_NOT_ACTUATOR;
    if (mirror && mirror->type != JV_NULL) return SP_MIRROR;
    if (!var || var->type != JV_STRING || strcmp(var->str, "duty")) return SP_BAD_VAR;
    if (!val || val->type != JV_NUMBER || val->num < 0.0 || val->num > 1.0) return SP_BAD_VALUE;
    if (!id || id->type != JV_NUMBER || !id->is_int || id->num < 0.0) return SP_BAD_ID;
    if (now_unix_ms > 0 && until && until->type == JV_NUMBER && (double)now_unix_ms > until->num)
        return SP_EXPIRED;
    out->setpoint_id = (uint16_t)fmod(id->num, 65536.0);
    out->machine_idx = (uint8_t)node_machine_idx(n, mach->str);
    out->var = UP_VAR_DUTY;
    out->value = up_ratio_raw(val->num);
    out->ttl_s = SP_FRAME_TTL_S;
    return SP_OK;
}

/* ---------------------------------------------------------------- publish gate */
void link_on_frame(link_state *l, uint32_t now_ms)
{
    l->have_frame = true;
    l->last_frame_ms = now_ms;
}

bool link_up(const link_state *l, uint32_t now_ms)
{
    return l->have_frame && (uint32_t)(now_ms - l->last_frame_ms) < LINK_TIMEOUT_MS;
}

pub_gate publish_gate(const link_state *l, uint32_t now_ms, int64_t unix_s, uint16_t window_frames)
{
    if (unix_s < MIN_VALID_UNIX_S) return PUB_NO_CLOCK;
    if (!link_up(l, now_ms)) return PUB_LINK_DOWN;
    if (!window_frames) return PUB_NO_DATA;
    return PUB_OK;
}

/* ---------------------------------------------------------------- topics */
size_t topic_for(const char *site, const char *machine, const char *kind, char *out, size_t cap)
{
    int n = snprintf(out, cap, "argonauts/%s/%s/%s", site, machine, kind);
    return (n > 0 && (size_t)n < cap) ? (size_t)n : 0;
}
