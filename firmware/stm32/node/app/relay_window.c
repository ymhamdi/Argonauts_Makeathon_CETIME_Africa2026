/*
 * relay_window.c - see relay_window.h.
 */
#include "relay_window.h"

static uint32_t on_time(const relay_window *w, double duty)
{
    if (!(duty > 0.0)) return 0; /* also NAN */
    if (duty > 1.0) duty = 1.0;
    uint32_t on = (uint32_t)(duty * (double)w->period_ms + 0.5);
    if (on < w->min_ms) return 0;                         /* too short a pulse: off this window */
    if (w->period_ms - on < w->min_ms) return w->period_ms; /* too short a gap: on all the window */
    return on;
}

void relay_window_init(relay_window *w, uint32_t period_ms, uint32_t min_ms)
{
    w->period_ms = period_ms ? period_ms : 1;
    w->min_ms = min_ms;
    w->start_ms = 0;
    w->on_ms = 0;
    w->started = false;
}

bool relay_window_update(relay_window *w, double duty, uint32_t now_ms)
{
    uint32_t want = on_time(w, duty);
    if (want == 0) { /* off at once, a new window starts when the duty comes back */
        w->started = false;
        w->on_ms = 0;
        return false;
    }
    if (!w->started || (uint32_t)(now_ms - w->start_ms) >= w->period_ms) { /* wrap-safe */
        w->started = true;
        w->start_ms = now_ms;
        w->on_ms = want;
    } else if (want < w->on_ms) {
        w->on_ms = want; /* lower: may end the on time early; higher: next window */
    }
    return (uint32_t)(now_ms - w->start_ms) < w->on_ms;
}
