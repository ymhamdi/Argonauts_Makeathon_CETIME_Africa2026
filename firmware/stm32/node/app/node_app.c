/*
 * node_app.c - see node_app.h.
 */
#include "node_app.h"

#include <math.h>
#include <string.h>

void node_app_init(node_app *a, const ctl_config *cfg)
{
    memset(a, 0, sizeof *a);
    ctl_init(&a->ctl, cfg);
    up_decoder_init(&a->rx);
    a->pump_test = NAN;
}

void node_app_fill_node1(const ctl_state *s, uint32_t t_ms, const node1_meas *m, up_tlm_node1 *t)
{
    memset(t, 0, sizeof *t);
    t->t_ms = t_ms;
    t->flags = m->cutoff_tripped ? UP_FLAG_CUTOFF_TRIPPED : 0;
    t->mode = s->mode;
    t->present = (uint8_t)((m->vib_fitted ? UP_PRESENT_VIB_RMS : 0) | (m->teg_fitted ? UP_PRESENT_V_TEG : 0));
    t->p_heater = up_w_raw(m->p_heater);
    t->heater_duty = up_ratio_raw(s->applied[CTL_MAIN]); /* applied, never the setpoint */
    t->t_top = up_degc_raw(m->t_top);
    t->t_upper = up_degc_raw(m->t_upper);
    t->t_lower = up_degc_raw(m->t_lower);
    t->t_bot = up_degc_raw(m->t_bot);
    t->pump_duty = up_ratio_raw(s->applied[CTL_PUMP]);
    t->vib_rms = m->vib_fitted ? up_ms2_raw(m->vib_rms) : UP_MISSING_U16; /* not fitted: field ignored */
    t->flow = up_lpm_raw(m->flow);
    t->t_supply = up_degc_raw(m->t_supply);
    t->t_return = up_degc_raw(m->t_return);
    t->t_amb = up_degc_raw(m->t_amb);
    t->v_teg = m->teg_fitted ? up_v_raw(m->v_teg) : UP_MISSING_I16;
}

void node_app_fill_node2(const ctl_state *s, uint32_t t_ms, const node2_meas *m, up_tlm_node2 *t)
{
    memset(t, 0, sizeof *t);
    t->t_ms = t_ms;
    t->flags = 0;
    t->mode = s->mode;
    t->p_peltier = up_w_raw(ctl_p_peltier_estimate(s)); /* estimated P_nominal x applied duty (v4 default) */
    t->chiller_duty = up_ratio_raw(s->applied[CTL_MAIN]);
    t->t_cold = up_degc_raw(m->t_cold);
    t->pump_duty = up_ratio_raw(s->applied[CTL_PUMP]);
    t->flow = up_lpm_raw(m->flow);
    t->t_supply = up_degc_raw(m->t_supply);
    t->t_return = up_degc_raw(m->t_return);
    t->t_amb = up_degc_raw(m->t_amb);
}

size_t node_app_tick_node1(node_app *a, uint32_t now_ms, const node1_meas *m, uint8_t *out, size_t cap)
{
    ctl_inputs in = {m->cutoff_tripped, m->t_top, NAN, NAN};
    ctl_step(&a->ctl, now_ms, &in);
    up_tlm_node1 t;
    uint8_t payload[UP_LEN_TLM_NODE1];
    node_app_fill_node1(&a->ctl, now_ms, m, &t);
    if (!isnan(a->pump_test)) t.pump_duty = up_ratio_raw(a->pump_test); /* what the pump really gets */
    if (a->force_off) t.heater_duty = t.pump_duty = up_ratio_raw(0.0); /* SAFE: what the outputs really do */
    if (a->pump_held) t.pump_duty = up_ratio_raw(0.0);
    size_t n = up_frame_build(UP_TYPE_TLM_NODE1, a->tx_seq, payload, (uint8_t)up_pack_node1(&t, payload), out, cap);
    if (n) a->tx_seq++;
    return n;
}

size_t node_app_tick_node2(node_app *a, uint32_t now_ms, const node2_meas *m, uint8_t *out, size_t cap)
{
    ctl_inputs in = {false, NAN, m->t_supply, m->t_cold}; /* T_drive = the pipe inlet probe */
    ctl_step(&a->ctl, now_ms, &in);
    up_tlm_node2 t;
    uint8_t payload[UP_LEN_TLM_NODE2];
    node_app_fill_node2(&a->ctl, now_ms, m, &t);
    if (!isnan(a->pump_test)) t.pump_duty = up_ratio_raw(a->pump_test);
    if (a->force_off) { /* SAFE: what the outputs really do */
        t.chiller_duty = t.pump_duty = up_ratio_raw(0.0);
        t.p_peltier = up_w_raw(0.0);
    }
    if (a->pump_held) t.pump_duty = up_ratio_raw(0.0);
    size_t n = up_frame_build(UP_TYPE_TLM_NODE2, a->tx_seq, payload, (uint8_t)up_pack_node2(&t, payload), out, cap);
    if (n) a->tx_seq++;
    return n;
}

size_t node_app_rx(node_app *a, uint32_t now_ms, const uint8_t *bytes, size_t n, uint8_t *out, size_t cap)
{
    size_t written = 0;
    up_frame f;
    for (size_t i = 0; i < n; i++) {
        up_decoder_push(&a->rx, bytes[i]);
        while (up_decoder_pop(&a->rx, &f)) {
            up_setpoint sp;
            if (f.type != UP_TYPE_SETPOINT || !up_unpack_setpoint(f.payload, f.len, &sp)) continue;
            up_ack ack = ctl_on_setpoint(&a->ctl, now_ms, &sp);
            uint8_t payload[UP_LEN_ACK];
            size_t k = up_frame_build(UP_TYPE_ACK, a->tx_seq, payload, (uint8_t)up_pack_ack(&ack, payload),
                                      out + written, cap - written);
            if (k) {
                written += k;
                a->tx_seq++;
            } else {
                a->acks_dropped++;
            }
        }
    }
    return written;
}
