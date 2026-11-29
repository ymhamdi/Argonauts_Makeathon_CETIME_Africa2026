/*
 * status_led.c - see status_led.h.
 */
#include "status_led.h"

#include "uart_proto.h"

led_state status_led(const led_inputs *in)
{
    led_state s = {LED_OFF, LED_OFF, LED_OFF};
    if (in->safe) s.red = LED_STEADY;
    else if (in->probe_missing) s.red = LED_BLINK;
    else if (in->vibration_high) s.yellow = LED_BLINK;
    else if (in->mode == UP_MODE_LOCAL_FALLBACK) s.yellow = LED_STEADY;
    else if (in->mode == UP_MODE_REMOTE) s.green = LED_STEADY;
    else s.green = LED_BLINK; /* boot_safe, and anything unknown */
    return s;
}

led_pattern status_led_single(const led_inputs *in)
{
    if (in->safe) return LED_FLICKER;
    if (in->probe_missing) return LED_BLINK;
    if (in->mode == UP_MODE_LOCAL_FALLBACK) return LED_SLOW;
    if (in->mode == UP_MODE_REMOTE) return LED_STEADY;
    return LED_BLINK; /* boot_safe, and anything unknown */
}

bool led_lit(led_pattern p, uint32_t now_ms)
{
    if (p == LED_STEADY) return true;
    if (p == LED_BLINK) return (now_ms % 1000u) < 500u;
    if (p == LED_SLOW) return (now_ms % 2000u) < 1000u;
    if (p == LED_FLICKER) return (now_ms % 200u) < 100u;
    return false;
}
