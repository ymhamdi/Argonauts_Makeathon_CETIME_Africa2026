/*
 * status_led - node 1's three status LEDs (red PA6, yellow PB0, green PA4), portable C, host-tested.
 * Exactly one LED is lit at a time, by priority (first match wins):
 *   red    steady    SAFE: a hardware safety stop (leak detected, or the KSD301 tripped when fitted)
 *   red    blinking  a probe the current mode needs is missing (node 1: T_top outside boot_safe)
 *   yellow blinking  vibration (pump_1) above its threshold
 *   yellow steady    local_fallback
 *   green  steady    remote
 *   green  blinking  boot_safe (also the start-up state)
 * Blinking = 1 Hz, 50 % (500 ms on, 500 ms off).
 */
#ifndef ARGONAUTS_STATUS_LED_H
#define ARGONAUTS_STATUS_LED_H

#include <stdbool.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef enum { LED_OFF = 0, LED_STEADY, LED_BLINK, LED_SLOW, LED_FLICKER } led_pattern;
/* LED_SLOW: 0.5 Hz (1 s on, 1 s off); LED_FLICKER: 5 Hz (100 ms on, 100 ms off) */

typedef struct {
    uint8_t mode;               /* enum up_mode (uart_proto.h) */
    bool safe;                  /* hardware safety stop */
    bool probe_missing;         /* a probe the mode needs reads "missing" */
    bool vibration_high;        /* vib_rms above the threshold */
} led_inputs;

typedef struct {
    led_pattern red, yellow, green;
} led_state;

led_state status_led(const led_inputs *in);
/* Node 1 as built has ONE (green) LED: the whole state in one pattern, by the same priority:
 * SAFE flicker 5 Hz, probe missing blink 1 Hz, local_fallback slow 0.5 Hz, remote steady,
 * boot_safe blink 1 Hz. (Vibration has no pattern of its own here.) */
led_pattern status_led_single(const led_inputs *in);
/* the pin level of a pattern at now_ms (true = lit) */
bool led_lit(led_pattern p, uint32_t now_ms);

#ifdef __cplusplus
}
#endif
#endif /* ARGONAUTS_STATUS_LED_H */
