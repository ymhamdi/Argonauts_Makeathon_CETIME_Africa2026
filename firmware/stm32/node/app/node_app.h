/*
 * node_app - the STM32 application core, without HAL (portable C, host tested):
 *   tick (1 Hz)  measurements -> control step (modes, interlocks) -> one telemetry frame
 *                (type 0x12 node 1 / 0x13 node 2) with the duties actually APPLIED
 *   rx           bytes from the ESP32 (USART1) -> setpoint frames -> control -> ack frames
 * The board code reads the sensors into node1_meas / node2_meas (NAN = sensor not answering:
 * sent as the missing marker, never 0), sets the PWM to node_app.ctl.applied[], and writes the
 * returned frame bytes to USART1. The STM32 -> ESP32 frame counter (seq) is shared by
 * telemetry and acks ("frame counter per direction", docs/uart.md section 2).
 */
#ifndef ARGONAUTS_NODE_APP_H
#define ARGONAUTS_NODE_APP_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "control.h"
#include "uart_proto.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {               /* node 1, one 1 Hz sample; NAN = missing */
    double p_heater;           /* W, INA226 on the heater supply */
    bool cutoff_tripped;       /* KSD301 status GPIO, debounced */
    double t_top, t_upper, t_lower, t_bot; /* degC, 4 DS18B20 in the hot tank */
    double flow;               /* L/min, flowmeter 1 (meter_out_1.flow = pump_1.flow_rate) */
    double t_supply, t_return; /* degC, pipe outlet meter */
    double t_amb;              /* degC, the node's DS18B20 in the air */
    bool vib_fitted;           /* ADXL345 on pump_1 fitted (present bit0) */
    double vib_rms;            /* m/s2 */
    bool teg_fitted;           /* TEG fitted (present bit1) */
    double v_teg;              /* V */
} node1_meas;

typedef struct {               /* node 2, one 1 Hz sample; NAN = missing */
    double t_cold;             /* degC, tank_cold_1 */
    double flow;               /* L/min, flowmeter 2 (meter_in_2.flow) */
    double t_supply;           /* degC, pipe inlet probe = meter_in_2.T_supply = chiller_1.T_drive */
    double t_return;           /* degC */
    double t_amb;              /* degC */
} node2_meas;

typedef struct {
    ctl_state ctl;
    uint8_t tx_seq;  /* next STM32 -> ESP32 frame seq */
    up_decoder rx;   /* ESP32 -> STM32 */
    uint32_t acks_dropped; /* setpoint applied but its ack did not fit in the output buffer */
    bool force_off;  /* hardware safety stop (SAFE: leak, KSD301): the platform drives every output at 0,
                      * and the telemetry reports the duties actually applied (0), not the controller's */
    bool pump_held;  /* the platform holds the pump at 0 (not armed: a bench build with no water in
                      * the loop): the telemetry reports pump duty 0, the other outputs as usual */
    double pump_test; /* bench pump test duty (0..1) the platform drives instead of the controller's,
                       * NAN = none (node_app_init): the telemetry reports it. SAFE and pump_held win. */
} node_app;

void node_app_init(node_app *a, const ctl_config *cfg);

/* control step with this sample, then the telemetry frame of the sample (t_ms = uptime).
 * Returns the frame length (41 node 1, 30 node 2), 0 if out is too small. */
size_t node_app_tick_node1(node_app *a, uint32_t now_ms, const node1_meas *m, uint8_t *out, size_t cap);
size_t node_app_tick_node2(node_app *a, uint32_t now_ms, const node2_meas *m, uint8_t *out, size_t cap);

/* bytes received from the ESP32: every valid setpoint frame is applied and answered; the ack
 * frames are written to out. Other frame types are ignored. Returns the bytes written. A
 * setpoint is applied even when its ack does not fit (counted in acks_dropped). */
size_t node_app_rx(node_app *a, uint32_t now_ms, const uint8_t *bytes, size_t n, uint8_t *out, size_t cap);

/* the payload builders on their own (used by tick) */
void node_app_fill_node1(const ctl_state *s, uint32_t t_ms, const node1_meas *m, up_tlm_node1 *t);
void node_app_fill_node2(const ctl_state *s, uint32_t t_ms, const node2_meas *m, up_tlm_node2 *t);

#ifdef __cplusplus
}
#endif
#endif /* ARGONAUTS_NODE_APP_H */
