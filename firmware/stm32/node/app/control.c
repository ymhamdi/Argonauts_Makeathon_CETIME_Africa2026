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
    c->fallback_duty[CTL_MAIN] = 0.6; /* docs/uart.md section 5.2 */
    c->fallback_duty[CTL_PUMP] = 0.6; /* 1.2 L/min: inside the YF-S201 range */
    c->max_duty[CTL_MAIN] = 1.0;
    c->max_duty[CTL_PUMP] = 1.0;
    c->timeout_ms = 60000;            /* control.setpoint_timeout_s */
    c->t_clamp = 59.0;                /* heater_1.T_clamp */
    c->clamp_release_k = 2.0;
    c->t_safe_trip = 55.0;            /* control.T_safe_trip */
}

void ctl_config_node2(ctl_config *c)
{
    memset(c, 0, sizeof *c);
    c->node = CTL_NODE2;
    c->boot_duty[CTL_MAIN] = 0.0;      /* chiller_1.duty_boot_safe */
    c->boot_duty[CTL_PUMP] = 0.3;      /* pump_2.duty_boot_safe */
    c->fallback_duty[CTL_MAIN] = 0.25;
    c->fallback_duty[CTL_PUMP] = 0.6;
    c->max_duty[CTL_MAIN] = 1.0;
    c->max_duty[CTL_PUMP] = 1.0;
    c->timeout_ms = 60000;
    c->t_drive_min = 45.0;             /* chiller_1.T_drive_min */
    c->drive_release_k = 1.0;
    c->t_min_cold = 5.0;               /* tank_cold_1.T_min */
    c->cold_release_k = 1.0;
    c->p_nominal_main = 17.0;          /* chiller_1.P_nominal: TEC1-12706 at 6 V x 2.8 A */
    c->flow_min = 1.0;                 /* meter_in_2.flow_range_min: no drive water, no chiller */
    c->relay_on = 0.5;                 /* the Peltier is on a relay (rig as built) */
}

void ctl_init(ctl_state *s, const ctl_config *c)
{
    memset(s, 0, sizeof *s);
    s->cfg = *c;
    s->mode = UP_MODE_BOOT_SAFE;
    s->ttl_ms = c->timeout_ms;
    s->main_inhibit = true; /* until the first valid reading says otherwise */
    s->in.t_top = s->in.t_drive = s->in.t_cold = s->in.flow = NAN;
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
        bool no_flow = c->flow_min > 0.0 && !(in->flow >= c->flow_min); /* also NAN */
        if (!isfinite(in->t_drive) || !isfinite(in->t_cold) || in->t_drive < c->t_drive_min ||
            in->t_cold <= c->t_min_cold || no_flow)
            s->main_inhibit = true;
        else if (in->t_drive >= c->t_drive_min + c->drive_release_k && in->t_cold >= c->t_min_cold + c->cold_release_k)
            s->main_inhibit = false;
    }
}

static bool main_blocked(const ctl_state *s)
{
    return s->main_inhibit || (s->cfg.node == CTL_NODE1 && s->in.cutoff_tripped);
}

static double commanded(const ctl_state *s, int a)
{
    switch (s->mode) {
    case UP_MODE_SAFE: return 0.0;
    case UP_MODE_REMOTE: return s->has_sp[a] ? s->sp[a] : s->cfg.boot_duty[a];
    case UP_MODE_LOCAL_FALLBACK: return s->cfg.fallback_duty[a];
    default: return s->cfg.boot_duty[a];
    }
}

static void apply(ctl_state *s)
{
    for (int a = 0; a < 2; a++) s->applied[a] = clip(commanded(s, a), s->cfg.max_duty[a]);
    if (main_blocked(s)) s->applied[CTL_MAIN] = 0.0;
    else if (s->cfg.relay_on > 0.0) s->applied[CTL_MAIN] = s->applied[CTL_MAIN] >= s->cfg.relay_on ? 1.0 : 0.0;
}

/* node 1: latch mode safe on a wet leak sensor or T_top above T_safe_trip (a missing T_top never trips) */
static void update_safe(ctl_state *s)
{
    const ctl_config *c = &s->cfg;
    if (s->mode == UP_MODE_SAFE || c->node != CTL_NODE1 || !(c->t_safe_trip > 0.0)) return;
    if (s->in.leak) s->trip = CTL_TRIP_LEAK;
    else if (isfinite(s->in.t_top) && s->in.t_top > c->t_safe_trip) s->trip = CTL_TRIP_OVERHEAT;
    else return;
    s->mode = UP_MODE_SAFE;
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
    update_safe(s);
    update_interlock(s);
    apply(s);
}

void ctl_reset(ctl_state *s)
{
    ctl_config c = s->cfg;
    ctl_init(s, &c);
}

uint8_t ctl_trip_flags(const ctl_state *s)
{
    if (s->mode != UP_MODE_SAFE) return 0;
    return s->trip == CTL_TRIP_LEAK ? UP_FLAG_TRIP_LEAK : s->trip == CTL_TRIP_OVERHEAT ? UP_FLAG_TRIP_OVERHEAT : 0;
}

up_ack ctl_on_setpoint(ctl_state *s, uint32_t now_ms, const up_setpoint *sp)
{
    up_ack ack = {sp->setpoint_id, UP_ACK_UNKNOWN, UP_MISSING_U16};
    int a = sp->machine_idx == UP_IDX_HEATER_OR_CHILLER ? CTL_MAIN : sp->machine_idx == UP_IDX_PUMP ? CTL_PUMP : -1;
    if (a < 0 || sp->var != UP_VAR_DUTY || sp->value == UP_MISSING_U16) return ack; /* status 3, timer untouched */
    if (s->mode == UP_MODE_SAFE) { /* latched: refused, timer untouched, only ctl_reset() leaves it */
        ack.status = UP_ACK_INTERLOCK;
        ack.applied = up_ratio_raw(0.0);
        return ack;
    }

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
