/*
 * uart_proto - STM32 <-> ESP32 UART frames of docs/uart.md (contract v4).
 *
 * Portable C99, no HAL, no malloc: the same file is compiled into the STM32 firmware, the
 * ESP32 firmware and the PC host tests (firmware/tests/host).
 *
 *   frame = A5 5A | ver 01 | type | seq | len | payload[len] | CRC16 (LE, over ver..payload)
 *   CRC-16/CCITT-FALSE: poly 0x1021, init 0xFFFF, no reflection, no final XOR (0x29B1 for "123456789")
 *
 * Every field is packed explicitly, little-endian, one byte at a time: never memcpy a struct
 * (padding and byte order would leak into the wire format).
 *
 * Telemetry values travel as the scaled integers of docs/uart.md section 3 (raw / scale =
 * value) with the "missing sensor" markers below; the conversions to and from floats are
 * the up_*_raw / up_raw_* helpers.
 */
#ifndef UART_PROTO_H
#define UART_PROTO_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* ---------------------------------------------------------------- frame */
#define UP_SOF0 0xA5
#define UP_SOF1 0x5A
#define UP_VERSION 0x01
#define UP_MAX_PAYLOAD 64
#define UP_HEADER_LEN 6 /* SOF(2) ver type seq len */
#define UP_MAX_FRAME (UP_HEADER_LEN + UP_MAX_PAYLOAD + 2)

enum up_type {
    UP_TYPE_TLM_NODE1_V3 = 0x10, /* rejected (v3 layout) */
    UP_TYPE_TLM_NODE2_V3 = 0x11, /* rejected (v3 layout) */
    UP_TYPE_TLM_NODE1 = 0x12,    /* telemetry node 1, contract v4 */
    UP_TYPE_TLM_NODE2 = 0x13,    /* telemetry node 2, contract v4 */
    UP_TYPE_SETPOINT = 0x20,
    UP_TYPE_ACK = 0x21,
};

/* payload lengths (docs/uart.md section 4 / 5) */
#define UP_LEN_TLM_NODE1 33
#define UP_LEN_TLM_NODE2 22
#define UP_LEN_SETPOINT 8
#define UP_LEN_ACK 5

/* ---------------------------------------------------------------- value encoding (section 3) */
#define UP_MISSING_I16 ((int16_t)-32768) /* 0x8000: degC, V */
#define UP_MISSING_U16 ((uint16_t)0xFFFF) /* W, L/min, ratio, m/s2 */

/* scales: raw = value * scale */
#define UP_SCALE_DEGC 100.0
#define UP_SCALE_W 10.0
#define UP_SCALE_LPM 1000.0
#define UP_SCALE_RATIO 10000.0
#define UP_SCALE_MS2 1000.0
#define UP_SCALE_V 1000.0

/* control mode byte (section 5.2) */
enum up_mode { UP_MODE_BOOT_SAFE = 0, UP_MODE_REMOTE = 1, UP_MODE_LOCAL_FALLBACK = 2, UP_MODE_SAFE = 3 };
const char *up_mode_name(uint8_t mode); /* "boot_safe" | "remote" | "local_fallback" | "safe", NULL if unknown */

/* node 1 flags / present bits */
#define UP_FLAG_CUTOFF_TRIPPED 0x01 /* heater_1.cutoff_tripped (KSD301 status, never the interlock) */
#define UP_FLAG_LEAK 0x02           /* tank_hot_1.leak: the drip-tray sensor reads wet (if present bit2) */
#define UP_FLAG_TRIP_LEAK 0x04      /* mode safe, latched by the leak sensor */
#define UP_FLAG_TRIP_OVERHEAT 0x08  /* mode safe, latched by T_top > control.T_safe_trip */
#define UP_PRESENT_LEAK 0x04        /* tank_hot_1.leak sensor fitted */
#define UP_PRESENT_VIB_RMS 0x01     /* pump_1.vib_rms fitted (ADXL345) */
#define UP_PRESENT_V_TEG 0x02       /* teg_1.V_teg fitted (TEG) */
/* why a node is in mode safe, from the flags of its frame: "leak" | "overheat", NULL if none */
const char *up_trip_name(uint8_t flags);

/* setpoint var, ack status */
#define UP_VAR_DUTY 0x01
enum up_ack_status { UP_ACK_APPLIED = 0, UP_ACK_CLIPPED = 1, UP_ACK_INTERLOCK = 2, UP_ACK_UNKNOWN = 3 };

/* machine_idx (section 5.1) */
enum up_machine_idx { UP_IDX_HEATER_OR_CHILLER = 0, UP_IDX_TANK = 1, UP_IDX_PUMP = 2, UP_IDX_METER = 3,
                      UP_IDX_AMBIENT = 4, UP_IDX_TEG = 5 };

/* float <-> scaled integer. A non-finite value (NAN) means "no valid sample" -> marker.
 * Out-of-range values saturate (never wrap). */
int16_t up_degc_raw(double v);
uint16_t up_w_raw(double v);
uint16_t up_lpm_raw(double v);
uint16_t up_ratio_raw(double v); /* clamped to 0..1 (raw <= 10000) */
uint16_t up_ms2_raw(double v);
int16_t up_v_raw(double v);
/* scaled integer -> value, false if it is the missing marker */
bool up_raw_i16(int16_t raw, double scale, double *out);
bool up_raw_u16(uint16_t raw, double scale, double *out);

/* ---------------------------------------------------------------- payloads (scaled integers) */
typedef struct {            /* type 0x12, 33 bytes, field order of docs/uart.md section 4 */
    uint32_t t_ms;          /* STM32 uptime */
    uint8_t flags;          /* bit0 heater_1.cutoff_tripped */
    uint8_t mode;           /* enum up_mode */
    uint8_t present;        /* bit0 vib_rms, bit1 V_teg */
    uint16_t p_heater;      /* W  x10  (INA226) */
    uint16_t heater_duty;   /* ratio x10000, applied */
    int16_t t_top, t_upper, t_lower, t_bot; /* degC x100 */
    uint16_t pump_duty;     /* ratio x10000, applied */
    uint16_t vib_rms;       /* m/s2 x1000, optional */
    uint16_t flow;          /* L/min x1000, meter_out_1.flow (= pump_1.flow_rate, shared) */
    int16_t t_supply, t_return, t_amb; /* degC x100 */
    int16_t v_teg;          /* V x1000, optional */
} up_tlm_node1;

typedef struct {            /* type 0x13, 22 bytes */
    uint32_t t_ms;
    uint8_t flags;          /* reserved, 0 */
    uint8_t mode;
    uint16_t p_peltier;     /* W x10 (estimated P_nominal x duty by default) */
    uint16_t chiller_duty;  /* ratio x10000, applied */
    int16_t t_cold;         /* degC x100 */
    uint16_t pump_duty;     /* ratio x10000 */
    uint16_t flow;          /* L/min x1000, meter_in_2.flow */
    int16_t t_supply;       /* degC x100, meter_in_2.T_supply (= chiller_1.T_drive, shared) */
    int16_t t_return, t_amb;
} up_tlm_node2;

typedef struct {            /* type 0x20, 8 bytes */
    uint16_t setpoint_id;
    uint8_t machine_idx;
    uint8_t var;            /* UP_VAR_DUTY */
    uint16_t value;         /* ratio x10000 */
    uint16_t ttl_s;         /* always control.setpoint_timeout_s = 60 */
} up_setpoint;

typedef struct {            /* type 0x21, 5 bytes */
    uint16_t setpoint_id;
    uint8_t status;         /* enum up_ack_status */
    uint16_t applied;       /* ratio x10000 */
} up_ack;

/* payload <-> struct. pack returns the payload length; unpack returns false on a wrong length */
size_t up_pack_node1(const up_tlm_node1 *t, uint8_t out[UP_LEN_TLM_NODE1]);
size_t up_pack_node2(const up_tlm_node2 *t, uint8_t out[UP_LEN_TLM_NODE2]);
size_t up_pack_setpoint(const up_setpoint *s, uint8_t out[UP_LEN_SETPOINT]);
size_t up_pack_ack(const up_ack *a, uint8_t out[UP_LEN_ACK]);
bool up_unpack_node1(const uint8_t *p, size_t n, up_tlm_node1 *t);
bool up_unpack_node2(const uint8_t *p, size_t n, up_tlm_node2 *t);
bool up_unpack_setpoint(const uint8_t *p, size_t n, up_setpoint *s);
bool up_unpack_ack(const uint8_t *p, size_t n, up_ack *a);

/* ---------------------------------------------------------------- frames */
uint16_t up_crc16(const uint8_t *p, size_t n);

/* Build a whole frame. Returns its length, 0 if len > UP_MAX_PAYLOAD or cap is too small. */
size_t up_frame_build(uint8_t type, uint8_t seq, const uint8_t *payload, uint8_t len, uint8_t *out, size_t cap);

typedef struct {
    uint8_t type;
    uint8_t seq;
    uint8_t len;
    uint8_t payload[UP_MAX_PAYLOAD];
} up_frame;

typedef struct {
    uint32_t frames_ok;
    uint32_t bad_crc;
    uint32_t bad_version;
    uint32_t bad_len;     /* len > 64 or not the length of its type */
    uint32_t bad_type;    /* unknown type */
    uint32_t v3_rejected; /* 0x10 / 0x11: v3 telemetry layouts, never decoded */
    uint32_t seq_gaps;    /* frames lost according to seq (wraps at 255) */
    uint32_t bytes_skipped; /* bytes dropped while hunting for A5 5A */
} up_counters;

/* Streaming decoder: push bytes as they arrive, pop the valid frames. After a bad SOF,
 * version, type, length or CRC the frame is dropped, counted, and the decoder resynchronises
 * on the next A5 5A, including one that starts inside the dropped bytes (so one byte can
 * complete more than one frame: they wait in a small queue). Not thread-safe: push and pop
 * from the same task, or guard them. */
#define UP_DECODER_QUEUE 4

typedef struct {
    uint8_t buf[UP_MAX_FRAME];
    size_t n; /* bytes of the frame being assembled */
    bool have_seq;
    uint8_t last_seq;
    up_frame q[UP_DECODER_QUEUE];
    uint8_t q_head, q_count;
    uint32_t q_overflow; /* valid frames dropped because nobody popped them */
    up_counters c;
} up_decoder;

void up_decoder_init(up_decoder *d);
void up_decoder_push(up_decoder *d, uint8_t byte);
bool up_decoder_pop(up_decoder *d, up_frame *out); /* oldest valid frame, false if none */
/* push a buffer and hand every valid frame to on_frame; returns the number of frames */
size_t up_decoder_feed_buf(up_decoder *d, const uint8_t *p, size_t n,
                           void (*on_frame)(const up_frame *f, void *ctx), void *ctx);

/* expected payload length of a known, accepted type; 0 for unknown or rejected types */
uint8_t up_type_len(uint8_t type);

#ifdef __cplusplus
}
#endif
#endif /* UART_PROTO_H */
