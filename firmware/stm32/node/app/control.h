/*
 * control - the STM32's control modes, setpoint handling and interlocks
 * (docs/uart.md section 5, contract v4). Portable C, no HAL: the firmware calls it from its
 * 1 Hz loop and its UART setpoint handler; the host tests drive it with a fake clock.
 *
 * Modes (section 5.2):
 *   boot_safe       after reset, until the first valid setpoint: duty_boot_safe
 *                   (heater 0 / Peltier 0, pumps 0.3)
 *   remote          a valid setpoint less than ttl_s ago (capped at setpoint_timeout_s, 60 s:
 *                   a frame can shorten the timeout, never lengthen it): the setpoints; an actuator
 *                   without one yet keeps its boot-safe duty
 *   local_fallback  no valid setpoint for ttl_s: the local fixed schedule
 *                   (heater 0.6 / Peltier 0.25, pumps 0.6). The next valid setpoint -> remote.
 *                   Only a reset returns to boot_safe.
 *   safe            node 1 only (t_safe_trip > 0): the drip-tray leak sensor reads wet, or
 *                   T_top > control.T_safe_trip (55 degC). LATCHED: every actuator 0, setpoints
 *                   refused (ack status 2, timer untouched), until ctl_reset() (reset button /
 *                   power cycle -> boot_safe). Wins over remote and local_fallback. The reason
 *                   (ctl_state.trip) goes in the frame flags (bit2 leak, bit3 overheat).
 * Interlocks win in every mode, after the mode's duty (section 5):
 *   node 1 heater   0 while cutoff_tripped (KSD301 status; the KSD301 itself cuts the power,
 *                   this only stops a restart at full duty); 0 from T_top >= T_clamp (59 degC),
 *                   released at T_top <= T_clamp - 2 (57 degC)
 *   node 2 Peltier  0 while T_drive < T_drive_min (45 degC) or T_cold <= T_min (5 degC),
 *                   released at T_drive >= 46 and T_cold >= 6. T_drive = the pipe inlet probe
 *                   (meter_in_2.T_supply). With flow_min > 0 (rig as built): also 0 while the
 *                   drive flow (meter_in_2.flow) is below it, released at >= flow_min.
 *                   With relay_on > 0 (rig as built: TEC1-12706 on a relay): the output is ON
 *                   (duty 1) for a commanded duty >= relay_on, else OFF.
 *   a sensor an interlock needs that reads "missing" (NAN) holds that actuator at 0.
 * Every duty is clipped to 0..1 and to the node's own limit. A setpoint is a request.
 */
#ifndef ARGONAUTS_CONTROL_H
#define ARGONAUTS_CONTROL_H

#include <stdbool.h>
#include <stdint.h>

#include "uart_proto.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef enum { CTL_NODE1 = 1, CTL_NODE2 = 2 } ctl_node;
typedef enum { CTL_TRIP_NONE = 0, CTL_TRIP_LEAK = 1, CTL_TRIP_OVERHEAT = 2 } ctl_trip;
enum { CTL_MAIN = 0, CTL_PUMP = 1 }; /* actuators: machine_idx 0 (heater_1 | chiller_1) and 2 (pump_1 | pump_2) */

typedef struct {
    ctl_node node;
    double boot_duty[2];     /* duty_boot_safe: main 0, pump 0.3 */
    double fallback_duty[2]; /* local fixed schedule: heater 0.6 | Peltier 0.25, pump 0.6 */
    double max_duty[2];      /* the node's own limit (1.0) */
    uint32_t timeout_ms;     /* control.setpoint_timeout_s, used when a setpoint carries ttl_s 0 */
    double t_clamp, clamp_release_k;     /* node 1: 59, 2 */
    double t_drive_min, drive_release_k; /* node 2: 45, 1 */
    double t_min_cold, cold_release_k;   /* node 2: 5, 1 */
    double p_nominal_main;   /* node 2: P_peltier estimate = P_nominal x duty (17 W: 6 V x 2.8 A) */
    double t_safe_trip;      /* node 1: control.T_safe_trip (55); 0 = no safe trip */
    double flow_min;         /* node 2: Peltier gate on the drive flow (1.0 L/min); 0 = none */
    double relay_on;         /* node 2: relay output, ON for a duty >= relay_on (0.5); 0 = PWM */
} ctl_config;

typedef struct {
    bool cutoff_tripped; /* node 1: GPIO after the KSD301, debounced */
    double t_top;        /* node 1: tank_hot_1.T_top, NAN if missing */
    double t_drive;      /* node 2: meter_in_2.T_supply, NAN if missing */
    double t_cold;       /* node 2: tank_cold_1.T_cold, NAN if missing */
    bool leak;           /* node 1: drip-tray leak sensor (GPIO, debounced): true = wet */
    double flow;         /* node 2: meter_in_2.flow (L/min), NAN if missing */
} ctl_inputs;

typedef struct {
    ctl_config cfg;
    uint8_t mode;          /* enum up_mode */
    uint32_t last_valid_ms;
    uint32_t ttl_ms;
    bool has_sp[2];
    double sp[2];
    bool main_inhibit;     /* heater clamp (node 1) / Peltier gate (node 2), latched with hysteresis */
    uint8_t trip;          /* enum ctl_trip: why the node is in mode safe (CTL_TRIP_NONE otherwise) */
    ctl_inputs in;         /* last inputs seen */
    double applied[2];     /* duties actually applied (to the PWM, and in the telemetry frame) */
} ctl_state;

/* contract v4 defaults (contract/site.example.json, docs/uart.md section 5) */
void ctl_config_node1(ctl_config *c);
void ctl_config_node2(ctl_config *c);

void ctl_init(ctl_state *s, const ctl_config *c);
/* Call every loop iteration (at least 1 Hz) with the latest measurements: updates the mode
 * timeout and the interlocks, and recomputes the applied duties. */
void ctl_step(ctl_state *s, uint32_t now_ms, const ctl_inputs *in);
/* A setpoint frame from the ESP32: validate, apply (clipped), answer. */
up_ack ctl_on_setpoint(ctl_state *s, uint32_t now_ms, const up_setpoint *sp);

/* The explicit reset that leaves mode safe (reset button / power cycle): boot_safe, as ctl_init. */
void ctl_reset(ctl_state *s);
/* UART frame flag bits of the trip reason (UP_FLAG_TRIP_*), 0 outside mode safe */
uint8_t ctl_trip_flags(const ctl_state *s);

double ctl_applied(const ctl_state *s, int actuator);
/* node 2: estimated Peltier power for the telemetry frame (P_nominal x applied duty), W */
double ctl_p_peltier_estimate(const ctl_state *s);

#ifdef __cplusplus
}
#endif
#endif /* ARGONAUTS_CONTROL_H */
