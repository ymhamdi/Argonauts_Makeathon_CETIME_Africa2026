/* Host tests of firmware/stm32/node/app/control.c (docs/uart.md section 5, contract v4),
 * with a fake clock: boot_safe -> remote -> 60 s -> local_fallback -> remote, cutoff forces
 * the heater to 0 in every mode, clipping and ack statuses, the heater clamp 59/57 degC, the
 * Peltier gates 45/46 and 5/6 degC, missing interlock sensors; mode safe (leak, T_top above
 * T_safe_trip) latched until ctl_reset; node 2 as built: Peltier relay and drive-flow gate. */
#include <math.h>
#include <string.h>

#include "control.h"
#include "test_util.h"

#define NEAR(a, b) (fabs((a) - (b)) < 1e-9)

static up_setpoint sp(uint16_t id, uint8_t idx, double duty)
{
    up_setpoint s = {id, idx, UP_VAR_DUTY, (uint16_t)lround(duty * 10000.0), 60};
    return s;
}

static ctl_inputs hot(double t_top, bool cutoff)
{
    ctl_inputs in = {cutoff, t_top, NAN, NAN, false, NAN};
    return in;
}

static ctl_inputs cold(double t_drive, double t_cold)
{
    ctl_inputs in = {false, NAN, t_drive, t_cold, false, 1.2}; /* drive flow 1.2 L/min */
    return in;
}

static ctl_inputs cold_flow(double t_drive, double t_cold, double flow)
{
    ctl_inputs in = {false, NAN, t_drive, t_cold, false, flow};
    return in;
}

static void test_node1_modes(void)
{
    ctl_config c;
    ctl_state s;
    ctl_config_node1(&c);
    ctl_init(&s, &c);
    ctl_inputs ok = hot(50.0, false);

    ctl_step(&s, 0, &ok); /* boot_safe: duty_boot_safe */
    CHECK_EQ_INT(s.mode, UP_MODE_BOOT_SAFE);
    CHECK(NEAR(ctl_applied(&s, CTL_MAIN), 0.0) && NEAR(ctl_applied(&s, CTL_PUMP), 0.3));

    up_ack a = ctl_on_setpoint(&s, 1000, &(up_setpoint){7, UP_IDX_HEATER_OR_CHILLER, UP_VAR_DUTY, 7200, 60});
    CHECK_EQ_INT(a.setpoint_id, 7);
    CHECK_EQ_INT(a.status, UP_ACK_APPLIED);
    CHECK_EQ_INT(a.applied, 7200);
    CHECK_EQ_INT(s.mode, UP_MODE_REMOTE);
    CHECK(NEAR(ctl_applied(&s, CTL_PUMP), 0.3)); /* no pump setpoint yet: keeps boot-safe */

    ctl_step(&s, 1000 + 59999, &ok);
    CHECK_EQ_INT(s.mode, UP_MODE_REMOTE);
    CHECK(NEAR(ctl_applied(&s, CTL_MAIN), 0.72));
    ctl_step(&s, 1000 + 60000, &ok); /* 60 s without a valid setpoint */
    CHECK_EQ_INT(s.mode, UP_MODE_LOCAL_FALLBACK);
    CHECK(NEAR(ctl_applied(&s, CTL_MAIN), 0.6) && NEAR(ctl_applied(&s, CTL_PUMP), 0.6));

    /* an unknown machine / var does not count as a valid setpoint */
    a = ctl_on_setpoint(&s, 70000, &(up_setpoint){8, UP_IDX_TANK, UP_VAR_DUTY, 5000, 60});
    CHECK_EQ_INT(a.status, UP_ACK_UNKNOWN);
    a = ctl_on_setpoint(&s, 70000, &(up_setpoint){9, UP_IDX_PUMP, 0x02, 5000, 60});
    CHECK_EQ_INT(a.status, UP_ACK_UNKNOWN);
    CHECK_EQ_INT(s.mode, UP_MODE_LOCAL_FALLBACK);

    /* the next valid setpoint: back to remote (never back to boot_safe without a reset) */
    a = ctl_on_setpoint(&s, 71000, &(up_setpoint){10, UP_IDX_PUMP, UP_VAR_DUTY, 7500, 60});
    CHECK_EQ_INT(a.status, UP_ACK_APPLIED);
    CHECK_EQ_INT(s.mode, UP_MODE_REMOTE);
    ctl_step(&s, 72000, &ok);
    CHECK(NEAR(ctl_applied(&s, CTL_PUMP), 0.75) && NEAR(ctl_applied(&s, CTL_MAIN), 0.72));

    /* clipping: 1.2 requested -> 1.0 applied, status 1 */
    a = ctl_on_setpoint(&s, 73000, &(up_setpoint){11, UP_IDX_PUMP, UP_VAR_DUTY, 12000, 60});
    CHECK_EQ_INT(a.status, UP_ACK_CLIPPED);
    CHECK_EQ_INT(a.applied, 10000);

    /* ttl_s of the frame is the timeout */
    a = ctl_on_setpoint(&s, 100000, &(up_setpoint){12, UP_IDX_PUMP, UP_VAR_DUTY, 6000, 30});
    ctl_step(&s, 129999, &ok);
    CHECK_EQ_INT(s.mode, UP_MODE_REMOTE);
    ctl_step(&s, 130000, &ok);
    CHECK_EQ_INT(s.mode, UP_MODE_LOCAL_FALLBACK);

    /* a frame cannot lengthen the timeout: ttl_s 3600 still falls back 60 s after it */
    a = ctl_on_setpoint(&s, 200000, &(up_setpoint){14, UP_IDX_PUMP, UP_VAR_DUTY, 6000, 3600});
    ctl_step(&s, 259999, &ok);
    CHECK_EQ_INT(s.mode, UP_MODE_REMOTE);
    ctl_step(&s, 260000, &ok);
    CHECK_EQ_INT(s.mode, UP_MODE_LOCAL_FALLBACK);

    /* uptime wrap (49.7 days) does not break the timer */
    ctl_on_setpoint(&s, 0xFFFFF000u, &(up_setpoint){13, UP_IDX_PUMP, UP_VAR_DUTY, 6000, 60});
    ctl_step(&s, 0x00001000u, &ok); /* 8.2 s later, across the wrap */
    CHECK_EQ_INT(s.mode, UP_MODE_REMOTE);
}

static void test_node1_cutoff_every_mode(void)
{
    ctl_config c;
    ctl_state s;
    ctl_config_node1(&c);
    ctl_init(&s, &c);
    ctl_inputs trip = hot(50.0, true), ok = hot(50.0, false);

    ctl_step(&s, 0, &trip); /* boot_safe */
    CHECK(NEAR(ctl_applied(&s, CTL_MAIN), 0.0));
    up_ack a = ctl_on_setpoint(&s, 1000, &(up_setpoint){1, UP_IDX_HEATER_OR_CHILLER, UP_VAR_DUTY, 9000, 60});
    CHECK_EQ_INT(a.status, UP_ACK_INTERLOCK); /* heater while cutoff_tripped: refused */
    CHECK_EQ_INT(a.applied, 0);
    ctl_step(&s, 2000, &trip); /* remote */
    CHECK(NEAR(ctl_applied(&s, CTL_MAIN), 0.0));
    ctl_step(&s, 70000, &trip); /* local_fallback (schedule 0.6) */
    CHECK_EQ_INT(s.mode, UP_MODE_LOCAL_FALLBACK);
    CHECK(NEAR(ctl_applied(&s, CTL_MAIN), 0.0));
    CHECK(NEAR(ctl_applied(&s, CTL_PUMP), 0.6)); /* the pump keeps running */
    ctl_step(&s, 71000, &ok); /* contact closed again: the schedule resumes */
    CHECK(NEAR(ctl_applied(&s, CTL_MAIN), 0.6));
    /* a heater setpoint of 0 while tripped is simply applied */
    ctl_step(&s, 72000, &trip);
    a = ctl_on_setpoint(&s, 72000, &(up_setpoint){2, UP_IDX_HEATER_OR_CHILLER, UP_VAR_DUTY, 0, 60});
    CHECK_EQ_INT(a.status, UP_ACK_APPLIED);
}

static void test_node1_clamp(void)
{
    ctl_config c;
    ctl_state s;
    ctl_config_node1(&c);
    c.t_safe_trip = 0.0; /* the clamp on its own (with the trip, the node is in safe from 55 degC) */
    ctl_init(&s, &c);
    ctl_on_setpoint(&s, 0, &(up_setpoint){1, UP_IDX_HEATER_OR_CHILLER, UP_VAR_DUTY, 8000, 60});
    const struct { double t_top; double heater; } seq[] = {
        {55.0, 0.8}, {58.99, 0.8}, {59.0, 0.0}, {58.0, 0.0}, {57.01, 0.0}, {57.0, 0.8}, {58.5, 0.8},
        {NAN, 0.0} /* T_top missing: heater 0 */, {58.0, 0.0} /* back, but above the release */, {56.9, 0.8}};
    for (size_t i = 0; i < sizeof seq / sizeof seq[0]; i++) {
        ctl_inputs in = hot(seq[i].t_top, false);
        ctl_step(&s, 1000 + (uint32_t)i * 1000, &in);
        if (!NEAR(ctl_applied(&s, CTL_MAIN), seq[i].heater))
            printf("  clamp step %zu: T_top %.2f -> heater %.2f (expected %.2f)\n", i, seq[i].t_top,
                   ctl_applied(&s, CTL_MAIN), seq[i].heater);
        CHECK(NEAR(ctl_applied(&s, CTL_MAIN), seq[i].heater));
    }
}

static void test_node2_gates(void)
{
    ctl_config c;
    ctl_state s;
    ctl_config_node2(&c);
    c.relay_on = 0.0;          /* the temperature gates on a PWM Peltier (design rig, 60 W) */
    c.flow_min = 0.0;
    c.p_nominal_main = 60.0;
    ctl_init(&s, &c);
    ctl_inputs in = cold(44.9, 11.0);
    ctl_step(&s, 0, &in);
    CHECK(NEAR(ctl_applied(&s, CTL_MAIN), 0.0) && NEAR(ctl_applied(&s, CTL_PUMP), 0.3)); /* boot_safe */

    up_setpoint req = sp(5, UP_IDX_HEATER_OR_CHILLER, 0.25);
    up_ack a = ctl_on_setpoint(&s, 1000, &req);
    CHECK_EQ_INT(a.status, UP_ACK_INTERLOCK); /* T_drive 44.9 < 45 */
    CHECK_EQ_INT(a.applied, 0);
    const struct { double t_drive, t_cold, peltier; } seq[] = {
        {45.5, 11.0, 0.0},   /* above the cut but below the release (46) */
        {46.0, 11.0, 0.25},  /* released */
        {45.2, 11.0, 0.25},  /* hysteresis: keeps running down to 45 */
        {44.99, 11.0, 0.0},  /* cut */
        {46.5, 5.0, 0.0},    /* cold tank at T_min */
        {46.5, 5.9, 0.0},    /* not yet released (6) */
        {46.5, 6.0, 0.25},   /* released */
        {NAN, 8.0, 0.0},     /* inlet probe missing */
        {47.0, NAN, 0.0},    /* cold probe missing */
        {47.0, 8.0, 0.25}};
    for (size_t i = 0; i < sizeof seq / sizeof seq[0]; i++) {
        ctl_inputs x = cold(seq[i].t_drive, seq[i].t_cold);
        ctl_step(&s, 2000 + (uint32_t)i * 1000, &x);
        if (!NEAR(ctl_applied(&s, CTL_MAIN), seq[i].peltier))
            printf("  gate step %zu: T_drive %.2f T_cold %.2f -> %.2f (expected %.2f)\n", i, seq[i].t_drive,
                   seq[i].t_cold, ctl_applied(&s, CTL_MAIN), seq[i].peltier);
        CHECK(NEAR(ctl_applied(&s, CTL_MAIN), seq[i].peltier));
    }
    CHECK(NEAR(ctl_p_peltier_estimate(&s), 15.0)); /* 60 W x 0.25 */

    /* local_fallback runs the Peltier at 0.25, gates still apply */
    ctl_inputs ok = cold(47.0, 8.0), low = cold(44.0, 8.0);
    ctl_step(&s, 1000 + 60000, &ok);
    CHECK_EQ_INT(s.mode, UP_MODE_LOCAL_FALLBACK);
    CHECK(NEAR(ctl_applied(&s, CTL_MAIN), 0.25) && NEAR(ctl_applied(&s, CTL_PUMP), 0.6));
    ctl_step(&s, 62000, &low);
    CHECK(NEAR(ctl_applied(&s, CTL_MAIN), 0.0));
}

static void test_node1_safe_leak(void)
{
    ctl_config c;
    ctl_state s;
    ctl_config_node1(&c);
    ctl_init(&s, &c);
    CHECK(NEAR(c.t_safe_trip, 55.0)); /* control.T_safe_trip */
    ctl_inputs ok = hot(50.0, false), wet = hot(50.0, false);
    wet.leak = true;
    ctl_step(&s, 0, &ok);
    ctl_on_setpoint(&s, 1000, &(up_setpoint){1, UP_IDX_HEATER_OR_CHILLER, UP_VAR_DUTY, 7200, 30});
    ctl_on_setpoint(&s, 1000, &(up_setpoint){2, UP_IDX_PUMP, UP_VAR_DUTY, 6000, 30});
    ctl_step(&s, 2000, &ok);
    CHECK_EQ_INT(s.mode, UP_MODE_REMOTE);
    CHECK(NEAR(ctl_applied(&s, CTL_MAIN), 0.72) && NEAR(ctl_applied(&s, CTL_PUMP), 0.6));
    CHECK_EQ_INT(ctl_trip_flags(&s), 0);

    ctl_step(&s, 3000, &wet); /* leak: latched safe, every actuator 0 */
    CHECK_EQ_INT(s.mode, UP_MODE_SAFE);
    CHECK_EQ_INT(s.trip, CTL_TRIP_LEAK);
    CHECK_EQ_INT(ctl_trip_flags(&s), UP_FLAG_TRIP_LEAK);
    CHECK(NEAR(ctl_applied(&s, CTL_MAIN), 0.0) && NEAR(ctl_applied(&s, CTL_PUMP), 0.0));
    CHECK(strcmp(up_mode_name(s.mode), "safe") == 0 && strcmp(up_trip_name(ctl_trip_flags(&s)), "leak") == 0);

    /* setpoints refused (status 2, applied 0), the mode stays safe, no fallback after the ttl */
    up_ack a = ctl_on_setpoint(&s, 4000, &(up_setpoint){3, UP_IDX_PUMP, UP_VAR_DUTY, 6000, 30});
    CHECK_EQ_INT(a.status, UP_ACK_INTERLOCK);
    CHECK_EQ_INT(a.applied, 0);
    CHECK_EQ_INT(s.mode, UP_MODE_SAFE);
    ctl_step(&s, 120000, &ok); /* dry again, 2 min later: still latched */
    CHECK_EQ_INT(s.mode, UP_MODE_SAFE);
    CHECK(NEAR(ctl_applied(&s, CTL_PUMP), 0.0));

    ctl_reset(&s); /* the explicit reset: boot_safe, then remote at the next setpoint */
    CHECK_EQ_INT(s.mode, UP_MODE_BOOT_SAFE);
    CHECK_EQ_INT(s.trip, CTL_TRIP_NONE);
    CHECK_EQ_INT(ctl_trip_flags(&s), 0);
    ctl_step(&s, 121000, &ok);
    CHECK(NEAR(ctl_applied(&s, CTL_PUMP), 0.3));
    a = ctl_on_setpoint(&s, 122000, &(up_setpoint){4, UP_IDX_PUMP, UP_VAR_DUTY, 6000, 30});
    CHECK_EQ_INT(a.status, UP_ACK_APPLIED);
    CHECK_EQ_INT(s.mode, UP_MODE_REMOTE);

    /* safe wins over local_fallback too */
    ctl_step(&s, 122000 + 30000, &ok);
    CHECK_EQ_INT(s.mode, UP_MODE_LOCAL_FALLBACK);
    ctl_step(&s, 153000, &wet);
    CHECK_EQ_INT(s.mode, UP_MODE_SAFE);
    CHECK(NEAR(ctl_applied(&s, CTL_MAIN), 0.0) && NEAR(ctl_applied(&s, CTL_PUMP), 0.0));
}

static void test_node1_safe_overheat(void)
{
    ctl_config c;
    ctl_state s;
    ctl_config_node1(&c);
    ctl_init(&s, &c);
    ctl_on_setpoint(&s, 0, &(up_setpoint){1, UP_IDX_PUMP, UP_VAR_DUTY, 6000, 60});
    const double tops[] = {54.0, 55.0, NAN /* a missing probe never trips */, 54.9};
    for (size_t i = 0; i < sizeof tops / sizeof tops[0]; i++) {
        ctl_inputs in = hot(tops[i], false);
        ctl_step(&s, 1000 + (uint32_t)i * 1000, &in);
        CHECK_EQ_INT(s.mode, UP_MODE_REMOTE);
    }
    ctl_inputs hotp = hot(55.01, false), back = hot(50.0, false); /* the probe in the kettle */
    ctl_step(&s, 9000, &hotp);
    CHECK_EQ_INT(s.mode, UP_MODE_SAFE);
    CHECK_EQ_INT(ctl_trip_flags(&s), UP_FLAG_TRIP_OVERHEAT);
    CHECK(strcmp(up_trip_name(ctl_trip_flags(&s)), "overheat") == 0);
    ctl_step(&s, 10000, &back); /* probe back in the tank: still latched */
    CHECK_EQ_INT(s.mode, UP_MODE_SAFE);
    CHECK(NEAR(ctl_applied(&s, CTL_PUMP), 0.0));
    ctl_reset(&s);
    CHECK_EQ_INT(s.mode, UP_MODE_BOOT_SAFE);

    /* node 2 never trips (no T_safe_trip there) */
    ctl_config_node2(&c);
    ctl_init(&s, &c);
    CHECK(NEAR(c.t_safe_trip, 0.0));
}

static void test_node2_relay_and_flow_gate(void)
{
    ctl_config c;
    ctl_state s;
    ctl_config_node2(&c); /* the rig as built: relay at 0.5, flow gate 1.0 L/min, 17 W */
    ctl_init(&s, &c);
    CHECK(NEAR(c.relay_on, 0.5) && NEAR(c.flow_min, 1.0) && NEAR(c.p_nominal_main, 17.0));
    ctl_inputs ok = cold(52.0, 18.0);
    ctl_step(&s, 0, &ok);
    up_setpoint req = sp(1, UP_IDX_HEATER_OR_CHILLER, 0.25);
    up_ack a = ctl_on_setpoint(&s, 1000, &req);
    CHECK_EQ_INT(a.status, UP_ACK_APPLIED);
    CHECK_EQ_INT(a.applied, 0); /* 0.25 < 0.5: relay open */
    CHECK(NEAR(ctl_applied(&s, CTL_MAIN), 0.0) && NEAR(ctl_p_peltier_estimate(&s), 0.0));
    req = sp(2, UP_IDX_HEATER_OR_CHILLER, 0.5);
    a = ctl_on_setpoint(&s, 2000, &req);
    CHECK_EQ_INT(a.applied, 10000); /* relay closed: full power */
    CHECK(NEAR(ctl_applied(&s, CTL_MAIN), 1.0) && NEAR(ctl_p_peltier_estimate(&s), 17.0));
    const struct { double flow, peltier; } seq[] = {
        {1.2, 1.0}, {0.99, 0.0} /* pump 1 stopped: no drive water */, {0.0, 0.0}, {NAN, 0.0} /* flowmeter missing */,
        {1.0, 1.0} /* back */, {1.25, 1.0}};
    for (size_t i = 0; i < sizeof seq / sizeof seq[0]; i++) {
        ctl_inputs x = cold_flow(52.0, 18.0, seq[i].flow);
        ctl_step(&s, 3000 + (uint32_t)i * 1000, &x);
        if (!NEAR(ctl_applied(&s, CTL_MAIN), seq[i].peltier))
            printf("  flow step %zu: flow %.2f -> %.2f (expected %.2f)\n", i, seq[i].flow, ctl_applied(&s, CTL_MAIN),
                   seq[i].peltier);
        CHECK(NEAR(ctl_applied(&s, CTL_MAIN), seq[i].peltier));
    }
    ctl_inputs low = cold(44.9, 18.0); /* the temperature gate still applies */
    ctl_step(&s, 20000, &low);
    CHECK(NEAR(ctl_applied(&s, CTL_MAIN), 0.0));
    /* local_fallback: schedule 0.25 < 0.5, the relay stays open */
    ctl_step(&s, 2000 + 60000, &ok);
    CHECK_EQ_INT(s.mode, UP_MODE_LOCAL_FALLBACK);
    CHECK(NEAR(ctl_applied(&s, CTL_MAIN), 0.0) && NEAR(ctl_applied(&s, CTL_PUMP), 0.6));
}

int main(void)
{
    test_node1_modes();
    test_node1_cutoff_every_mode();
    test_node1_clamp();
    test_node2_gates();
    test_node1_safe_leak();
    test_node1_safe_overheat();
    test_node2_relay_and_flow_gate();
    return test_summary("test_control");
}
