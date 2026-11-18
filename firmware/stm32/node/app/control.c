/*
 * control.c - see control.h.
 */
#include "control.h"

#include <math.h>
#include <string.h>

void ctl_config_node1(ctl_config *c)
{
    memset(c, 0, sizeof *c);
    c->node = CTL_NODE1;
    c->boot_duty[CTL_MAIN] = 0.0;     /* heater_1.duty_boot_safe */
    c->boot_duty[CTL_PUMP] = 0.3;     /* pump_1.duty_boot_safe */
    c->fallback_duty[CTL_MAIN] = 1.0; /* docs/uart.md section 5.2: local thermostat, heater on */
    c->fallback_duty[CTL_PUMP] = 0.6; /* 1.2 L/min: inside the YF-S201 range */
    c->fb_lo = 50.0;                  /* heater on at T_top <= 50 degC ... */
    c->fb_hi = 53.0;                  /* ... off from 53 degC (inside the MPC's 55) */
    c->max_duty[CTL_MAIN] = 1.0;
    c->max_duty[CTL_PUMP] = 1.0;
    c->timeout_ms = 60000;            /* control.setpoint_timeout_s */
    c->t_clamp = 59.0;                /* heater_1.T_clamp */
    c->clamp_release_k = 2.0;
}

void ctl_config_node2(ctl_config *c)
{
    memset(c, 0, sizeof *c);
    c->node = CTL_NODE2;
    c->boot_duty[CTL_MAIN] = 0.0;      /* chiller_1.duty_boot_safe */
    c->boot_duty[CTL_PUMP] = 0.3;      /* pump_2.duty_boot_safe */
    c->fallback_duty[CTL_MAIN] = 0.5;  /* local thermostat, Peltier on */
    c->fallback_duty[CTL_PUMP] = 0.6;
    c->fb_lo = 10.0;                   /* Peltier off at T_cold <= 10 degC ... */
    c->fb_hi = 12.0;                   /* ... on from 12 degC (tank_cold_1 nominal) */
    c->max_duty[CTL_MAIN] = 1.0;
    c->max_duty[CTL_PUMP] = 1.0;
    c->timeout_ms = 60000;
    c->t_drive_min = 45.0;             /* chiller_1.T_drive_min */
    c->drive_release_k = 1.0;
    c->t_min_cold = 5.0;               /* tank_cold_1.T_min */
    c->cold_release_k = 1.0;
    c->p_nominal_main = 60.0;          /* chiller_1.P_nominal */
}

void ctl_init(ctl_state *s, const ctl_config *c)
{
    memset(s, 0, sizeof *s);
    s->cfg = *c;
    s->mode = UP_MODE_BOOT_SAFE;
    s->ttl_ms = c->timeout_ms;
    s->main_inhibit = true; /* until the first valid reading says otherwise */
    s->fb_on = true;        /* the fallback band starts "on"; the first reading decides */
    s->in.t_top = s->in.t_drive = s->in.t_cold = NAN;
    s->applied[CTL_MAIN] = 0.0;
    s->applied[CTL_PUMP] = c->boot_duty[CTL_PUMP];
}

static double clip(double v, double hi)
{
    if (!(v > 0.0)) return 0.0; /* also NAN */
    return v > hi ? hi : v;
}

/* latch the main actuator's interlock from the inputs (hysteresis) */
static void update_interlock(ctl_state *s)
{
    const ctl_config *c = &s->cfg;
    const ctl_inputs *in = &s->in;
    if (c->node == CTL_NODE1) {
        if (!isfinite(in->t_top) || in->t_top >= c->t_clamp) s->main_inhibit = true;
        else if (in->t_top <= c->t_clamp - c->clamp_release_k) s->main_inhibit = false;
    } else {
        if (!isfinite(in->t_drive) || !isfinite(in->t_cold) || in->t_drive < c->t_drive_min ||
            in->t_cold <= c->t_min_cold)
            s->main_inhibit = true;
        else if (in->t_drive >= c->t_drive_min + c->drive_release_k && in->t_cold >= c->t_min_cold + c->cold_release_k)
            s->main_inhibit = false;
    }
}

/* the local_fallback thermostat band of the main actuator (hysteresis), from the same sensor
 * as its interlock: node 1 heater on at T_top <= fb_lo, off from fb_hi; node 2 Peltier on
 * from T_cold >= fb_hi, off at fb_lo. A missing reading keeps the band as it is (the
 * interlock already holds the actuator at 0). Updated in every mode, used in local_fallback. */
static void update_fallback_band(ctl_state *s)
{
    const ctl_config *c = &s->cfg;
    if (c->node == CTL_NODE1) {
        if (!isfinite(s->in.t_top)) return;
        if (s->in.t_top <= c->fb_lo) s->fb_on = true;
        else if (s->in.t_top >= c->fb_hi) s->fb_on = false;
    } else {
        if (!isfinite(s->in.t_cold)) return;
        if (s->in.t_cold >= c->fb_hi) s->fb_on = true;
        else if (s->in.t_cold <= c->fb_lo) s->fb_on = false;
    }
}

static bool main_blocked(const ctl_state *s)
{
    return s->main_inhibit || (s->cfg.node == CTL_NODE1 && s->in.cutoff_tripped);
}

static double commanded(const ctl_state *s, int a)
{
    switch (s->mode) {
    case UP_MODE_REMOTE: return s->has_sp[a] ? s->sp[a] : s->cfg.boot_duty[a];
    case UP_MODE_LOCAL_FALLBACK: return (a == CTL_MAIN && !s->fb_on) ? 0.0 : s->cfg.fallback_duty[a];
    default: return s->cfg.boot_duty[a];
    }
}

static void apply(ctl_state *s)
{
    for (int a = 0; a < 2; a++) s->applied[a] = clip(commanded(s, a), s->cfg.max_duty[a]);
    if (main_blocked(s)) s->applied[CTL_MAIN] = 0.0;
}

static void update_mode(ctl_state *s, uint32_t now_ms)
{
    if (s->mode == UP_MODE_REMOTE && (uint32_t)(now_ms - s->last_valid_ms) >= s->ttl_ms) /* wrap-safe */
        s->mode = UP_MODE_LOCAL_FALLBACK;
}

void ctl_step(ctl_state *s, uint32_t now_ms, const ctl_inputs *in)
{
    s->in = *in;
    update_mode(s, now_ms);
    update_interlock(s);
    update_fallback_band(s);
    apply(s);
}

up_ack ctl_on_setpoint(ctl_state *s, uint32_t now_ms, const up_setpoint *sp)
{
    up_ack ack = {sp->setpoint_id, UP_ACK_UNKNOWN, UP_MISSING_U16};
    int a = sp->machine_idx == UP_IDX_HEATER_OR_CHILLER ? CTL_MAIN : sp->machine_idx == UP_IDX_PUMP ? CTL_PUMP : -1;
    if (a < 0 || sp->var != UP_VAR_DUTY || sp->value == UP_MISSING_U16) return ack; /* status 3, timer untouched */

    double requested = sp->value / UP_SCALE_RATIO;
    double v = clip(requested, 1.0);
    v = clip(v, s->cfg.max_duty[a]);
    s->sp[a] = v;
    s->has_sp[a] = true;
    s->mode = UP_MODE_REMOTE; /* the 60 s timer restarts on every valid setpoint */
    s->last_valid_ms = now_ms;
    /* the frame's ttl_s may shorten the timeout, never lengthen it: a bad or forged frame cannot
     * keep the board in remote past control.setpoint_timeout_s (60 s) */
    uint32_t ttl = (uint32_t)sp->ttl_s * 1000u;
    s->ttl_ms = (ttl && ttl < s->cfg.timeout_ms) ? ttl : s->cfg.timeout_ms;
    update_interlock(s);
    apply(s);

    ack.applied = up_ratio_raw(s->applied[a]);
    if (a == CTL_MAIN && main_blocked(s) && v > 0.0) ack.status = UP_ACK_INTERLOCK;
    else if (v != requested) ack.status = UP_ACK_CLIPPED;
    else ack.status = UP_ACK_APPLIED;
    return ack;
}

double ctl_applied(const ctl_state *s, int actuator) { return s->applied[actuator]; }

double ctl_p_peltier_estimate(const ctl_state *s) { return s->cfg.p_nominal_main * s->applied[CTL_MAIN]; }
