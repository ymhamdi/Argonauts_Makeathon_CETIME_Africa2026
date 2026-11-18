/* Host tests of firmware/stm32/node/app/control.c (docs/uart.md section 5, contract v4),
 * with a fake clock: boot_safe -> remote -> 60 s -> local_fallback -> remote, cutoff forces
 * the heater to 0 in every mode, clipping and ack statuses, the heater clamp 59/57 degC, the
 * Peltier gates 45/46 and 5/6 degC, missing interlock sensors. */
#include <math.h>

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
    ctl_inputs in = {cutoff, t_top, NAN, NAN};
    return in;
}

static ctl_inputs cold(double t_drive, double t_cold)
{
    ctl_inputs in = {false, NAN, t_drive, t_cold};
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
    CHECK(NEAR(ctl_applied(&s, CTL_MAIN), 1.0) && NEAR(ctl_applied(&s, CTL_PUMP), 0.6)); /* T_top 50: band on */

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
    ctl_step(&s, 70000, &trip); /* local_fallback (band on at 50 degC) */
    CHECK_EQ_INT(s.mode, UP_MODE_LOCAL_FALLBACK);
    CHECK(NEAR(ctl_applied(&s, CTL_MAIN), 0.0));
    CHECK(NEAR(ctl_applied(&s, CTL_PUMP), 0.6)); /* the pump keeps running */
    ctl_step(&s, 71000, &ok); /* contact closed again: the schedule resumes */
    CHECK(NEAR(ctl_applied(&s, CTL_MAIN), 1.0));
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

    /* local_fallback: the Peltier on its band (0.5 from 12 degC), gates still apply */
    ctl_inputs ok = cold(47.0, 12.5), low = cold(44.0, 12.5);
    ctl_step(&s, 1000 + 60000, &ok);
    CHECK_EQ_INT(s.mode, UP_MODE_LOCAL_FALLBACK);
    CHECK(NEAR(ctl_applied(&s, CTL_MAIN), 0.5) && NEAR(ctl_applied(&s, CTL_PUMP), 0.6));
    ctl_step(&s, 62000, &low);
    CHECK(NEAR(ctl_applied(&s, CTL_MAIN), 0.0));
}

/* docs/uart.md 5.2: the local_fallback thermostat bands step by step (hysteresis), never in
 * remote, and a missing sensor still holds the actuator at 0 (the interlock) */
static void test_fallback_bands(void)
{
    ctl_config c;
    ctl_state s;
    ctl_config_node1(&c);
    ctl_init(&s, &c);
    ctl_inputs in = hot(54.0, false);
    ctl_on_setpoint(&s, 0, &(up_setpoint){1, UP_IDX_HEATER_OR_CHILLER, UP_VAR_DUTY, 4000, 60});
    ctl_on_setpoint(&s, 0, &(up_setpoint){2, UP_IDX_PUMP, UP_VAR_DUTY, 7000, 60});
    ctl_step(&s, 1000, &in);
    CHECK(NEAR(ctl_applied(&s, CTL_MAIN), 0.4)); /* remote: the setpoint, whatever the band */
    const struct { double t_top, heater; } h[] = {
        {54.0, 0.0},  /* fallback at 54: band off (>= 53) */
        {52.0, 0.0},  /* inside the band: stays off */
        {50.0, 1.0},  /* on at 50 */
        {52.9, 1.0},  /* inside the band: stays on */
        {53.0, 0.0},  /* off from 53 */
        {NAN, 0.0},   /* T_top missing: the interlock holds 0 */
        {49.0, 1.0}}; /* back: on */
    for (size_t i = 0; i < sizeof h / sizeof h[0]; i++) {
        in = hot(h[i].t_top, false);
        ctl_step(&s, 70000 + (uint32_t)i * 1000, &in);
        CHECK_EQ_INT(s.mode, UP_MODE_LOCAL_FALLBACK);
        CHECK(NEAR(ctl_applied(&s, CTL_MAIN), h[i].heater));
        CHECK(NEAR(ctl_applied(&s, CTL_PUMP), 0.6)); /* the pump's fallback duty, not its old setpoint */
    }

    ctl_config_node2(&c);
    ctl_init(&s, &c);
    ctl_on_setpoint(&s, 0, &(up_setpoint){1, UP_IDX_PUMP, UP_VAR_DUTY, 6000, 60});
    const struct { double t_cold, peltier; } p[] = {
        {12.0, 0.5},  /* on from 12 */
        {10.5, 0.5},  /* inside the band: stays on */
        {10.0, 0.0},  /* off at 10 */
        {11.9, 0.0},  /* inside the band: stays off */
        {12.0, 0.5}}; /* on again */
    for (size_t i = 0; i < sizeof p / sizeof p[0]; i++) {
        ctl_inputs x = cold(47.0, p[i].t_cold);
        ctl_step(&s, 70000 + (uint32_t)i * 1000, &x);
        CHECK_EQ_INT(s.mode, UP_MODE_LOCAL_FALLBACK);
        CHECK(NEAR(ctl_applied(&s, CTL_MAIN), p[i].peltier));
        CHECK(NEAR(ctl_applied(&s, CTL_PUMP), 0.6));
    }
}

int main(void)
{
    test_node1_modes();
    test_node1_cutoff_every_mode();
    test_node1_clamp();
    test_node2_gates();
    test_fallback_bands();
    return test_summary("test_control");
}
