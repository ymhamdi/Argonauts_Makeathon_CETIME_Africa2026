/*
 * window - the ESP32's 5 s window (docs/uart.md section 4.2-4.3, reference
 * security/argosec/window.py). Portable C: built into the ESP-IDF app and the host tests.
 *
 * The STM32 sends one telemetry frame per second; at the end of each window the ESP32 turns
 * the frames of the window into one "values" JSON object per machine:
 *   mean   temperatures, powers, flows, vib_rms, V_teg (mean of the valid samples)
 *   last   every duty (the last valid sample); the control mode for the heartbeat
 *   any    heater_1.cutoff_tripped (true if true in any frame)
 *   formula  chiller_1.Q_drive, COP_used, Q_cold, from the meter_in_2 values signed in the
 *            SAME window (so anyone can recompute them from the two signed packets)
 * A variable with no valid sample (all 0x8000 / 0xFFFF) is null; an optional sensor whose
 * `present` bit was never set in the window is left out (not fitted). Variables appear in the
 * contract's order (docs/variables.md); shared sensors are sent once, by the machine that owns
 * them (pump_1.flow_rate = meter_out_1.flow, chiller_1.T_drive = meter_in_2.T_supply).
 * Number formats: degC %.2f, W %.1f, L/min %.3f, duty %.4f, m/s2 %.3f, V %.3f.
 */
#ifndef ARGONAUTS_WINDOW_H
#define ARGONAUTS_WINDOW_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "uart_proto.h"

#ifdef __cplusplus
extern "C" {
#endif

#ifndef WIN_JSON_MAX
#define WIN_JSON_MAX 192 /* one machine's values object; the worst case (every field at its widest)
                          * is tested to fit (test_window.c) */
#endif
#define WIN_MAX_MACHINES 6

typedef struct {
    double sum;
    uint16_t n_valid;
    bool seen; /* the variable was in at least one frame (optional sensor fitted) */
} win_mean;

typedef struct {
    double last;
    bool valid;
    bool seen;
} win_last;

typedef struct {
    uint16_t frames;
    uint8_t mode; /* of the last frame */
    bool cutoff_any;
    bool leak_seen, leak_any; /* tank_hot_1.leak: sensor fitted in a frame, wet in any frame */
    uint8_t trip_flags;       /* UP_FLAG_TRIP_* of the last frame (mode safe reason) */
    win_mean p_heater, t_top, t_upper, t_lower, t_bot, vib_rms, flow, t_supply, t_return, t_amb, v_teg;
    win_last heater_duty, pump_duty;
} win_node1;

typedef struct {
    uint16_t frames;
    uint8_t mode;
    win_mean p_peltier, t_cold, flow, t_supply, t_return, t_amb;
    win_last chiller_duty, pump_duty;
} win_node2;

typedef struct {
    double cop_nominal; /* chiller_1.COP_nominal (0.7), kept in NVS so it can be updated */
    double rho;         /* meter_in_2.rho, kg/L (1.0) */
    double c_p;         /* meter_in_2.c_p, J/(kg K) (4186) */
} win_chiller_params;

typedef struct {
    const char *machine;
    char json[WIN_JSON_MAX];
} win_machine;

void win_node1_reset(win_node1 *w);
void win_node1_add(win_node1 *w, const up_tlm_node1 *t);
void win_node2_reset(win_node2 *w);
void win_node2_add(win_node2 *w, const up_tlm_node2 *t);

/* Values per machine for the window (machines in site.json order, only those with at least
 * one variable). Returns the number of machines written to out, 0 if the window has no frame
 * (then nothing is published: the gateway shows the node offline). A machine whose JSON does
 * not fit WIN_JSON_MAX is left out and counted in *dropped (may be NULL): log it; a truncated
 * object is never published. */
size_t win_node1_render(const win_node1 *w, win_machine out[WIN_MAX_MACHINES], size_t *dropped);
size_t win_node2_render(const win_node2 *w, const win_chiller_params *p, win_machine out[WIN_MAX_MACHINES],
                        size_t *dropped);

/* The heartbeat values of every machine of the node: {"mode":"remote"} (mode of the last
 * frame). Returns false if there was no frame in the window. */
bool win_heartbeat_json(uint16_t frames, uint8_t mode, char *out, size_t cap);
/* The same, in mode safe with the reason: {"mode":"safe","trip":"leak"} (trip: up_trip_name of
 * the last frame's flags; NULL = none). */
bool win_heartbeat_json_trip(uint16_t frames, uint8_t mode, const char *trip, char *out, size_t cap);

#ifdef __cplusplus
}
#endif
#endif /* ARGONAUTS_WINDOW_H */
