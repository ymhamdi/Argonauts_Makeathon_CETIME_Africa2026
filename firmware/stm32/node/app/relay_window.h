/*
 * relay_window - a duty 0..1 on an on/off relay (node 2's Peltier), portable C, host-tested.
 * Time-proportioning: in each window of `period_ms` the relay is on for duty x period at the
 * start, latched at the window's start (a relay must not chatter). Rules:
 *   - an on or off time shorter than min_ms is not done (duty rounded to 0 or 1 for that window);
 *   - duty 0 (an interlock, SAFE) turns the relay off AT ONCE and restarts the window;
 *   - a lower duty during a window may end the on time early; a higher one waits for the next window.
 */
#ifndef ARGONAUTS_RELAY_WINDOW_H
#define ARGONAUTS_RELAY_WINDOW_H

#include <stdbool.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    uint32_t period_ms, min_ms;
    uint32_t start_ms;      /* start of the current window */
    uint32_t on_ms;         /* on time latched for the current window */
    bool started;
} relay_window;

void relay_window_init(relay_window *w, uint32_t period_ms, uint32_t min_ms);
/* call at least every 100 ms; returns the relay state (true = on) */
bool relay_window_update(relay_window *w, double duty, uint32_t now_ms);

#ifdef __cplusplus
}
#endif
#endif /* ARGONAUTS_RELAY_WINDOW_H */
