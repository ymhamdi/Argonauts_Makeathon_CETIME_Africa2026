/* Host tests of firmware/common/uart_proto against docs/uart.md (contract v4):
 *  - CRC-16/CCITT-FALSE check value
 *  - the 6 example frames of the doc decode field by field and re-encode byte for byte
 *  - bad CRC / v3 types / unknown types / bad length are dropped and counted, and the decoder
 *    resynchronises, including on a frame that starts inside dropped bytes
 *  - seq gaps are counted, value conversions saturate and use the missing markers */
#include <math.h>

#include "test_util.h"
#include "uart_proto.h"
#include "uart_vectors.h"

typedef struct {
    up_frame frames[8];
    int n;
} sink;

static void collect(const up_frame *f, void *ctx)
{
    sink *s = ctx;
    if (s->n < 8) s->frames[s->n] = *f;
    s->n++;
}

static size_t repack(const up_frame *f, uint8_t *payload, int32_t *fields, size_t *n_fields)
{
    size_t n = 0;
    switch (f->type) {
    case UP_TYPE_TLM_NODE1: {
        up_tlm_node1 t;
        CHECK(up_unpack_node1(f->payload, f->len, &t));
        int32_t v[] = {(int32_t)t.t_ms, t.flags, t.mode, t.present, t.p_heater, t.heater_duty, t.t_top, t.t_upper,
                       t.t_lower, t.t_bot, t.pump_duty, t.vib_rms, t.flow, t.t_supply, t.t_return, t.t_amb, t.v_teg};
        memcpy(fields, v, sizeof v);
        *n_fields = sizeof v / sizeof v[0];
        n = up_pack_node1(&t, payload);
        break;
    }
    case UP_TYPE_TLM_NODE2: {
        up_tlm_node2 t;
        CHECK(up_unpack_node2(f->payload, f->len, &t));
        int32_t v[] = {(int32_t)t.t_ms, t.flags, t.mode, t.p_peltier, t.chiller_duty, t.t_cold, t.pump_duty, t.flow,
                       t.t_supply, t.t_return, t.t_amb};
        memcpy(fields, v, sizeof v);
        *n_fields = sizeof v / sizeof v[0];
        n = up_pack_node2(&t, payload);
        break;
    }
    case UP_TYPE_SETPOINT: {
        up_setpoint s;
        CHECK(up_unpack_setpoint(f->payload, f->len, &s));
        int32_t v[] = {s.setpoint_id, s.machine_idx, s.var, s.value, s.ttl_s};
        memcpy(fields, v, sizeof v);
        *n_fields = sizeof v / sizeof v[0];
        n = up_pack_setpoint(&s, payload);
        break;
    }
    case UP_TYPE_ACK: {
        up_ack a;
        CHECK(up_unpack_ack(f->payload, f->len, &a));
        int32_t v[] = {a.setpoint_id, a.status, a.applied};
        memcpy(fields, v, sizeof v);
        *n_fields = sizeof v / sizeof v[0];
        n = up_pack_ack(&a, payload);
        break;
    }
    }
    return n;
}

static void test_crc(void)
{
    CHECK_EQ_INT(up_crc16((const uint8_t *)"123456789", 9), 0x29B1);
}

static void test_doc_examples(void)
{
    for (size_t i = 0; i < N_UART_VECTORS; i++) {
        const uart_vector *v = &UART_VECTORS[i];
        up_decoder d;
        sink s = {0};
        up_decoder_init(&d);
        CHECK_EQ_INT(up_decoder_feed_buf(&d, v->frame, v->len, collect, &s), 1);
        if (s.n != 1) { printf("  vector %s did not decode\n", v->name); continue; }
        const up_frame *f = &s.frames[0];
        CHECK_EQ_INT(f->type, v->type);
        int32_t fields[32];
        size_t nf = 0;
        uint8_t payload[UP_MAX_PAYLOAD], frame[UP_MAX_FRAME];
        size_t plen = repack(f, payload, fields, &nf);
        CHECK_EQ_INT(nf, v->n_fields);
        for (size_t k = 0; k < nf && k < v->n_fields; k++)
            if (fields[k] != v->fields[k]) {
                printf("  %s field %zu: %ld != %ld\n", v->name, k, (long)fields[k], (long)v->fields[k]);
                CHECK(fields[k] == v->fields[k]);
            }
        size_t flen = up_frame_build(f->type, f->seq, payload, (uint8_t)plen, frame, sizeof frame);
        CHECK_EQ_INT(flen, v->len);
        CHECK(flen == v->len && memcmp(frame, v->frame, flen) == 0); /* byte for byte */
    }
}

static void test_bad_frames_and_resync(void)
{
    const uart_vector *a = &UART_VECTORS[0]; /* node1a, 41 bytes */
    const uart_vector *c = &UART_VECTORS[2]; /* node2a, 30 bytes */
    up_decoder d;
    sink s = {0};
    uint8_t buf[256];

    /* 1. one corrupted payload byte: dropped (bad CRC), the next good frame decodes */
    up_decoder_init(&d);
    memcpy(buf, a->frame, a->len);
    buf[10] ^= 0x01;
    memcpy(buf + a->len, a->frame, a->len);
    CHECK_EQ_INT(up_decoder_feed_buf(&d, buf, 2 * a->len, collect, &s), 1);
    CHECK_EQ_INT(d.c.bad_crc, 1);
    CHECK_EQ_INT(d.c.frames_ok, 1);

    /* 2. garbage (including a lone A5) before a frame */
    up_decoder_init(&d);
    s.n = 0;
    const uint8_t junk[] = {0x00, 0xA5, 0x11, 0xFF, 0x5A, 0xA5};
    memcpy(buf, junk, sizeof junk);
    memcpy(buf + sizeof junk, c->frame, c->len);
    CHECK_EQ_INT(up_decoder_feed_buf(&d, buf, sizeof junk + c->len, collect, &s), 1);
    CHECK(s.n == 1 && s.frames[0].type == UP_TYPE_TLM_NODE2);

    /* 3. a truncated node-1 frame (its header claims 33 bytes) with a whole node-2 frame
     *    inside the bytes it swallows, then a node-1 frame: both frames are recovered */
    up_decoder_init(&d);
    s.n = 0;
    memcpy(buf, a->frame, 10);
    memcpy(buf + 10, c->frame, c->len);
    memcpy(buf + 10 + c->len, a->frame, a->len);
    CHECK_EQ_INT(up_decoder_feed_buf(&d, buf, 10 + c->len + a->len, collect, &s), 2);
    CHECK(s.n == 2 && s.frames[0].type == UP_TYPE_TLM_NODE2 && s.frames[1].type == UP_TYPE_TLM_NODE1);
    CHECK_EQ_INT(d.c.bad_crc, 1);

    /* 4. v3 telemetry types are rejected even with a correct CRC; unknown type; bad length */
    up_decoder_init(&d);
    s.n = 0;
    uint8_t pl[UP_MAX_PAYLOAD] = {0};
    size_t n1 = up_frame_build(UP_TYPE_TLM_NODE1_V3, 1, pl, 28, buf, sizeof buf);
    size_t n2 = up_frame_build(0x42, 2, pl, 5, buf + n1, sizeof buf - n1);
    size_t n3 = up_frame_build(UP_TYPE_TLM_NODE2, 3, pl, 21, buf + n1 + n2, sizeof buf - n1 - n2); /* 21 != 22 */
    memcpy(buf + n1 + n2 + n3, c->frame, c->len);
    CHECK_EQ_INT(up_decoder_feed_buf(&d, buf, n1 + n2 + n3 + c->len, collect, &s), 1);
    CHECK_EQ_INT(d.c.v3_rejected, 1);
    CHECK_EQ_INT(d.c.bad_type, 1);
    CHECK_EQ_INT(d.c.bad_len, 1);

    /* 5. bad version byte */
    up_decoder_init(&d);
    s.n = 0;
    memcpy(buf, c->frame, c->len);
    buf[2] = 0x02;
    CHECK_EQ_INT(up_decoder_feed_buf(&d, buf, c->len, collect, &s), 0);
    CHECK_EQ_INT(d.c.bad_version, 1);
}

static void test_seq_gaps(void)
{
    up_decoder d;
    up_decoder_init(&d);
    uint8_t pl[UP_LEN_ACK] = {0}, buf[UP_MAX_FRAME];
    const uint8_t seqs[] = {0xFE, 0xFF, 0x00, 0x03}; /* wrap is not a gap; 0x00 -> 0x03 loses 2 */
    for (size_t i = 0; i < sizeof seqs; i++) {
        size_t n = up_frame_build(UP_TYPE_ACK, seqs[i], pl, UP_LEN_ACK, buf, sizeof buf);
        up_decoder_feed_buf(&d, buf, n, NULL, NULL);
    }
    CHECK_EQ_INT(d.c.frames_ok, 4);
    CHECK_EQ_INT(d.c.seq_gaps, 2);
}

static void test_values(void)
{
    double v;
    CHECK_EQ_INT(up_degc_raw(53.84), 5384);
    CHECK_EQ_INT(up_degc_raw(-12.34), -1234);
    CHECK_EQ_INT(up_degc_raw(0.125), 13);  /* exact halves: away from zero, both signs */
    CHECK_EQ_INT(up_degc_raw(-0.125), -13);
    CHECK_EQ_INT(up_degc_raw(NAN), UP_MISSING_I16);
    CHECK_EQ_INT(up_degc_raw(1e9), 32767); /* saturates, never the marker */
    CHECK_EQ_INT(up_w_raw(216.0), 2160);
    CHECK_EQ_INT(up_w_raw(-3.0), 0);
    CHECK_EQ_INT(up_lpm_raw(1.2), 1200);
    CHECK_EQ_INT(up_ratio_raw(0.72), 7200);
    CHECK_EQ_INT(up_ratio_raw(1.2), 10000);
    CHECK_EQ_INT(up_ratio_raw(-0.1), 0);
    CHECK_EQ_INT(up_ms2_raw(1.35), 1350);
    CHECK_EQ_INT(up_v_raw(0.756), 756);
    CHECK(!up_raw_i16(UP_MISSING_I16, UP_SCALE_DEGC, &v));
    CHECK(up_raw_i16(5384, UP_SCALE_DEGC, &v) && fabs(v - 53.84) < 1e-9);
    CHECK(!up_raw_u16(UP_MISSING_U16, UP_SCALE_W, &v));
    CHECK_EQ_STR(up_mode_name(UP_MODE_LOCAL_FALLBACK), "local_fallback");
    CHECK(up_mode_name(7) == NULL);
}

int main(void)
{
    test_crc();
    test_doc_examples();
    test_bad_frames_and_resync();
    test_seq_gaps();
    test_values();
    return test_summary("test_uart");
}
