/*
 * window.c - see window.h.
 */
#include "window.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* ---------------------------------------------------------------- accumulate */
static void add_mean_i16(win_mean *m, int16_t raw, double scale)
{
    double v;
    m->seen = true;
    if (up_raw_i16(raw, scale, &v)) {
        m->sum += v;
        m->n_valid++;
    }
}

static void add_mean_u16(win_mean *m, uint16_t raw, double scale)
{
    double v;
    m->seen = true;
    if (up_raw_u16(raw, scale, &v)) {
        m->sum += v;
        m->n_valid++;
    }
}

static void add_last(win_last *l, uint16_t raw)
{
    double v;
    l->seen = true;
    if (up_raw_u16(raw, UP_SCALE_RATIO, &v)) {
        l->last = v;
        l->valid = true;
    }
}

void win_node1_reset(win_node1 *w) { memset(w, 0, sizeof *w); }
void win_node2_reset(win_node2 *w) { memset(w, 0, sizeof *w); }

void win_node1_add(win_node1 *w, const up_tlm_node1 *t)
{
    w->frames++;
    w->mode = t->mode;
    w->cutoff_any |= (t->flags & UP_FLAG_CUTOFF_TRIPPED) != 0;
    if (t->present & UP_PRESENT_LEAK) {
        w->leak_seen = true;
        w->leak_any |= (t->flags & UP_FLAG_LEAK) != 0;
    }
    w->trip_flags = (uint8_t)(t->flags & (UP_FLAG_TRIP_LEAK | UP_FLAG_TRIP_OVERHEAT));
    add_mean_u16(&w->p_heater, t->p_heater, UP_SCALE_W);
    add_last(&w->heater_duty, t->heater_duty);
    add_mean_i16(&w->t_top, t->t_top, UP_SCALE_DEGC);
    add_mean_i16(&w->t_upper, t->t_upper, UP_SCALE_DEGC);
    add_mean_i16(&w->t_lower, t->t_lower, UP_SCALE_DEGC);
    add_mean_i16(&w->t_bot, t->t_bot, UP_SCALE_DEGC);
    add_last(&w->pump_duty, t->pump_duty);
    if (t->present & UP_PRESENT_VIB_RMS) add_mean_u16(&w->vib_rms, t->vib_rms, UP_SCALE_MS2);
    add_mean_u16(&w->flow, t->flow, UP_SCALE_LPM);
    add_mean_i16(&w->t_supply, t->t_supply, UP_SCALE_DEGC);
    add_mean_i16(&w->t_return, t->t_return, UP_SCALE_DEGC);
    add_mean_i16(&w->t_amb, t->t_amb, UP_SCALE_DEGC);
    if (t->present & UP_PRESENT_V_TEG) add_mean_i16(&w->v_teg, t->v_teg, UP_SCALE_V);
}

void win_node2_add(win_node2 *w, const up_tlm_node2 *t)
{
    w->frames++;
    w->mode = t->mode;
    add_mean_u16(&w->p_peltier, t->p_peltier, UP_SCALE_W);
    add_last(&w->chiller_duty, t->chiller_duty);
    add_mean_i16(&w->t_cold, t->t_cold, UP_SCALE_DEGC);
    add_last(&w->pump_duty, t->pump_duty);
    add_mean_u16(&w->flow, t->flow, UP_SCALE_LPM);
    add_mean_i16(&w->t_supply, t->t_supply, UP_SCALE_DEGC);
    add_mean_i16(&w->t_return, t->t_return, UP_SCALE_DEGC);
    add_mean_i16(&w->t_amb, t->t_amb, UP_SCALE_DEGC);
}

/* ---------------------------------------------------------------- JSON */
typedef struct {
    char *buf;
    size_t cap, n;
    int vars;
    bool overflow;
} jw;

static void jw_raw(jw *j, const char *s)
{
    size_t k = strlen(s);
    if (j->n + k + 1 > j->cap) { j->overflow = true; return; }
    memcpy(j->buf + j->n, s, k + 1);
    j->n += k;
}

static void jw_key(jw *j, const char *name)
{
    char k[48];
    snprintf(k, sizeof k, "%s\"%s\":", j->vars++ ? "," : "", name);
    jw_raw(j, k);
}

static void jw_num(jw *j, const char *name, const char *fmt, double v)
{
    char s[32];
    if (v == 0.0) v = 0.0; /* no "-0.00" */
    snprintf(s, sizeof s, fmt, v);
    if (strncmp(s, "-0.", 3) == 0 && strtod(s, NULL) == 0.0) memmove(s, s + 1, strlen(s)); /* -0.0001 -> 0.0000 */
    jw_key(j, name);
    jw_raw(j, s);
}

static void jw_null(jw *j, const char *name)
{
    jw_key(j, name);
    jw_raw(j, "null");
}

/* a mean variable: absent if never seen, null if no valid sample */
static void put_mean(jw *j, const char *name, const win_mean *m, const char *fmt)
{
    if (!m->seen) return;
    if (!m->n_valid) jw_null(j, name);
    else jw_num(j, name, fmt, m->sum / m->n_valid);
}

static void put_last(jw *j, const char *name, const win_last *l)
{
    if (!l->seen) return;
    if (!l->valid) jw_null(j, name);
    else jw_num(j, name, "%.4f", l->last);
}

static jw jw_begin(win_machine *m, const char *machine)
{
    m->machine = machine;
    jw j = {m->json, sizeof m->json, 0, 0, false};
    jw_raw(&j, "{");
    return j;
}

/* close the object; keep the machine only if it has at least one variable and fits */
static size_t jw_end(jw *j, size_t *dropped)
{
    jw_raw(j, "}");
    if (j->overflow && dropped) (*dropped)++;
    return (j->vars > 0 && !j->overflow) ? 1 : 0;
}

/* the value as signed (re-read from its formatted text), NAN if absent / null */
static double signed_value(const win_mean *m, const char *fmt)
{
    if (!m->seen || !m->n_valid) return NAN;
    char s[32];
    snprintf(s, sizeof s, fmt, m->sum / m->n_valid);
    return strtod(s, NULL);
}

size_t win_node1_render(const win_node1 *w, win_machine out[WIN_MAX_MACHINES], size_t *dropped)
{
    if (dropped) *dropped = 0;
    if (!w->frames) return 0;
    size_t k = 0;
    jw j;

    j = jw_begin(&out[k], "heater_1");
    put_mean(&j, "P_heater", &w->p_heater, "%.1f");
    put_last(&j, "duty", &w->heater_duty);
    jw_key(&j, "cutoff_tripped");
    jw_raw(&j, w->cutoff_any ? "true" : "false");
    k += jw_end(&j, dropped);

    j = jw_begin(&out[k], "tank_hot_1");
    put_mean(&j, "T_top", &w->t_top, "%.2f");
    put_mean(&j, "T_upper", &w->t_upper, "%.2f");
    put_mean(&j, "T_lower", &w->t_lower, "%.2f");
    put_mean(&j, "T_bot", &w->t_bot, "%.2f");
    if (w->leak_seen) { /* optional: only when the drip-tray sensor is fitted; agg any */
        jw_key(&j, "leak");
        jw_raw(&j, w->leak_any ? "true" : "false");
    }
    k += jw_end(&j, dropped);

    j = jw_begin(&out[k], "pump_1"); /* flow_rate: shared (meter_out_1.flow); P_pump: no field in v4 */
    put_last(&j, "duty", &w->pump_duty);
    put_mean(&j, "vib_rms", &w->vib_rms, "%.3f");
    k += jw_end(&j, dropped);

    j = jw_begin(&out[k], "meter_out_1");
    put_mean(&j, "flow", &w->flow, "%.3f");
    put_mean(&j, "T_supply", &w->t_supply, "%.2f");
    put_mean(&j, "T_return", &w->t_return, "%.2f");
    k += jw_end(&j, dropped);

    j = jw_begin(&out[k], "ambient_1");
    put_mean(&j, "T_amb", &w->t_amb, "%.2f");
    k += jw_end(&j, dropped);

    j = jw_begin(&out[k], "teg_1"); /* optional: only when the TEG is fitted */
    put_mean(&j, "V_teg", &w->v_teg, "%.3f");
    k += jw_end(&j, dropped);
    return k;
}

size_t win_node2_render(const win_node2 *w, const win_chiller_params *p, win_machine out[WIN_MAX_MACHINES],
                        size_t *dropped)
{
    if (dropped) *dropped = 0;
    if (!w->frames) return 0;
    size_t k = 0;
    jw j;

    /* Q_drive = flow/60 * rho * c_p * (T_supply - T_return) from meter_in_2 as signed below;
     * Q_cold = COP_used * Q_drive as signed (docs/uart.md section 4.3) */
    double flow = signed_value(&w->flow, "%.3f");
    double ts = signed_value(&w->t_supply, "%.2f");
    double tr = signed_value(&w->t_return, "%.2f");
    double q_drive = NAN, q_cold = NAN;
    if (isfinite(flow) && isfinite(ts) && isfinite(tr)) {
        char s[32];
        snprintf(s, sizeof s, "%.1f", flow / 60.0 * p->rho * p->c_p * (ts - tr));
        q_drive = strtod(s, NULL);
        q_cold = p->cop_nominal * q_drive;
    }

    j = jw_begin(&out[k], "chiller_1"); /* T_drive: shared (meter_in_2.T_supply), not sent here */
    put_mean(&j, "P_peltier", &w->p_peltier, "%.1f");
    put_last(&j, "duty", &w->chiller_duty);
    if (isfinite(q_drive)) jw_num(&j, "Q_drive", "%.1f", q_drive);
    else jw_null(&j, "Q_drive");
    jw_num(&j, "COP_used", "%.3f", p->cop_nominal);
    if (isfinite(q_cold)) jw_num(&j, "Q_cold", "%.1f", q_cold);
    else jw_null(&j, "Q_cold");
    k += jw_end(&j, dropped);

    j = jw_begin(&out[k], "tank_cold_1");
    put_mean(&j, "T_cold", &w->t_cold, "%.2f");
    k += jw_end(&j, dropped);

    j = jw_begin(&out[k], "pump_2"); /* no flowmeter, no ADXL345, no power sensor: duty only */
    put_last(&j, "duty", &w->pump_duty);
    k += jw_end(&j, dropped);

    j = jw_begin(&out[k], "meter_in_2");
    put_mean(&j, "flow", &w->flow, "%.3f");
    put_mean(&j, "T_supply", &w->t_supply, "%.2f");
    put_mean(&j, "T_return", &w->t_return, "%.2f");
    k += jw_end(&j, dropped);

    j = jw_begin(&out[k], "ambient_2");
    put_mean(&j, "T_amb", &w->t_amb, "%.2f");
    k += jw_end(&j, dropped);
    return k;
}

bool win_heartbeat_json(uint16_t frames, uint8_t mode, char *out, size_t cap)
{
    return win_heartbeat_json_trip(frames, mode, NULL, out, cap);
}

bool win_heartbeat_json_trip(uint16_t frames, uint8_t mode, const char *trip, char *out, size_t cap)
{
    const char *name = up_mode_name(mode);
    if (!frames || !name) return false;
    int n = mode == UP_MODE_SAFE && trip ? snprintf(out, cap, "{\"mode\":\"%s\",\"trip\":\"%s\"}", name, trip)
                                         : snprintf(out, cap, "{\"mode\":\"%s\"}", name);
    return n > 0 && (size_t)n < cap;
}
