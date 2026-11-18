/*
 * uart_proto.c - see uart_proto.h and docs/uart.md (contract v4).
 */
#include "uart_proto.h"

#include <math.h>
#include <string.h>

/* ---------------------------------------------------------------- little-endian helpers */
static void put_u8(uint8_t **p, uint8_t v) { *(*p)++ = v; }
static void put_u16(uint8_t **p, uint16_t v)
{
    *(*p)++ = (uint8_t)(v & 0xFF);
    *(*p)++ = (uint8_t)(v >> 8);
}
static void put_i16(uint8_t **p, int16_t v) { put_u16(p, (uint16_t)v); }
static void put_u32(uint8_t **p, uint32_t v)
{
    put_u16(p, (uint16_t)(v & 0xFFFF));
    put_u16(p, (uint16_t)(v >> 16));
}
static uint8_t get_u8(const uint8_t **p) { return *(*p)++; }
static uint16_t get_u16(const uint8_t **p)
{
    uint16_t v = (uint16_t)((*p)[0] | ((uint16_t)(*p)[1] << 8));
    *p += 2;
    return v;
}
static int16_t get_i16(const uint8_t **p) { return (int16_t)get_u16(p); }
static uint32_t get_u32(const uint8_t **p)
{
    uint32_t lo = get_u16(p);
    uint32_t hi = get_u16(p);
    return lo | (hi << 16);
}

/* ---------------------------------------------------------------- values */
const char *up_mode_name(uint8_t mode)
{
    switch (mode) {
    case UP_MODE_BOOT_SAFE: return "boot_safe";
    case UP_MODE_REMOTE: return "remote";
    case UP_MODE_LOCAL_FALLBACK: return "local_fallback";
    case UP_MODE_SAFE: return "safe";
    default: return NULL;
    }
}

const char *up_trip_name(uint8_t flags)
{
    if (flags & UP_FLAG_TRIP_LEAK) return "leak";
    if (flags & UP_FLAG_TRIP_OVERHEAT) return "overheat";
    return NULL;
}

static int16_t to_i16(double v, double scale)
{
    if (!isfinite(v)) return UP_MISSING_I16;
    double r = round(v * scale); /* halves away from zero: symmetric for negative values */
    if (r < -32767.0) r = -32767.0; /* -32768 is the missing marker */
    if (r > 32767.0) r = 32767.0;
    return (int16_t)r;
}

static uint16_t to_u16(double v, double scale)
{
    if (!isfinite(v)) return UP_MISSING_U16;
    double r = round(v * scale); /* halves away from zero: symmetric for negative values */
    if (r < 0.0) r = 0.0;
    if (r > 65534.0) r = 65534.0; /* 65535 is the missing marker */
    return (uint16_t)r;
}

int16_t up_degc_raw(double v) { return to_i16(v, UP_SCALE_DEGC); }
uint16_t up_w_raw(double v) { return to_u16(v, UP_SCALE_W); }
uint16_t up_lpm_raw(double v) { return to_u16(v, UP_SCALE_LPM); }
uint16_t up_ms2_raw(double v) { return to_u16(v, UP_SCALE_MS2); }
int16_t up_v_raw(double v) { return to_i16(v, UP_SCALE_V); }
uint16_t up_ratio_raw(double v)
{
    if (!isfinite(v)) return UP_MISSING_U16;
    if (v < 0.0) v = 0.0;
    if (v > 1.0) v = 1.0;
    return to_u16(v, UP_SCALE_RATIO);
}

bool up_raw_i16(int16_t raw, double scale, double *out)
{
    if (raw == UP_MISSING_I16) return false;
    *out = raw / scale;
    return true;
}

bool up_raw_u16(uint16_t raw, double scale, double *out)
{
    if (raw == UP_MISSING_U16) return false;
    *out = raw / scale;
    return true;
}

/* ---------------------------------------------------------------- payloads */
size_t up_pack_node1(const up_tlm_node1 *t, uint8_t out[UP_LEN_TLM_NODE1])
{
    uint8_t *p = out;
    put_u32(&p, t->t_ms);
    put_u8(&p, t->flags);
    put_u8(&p, t->mode);
    put_u8(&p, t->present);
    put_u16(&p, t->p_heater);
    put_u16(&p, t->heater_duty);
    put_i16(&p, t->t_top);
    put_i16(&p, t->t_upper);
    put_i16(&p, t->t_lower);
    put_i16(&p, t->t_bot);
    put_u16(&p, t->pump_duty);
    put_u16(&p, t->vib_rms);
    put_u16(&p, t->flow);
    put_i16(&p, t->t_supply);
    put_i16(&p, t->t_return);
    put_i16(&p, t->t_amb);
    put_i16(&p, t->v_teg);
    return (size_t)(p - out);
}

bool up_unpack_node1(const uint8_t *p, size_t n, up_tlm_node1 *t)
{
    if (n != UP_LEN_TLM_NODE1) return false;
    t->t_ms = get_u32(&p);
    t->flags = get_u8(&p);
    t->mode = get_u8(&p);
    t->present = get_u8(&p);
    t->p_heater = get_u16(&p);
    t->heater_duty = get_u16(&p);
    t->t_top = get_i16(&p);
    t->t_upper = get_i16(&p);
    t->t_lower = get_i16(&p);
    t->t_bot = get_i16(&p);
    t->pump_duty = get_u16(&p);
    t->vib_rms = get_u16(&p);
    t->flow = get_u16(&p);
    t->t_supply = get_i16(&p);
    t->t_return = get_i16(&p);
    t->t_amb = get_i16(&p);
    t->v_teg = get_i16(&p);
    return true;
}

size_t up_pack_node2(const up_tlm_node2 *t, uint8_t out[UP_LEN_TLM_NODE2])
{
    uint8_t *p = out;
    put_u32(&p, t->t_ms);
    put_u8(&p, t->flags);
    put_u8(&p, t->mode);
    put_u16(&p, t->p_peltier);
    put_u16(&p, t->chiller_duty);
    put_i16(&p, t->t_cold);
    put_u16(&p, t->pump_duty);
    put_u16(&p, t->flow);
    put_i16(&p, t->t_supply);
    put_i16(&p, t->t_return);
    put_i16(&p, t->t_amb);
    return (size_t)(p - out);
}

bool up_unpack_node2(const uint8_t *p, size_t n, up_tlm_node2 *t)
{
    if (n != UP_LEN_TLM_NODE2) return false;
    t->t_ms = get_u32(&p);
    t->flags = get_u8(&p);
    t->mode = get_u8(&p);
    t->p_peltier = get_u16(&p);
    t->chiller_duty = get_u16(&p);
    t->t_cold = get_i16(&p);
    t->pump_duty = get_u16(&p);
    t->flow = get_u16(&p);
    t->t_supply = get_i16(&p);
    t->t_return = get_i16(&p);
    t->t_amb = get_i16(&p);
    return true;
}

size_t up_pack_setpoint(const up_setpoint *s, uint8_t out[UP_LEN_SETPOINT])
{
    uint8_t *p = out;
    put_u16(&p, s->setpoint_id);
    put_u8(&p, s->machine_idx);
    put_u8(&p, s->var);
    put_u16(&p, s->value);
    put_u16(&p, s->ttl_s);
    return (size_t)(p - out);
}

bool up_unpack_setpoint(const uint8_t *p, size_t n, up_setpoint *s)
{
    if (n != UP_LEN_SETPOINT) return false;
    s->setpoint_id = get_u16(&p);
    s->machine_idx = get_u8(&p);
    s->var = get_u8(&p);
    s->value = get_u16(&p);
    s->ttl_s = get_u16(&p);
    return true;
}

size_t up_pack_ack(const up_ack *a, uint8_t out[UP_LEN_ACK])
{
    uint8_t *p = out;
    put_u16(&p, a->setpoint_id);
    put_u8(&p, a->status);
    put_u16(&p, a->applied);
    return (size_t)(p - out);
}

bool up_unpack_ack(const uint8_t *p, size_t n, up_ack *a)
{
    if (n != UP_LEN_ACK) return false;
    a->setpoint_id = get_u16(&p);
    a->status = get_u8(&p);
    a->applied = get_u16(&p);
    return true;
}

/* ---------------------------------------------------------------- frames */
uint16_t up_crc16(const uint8_t *p, size_t n)
{
    uint16_t crc = 0xFFFF;
    while (n--) {
        crc = (uint16_t)(crc ^ (uint16_t)((uint16_t)*p++ << 8));
        for (int i = 0; i < 8; i++)
            crc = (crc & 0x8000u) ? (uint16_t)((uint16_t)(crc << 1) ^ 0x1021u) : (uint16_t)(crc << 1);
    }
    return crc;
}

uint8_t up_type_len(uint8_t type)
{
    switch (type) {
    case UP_TYPE_TLM_NODE1: return UP_LEN_TLM_NODE1;
    case UP_TYPE_TLM_NODE2: return UP_LEN_TLM_NODE2;
    case UP_TYPE_SETPOINT: return UP_LEN_SETPOINT;
    case UP_TYPE_ACK: return UP_LEN_ACK;
    default: return 0;
    }
}

size_t up_frame_build(uint8_t type, uint8_t seq, const uint8_t *payload, uint8_t len, uint8_t *out, size_t cap)
{
    size_t total = (size_t)UP_HEADER_LEN + len + 2;
    if (len > UP_MAX_PAYLOAD || cap < total) return 0;
    out[0] = UP_SOF0;
    out[1] = UP_SOF1;
    out[2] = UP_VERSION;
    out[3] = type;
    out[4] = seq;
    out[5] = len;
    if (len) memcpy(out + UP_HEADER_LEN, payload, len);
    uint16_t crc = up_crc16(out + 2, (size_t)4 + len);
    out[UP_HEADER_LEN + len] = (uint8_t)(crc & 0xFF);
    out[UP_HEADER_LEN + len + 1] = (uint8_t)(crc >> 8);
    return total;
}

/* ---------------------------------------------------------------- streaming decoder */
enum { CHK_INCOMPLETE, CHK_COMPLETE, CHK_FAIL };

void up_decoder_init(up_decoder *d) { memset(d, 0, sizeof *d); }

/* Validate the bytes assembled so far (buf[0..n)): incomplete, a complete valid frame, or a
 * failure (counted). */
static int check(up_decoder *d)
{
    const uint8_t *b = d->buf;
    size_t n = d->n;
    if (n >= 2 && b[1] != UP_SOF1) return CHK_FAIL; /* not a SOF after all: just skip the A5 */
    if (n >= 3 && b[2] != UP_VERSION) { d->c.bad_version++; return CHK_FAIL; }
    if (n >= 4) {
        if (b[3] == UP_TYPE_TLM_NODE1_V3 || b[3] == UP_TYPE_TLM_NODE2_V3) { d->c.v3_rejected++; return CHK_FAIL; }
        if (!up_type_len(b[3])) { d->c.bad_type++; return CHK_FAIL; }
    }
    if (n >= 6 && (b[5] > UP_MAX_PAYLOAD || b[5] != up_type_len(b[3]))) { d->c.bad_len++; return CHK_FAIL; }
    if (n < UP_HEADER_LEN || n < (size_t)UP_HEADER_LEN + b[5] + 2) return CHK_INCOMPLETE;
    size_t len = b[5];
    uint16_t crc = (uint16_t)(b[UP_HEADER_LEN + len] | ((uint16_t)b[UP_HEADER_LEN + len + 1] << 8));
    if (crc != up_crc16(b + 2, 4 + len)) { d->c.bad_crc++; return CHK_FAIL; }
    return CHK_COMPLETE;
}

static void emit(up_decoder *d)
{
    up_frame f;
    f.type = d->buf[3];
    f.seq = d->buf[4];
    f.len = d->buf[5];
    memcpy(f.payload, d->buf + UP_HEADER_LEN, f.len);
    if (d->have_seq && f.seq != (uint8_t)(d->last_seq + 1))
        d->c.seq_gaps += (uint8_t)(f.seq - d->last_seq - 1);
    d->have_seq = true;
    d->last_seq = f.seq;
    d->c.frames_ok++;
    if (d->q_count == UP_DECODER_QUEUE) { /* nobody popped: drop the oldest */
        d->q_head = (uint8_t)((d->q_head + 1) % UP_DECODER_QUEUE);
        d->q_count--;
        d->q_overflow++;
    }
    d->q[(d->q_head + d->q_count) % UP_DECODER_QUEUE] = f;
    d->q_count++;
}

/* drop the first k bytes of buf */
static void shift(up_decoder *d, size_t k)
{
    memmove(d->buf, d->buf + k, d->n - k);
    d->n -= k;
}

void up_decoder_push(up_decoder *d, uint8_t byte)
{
    if (d->n == 0 && byte != UP_SOF0) { d->c.bytes_skipped++; return; }
    d->buf[d->n++] = byte;
    for (;;) {
        int r = check(d);
        if (r == CHK_INCOMPLETE) return;
        if (r == CHK_COMPLETE) {
            size_t total = (size_t)UP_HEADER_LEN + d->buf[5] + 2;
            emit(d);
            shift(d, total);
        } else {
            /* resync: the next A5 after the start of the dropped frame */
            size_t i = 1;
            while (i < d->n && d->buf[i] != UP_SOF0) i++;
            d->c.bytes_skipped += (uint32_t)i;
            shift(d, i);
        }
        if (d->n == 0) return;
    }
}

bool up_decoder_pop(up_decoder *d, up_frame *out)
{
    if (!d->q_count) return false;
    *out = d->q[d->q_head];
    d->q_head = (uint8_t)((d->q_head + 1) % UP_DECODER_QUEUE);
    d->q_count--;
    return true;
}

size_t up_decoder_feed_buf(up_decoder *d, const uint8_t *p, size_t n,
                           void (*on_frame)(const up_frame *f, void *ctx), void *ctx)
{
    size_t frames = 0;
    up_frame f;
    for (size_t i = 0; i < n; i++) {
        up_decoder_push(d, p[i]);
        while (up_decoder_pop(d, &f)) {
            frames++;
            if (on_frame) on_frame(&f, ctx);
        }
    }
    return frames;
}
