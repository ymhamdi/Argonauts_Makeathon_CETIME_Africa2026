/* Host tests of the STM32 platform's portable decisions: status_led.c (node 1 LEDs, priority
 * red > yellow > green), relay_window.c (node 2 Peltier relay), and node_app's SAFE force_off
 * (the frames report the duties the outputs really have). */
#include <math.h>
#include <string.h>

#include "control.h"
#include "node_app.h"
#include "relay_window.h"
#include "status_led.h"
#include "test_util.h"

static int lit_count(led_state s) { return (s.red != LED_OFF) + (s.yellow != LED_OFF) + (s.green != LED_OFF); }

static void test_leds(void)
{
    struct { led_inputs in; led_pattern red, yellow, green; } t[] = {
        {{UP_MODE_BOOT_SAFE, false, false, false}, LED_OFF, LED_OFF, LED_BLINK},   /* start-up */
        {{UP_MODE_REMOTE, false, false, false}, LED_OFF, LED_OFF, LED_STEADY},
        {{UP_MODE_LOCAL_FALLBACK, false, false, false}, LED_OFF, LED_STEADY, LED_OFF},
        {{UP_MODE_REMOTE, false, false, true}, LED_OFF, LED_BLINK, LED_OFF},       /* vibration */
        {{UP_MODE_LOCAL_FALLBACK, false, false, true}, LED_OFF, LED_BLINK, LED_OFF},
        {{UP_MODE_REMOTE, false, true, true}, LED_BLINK, LED_OFF, LED_OFF},        /* probe missing wins */
        {{UP_MODE_REMOTE, true, true, true}, LED_STEADY, LED_OFF, LED_OFF},        /* SAFE wins all */
        {{UP_MODE_BOOT_SAFE, true, false, false}, LED_STEADY, LED_OFF, LED_OFF},
    };
    for (size_t i = 0; i < sizeof t / sizeof t[0]; i++) {
        led_state s = status_led(&t[i].in);
        CHECK(s.red == t[i].red && s.yellow == t[i].yellow && s.green == t[i].green);
        CHECK_EQ_INT(lit_count(s), 1); /* exactly one LED at a time */
    }
    CHECK(led_lit(LED_STEADY, 123) && !led_lit(LED_OFF, 123));
    CHECK(led_lit(LED_BLINK, 1000) && led_lit(LED_BLINK, 1499) && !led_lit(LED_BLINK, 1500) && !led_lit(LED_BLINK, 1999));
    CHECK(led_lit(LED_SLOW, 2000) && led_lit(LED_SLOW, 2999) && !led_lit(LED_SLOW, 3000) && !led_lit(LED_SLOW, 3999));
    CHECK(led_lit(LED_FLICKER, 0) && led_lit(LED_FLICKER, 99) && !led_lit(LED_FLICKER, 100) && led_lit(LED_FLICKER, 200));
    /* the single green LED of node 1 as built: one pattern per state, same priority as the three */
    struct { led_inputs in; led_pattern p; } one[] = {
        {{UP_MODE_BOOT_SAFE, false, false, false}, LED_BLINK},
        {{UP_MODE_REMOTE, false, false, false}, LED_STEADY},
        {{UP_MODE_LOCAL_FALLBACK, false, false, false}, LED_SLOW},
        {{UP_MODE_REMOTE, false, false, true}, LED_STEADY},          /* vibration: no pattern of its own */
        {{UP_MODE_REMOTE, false, true, false}, LED_BLINK},           /* probe missing */
        {{UP_MODE_REMOTE, true, true, true}, LED_FLICKER},           /* SAFE wins */
        {{UP_MODE_LOCAL_FALLBACK, true, false, false}, LED_FLICKER},
    };
    for (size_t i = 0; i < sizeof one / sizeof one[0]; i++) CHECK(status_led_single(&one[i].in) == one[i].p);
}

static uint32_t on_ms_in_window(relay_window *w, double duty, uint32_t from)
{
    uint32_t on = 0;
    for (uint32_t t = from; t < from + w->period_ms; t += 10)
        if (relay_window_update(w, duty, t)) on += 10;
    return on;
}

static void test_relay_window(void)
{
    relay_window w;
    relay_window_init(&w, 10000, 1000);
    CHECK_EQ_INT(on_ms_in_window(&w, 0.25, 0), 2500);   /* 25 % of 10 s */
    CHECK_EQ_INT(on_ms_in_window(&w, 0.5, 10000), 5000);
    CHECK_EQ_INT(on_ms_in_window(&w, 0.05, 20000), 0);  /* 0.5 s: shorter than 1 s, not done */
    CHECK_EQ_INT(on_ms_in_window(&w, 0.95, 30000), 10000); /* a 0.5 s gap: on all the window */
    CHECK_EQ_INT(on_ms_in_window(&w, 1.0, 40000), 10000);
    /* duty 0 (interlock / SAFE) turns it off at once, mid-window */
    relay_window_init(&w, 10000, 1000);
    CHECK(relay_window_update(&w, 0.8, 0));
    CHECK(relay_window_update(&w, 0.8, 3000));
    CHECK(!relay_window_update(&w, 0.0, 3010));
    CHECK(!relay_window_update(&w, NAN, 3020));
    /* a lower duty ends the on time early, a higher one waits for the next window */
    relay_window_init(&w, 10000, 1000);
    CHECK(relay_window_update(&w, 0.6, 0));
    CHECK(!relay_window_update(&w, 0.2, 2500));          /* 2 s on now: already past -> off */
    CHECK(!relay_window_update(&w, 0.9, 5000));          /* higher: not before the next window */
    CHECK(relay_window_update(&w, 0.9, 10000));          /* next window: 9 s on */
    CHECK(relay_window_update(&w, 0.9, 18900) && !relay_window_update(&w, 0.9, 19000));
    /* uptime wrap */
    relay_window_init(&w, 10000, 1000);
    CHECK(relay_window_update(&w, 0.5, 0xFFFFF000u));
    CHECK(relay_window_update(&w, 0.5, 0x00000300u));    /* 4.86 s after the start, across the wrap: on */
    CHECK(!relay_window_update(&w, 0.5, 0x00000500u));   /* 5.38 s: past the 5 s on time */
    CHECK(relay_window_update(&w, 0.5, 0xFFFFF000u + 4999u) && !relay_window_update(&w, 0.5, 0xFFFFF000u + 5000u));
}

static void test_safe_force_off(void)
{
    ctl_config c;
    node_app a;
    ctl_config_node1(&c);
    node_app_init(&a, &c);
    CHECK(!a.force_off);
    uint8_t f[UP_MAX_FRAME];
    node1_meas m = {150.0, false, 50.0, 49.0, 48.0, 47.0, 1.2, 50.0, 48.0, 24.0, false, NAN, false, NAN};
    size_t n = node_app_tick_node1(&a, 0, &m, f, sizeof f);
    up_tlm_node1 t;
    CHECK(n && up_unpack_node1(f + UP_HEADER_LEN, f[5], &t));
    CHECK_EQ_INT(t.pump_duty, 3000);                     /* boot_safe pump 0.3 */
    a.force_off = true;                                  /* SAFE (leak) */
    n = node_app_tick_node1(&a, 1000, &m, f, sizeof f);
    CHECK(n && up_unpack_node1(f + UP_HEADER_LEN, f[5], &t));
    CHECK_EQ_INT(t.pump_duty, 0);
    CHECK_EQ_INT(t.heater_duty, 0);
    CHECK(fabs(ctl_applied(&a.ctl, CTL_PUMP) - 0.3) < 1e-9); /* the controller itself is unchanged */

    ctl_config_node2(&c);
    node_app_init(&a, &c);
    node2_meas m2 = {11.0, 1.2, 50.0, 46.0, 23.0};
    up_setpoint sp = {1, UP_IDX_HEATER_OR_CHILLER, UP_VAR_DUTY, 5000, 60};
    ctl_on_setpoint(&a.ctl, 0, &sp);
    a.force_off = true;
    n = node_app_tick_node2(&a, 1000, &m2, f, sizeof f);
    up_tlm_node2 t2;
    CHECK(n && up_unpack_node2(f + UP_HEADER_LEN, f[5], &t2));
    CHECK_EQ_INT(t2.chiller_duty, 0);
    CHECK_EQ_INT(t2.pump_duty, 0);
    CHECK_EQ_INT(t2.p_peltier, 0);
}

/* pump_held (a bench build with the pump not armed): the frame reports pump 0, the heater duty as
 * the controller has it; SAFE still zeroes everything */
static void test_pump_held(void)
{
    ctl_config c;
    node_app a;
    ctl_config_node1(&c);
    node_app_init(&a, &c);
    CHECK(!a.pump_held);
    uint8_t f[UP_MAX_FRAME];
    node1_meas m = {150.0, false, 40.0, 39.0, 38.0, 37.0, 0.0, 40.0, 38.0, 24.0, false, NAN, false, NAN};
    up_setpoint sp = {1, UP_IDX_HEATER_OR_CHILLER, UP_VAR_DUTY, 5000, 60}; /* heater 0.5 */
    ctl_on_setpoint(&a.ctl, 0, &sp);
    a.pump_held = true;
    size_t n = node_app_tick_node1(&a, 1000, &m, f, sizeof f);
    up_tlm_node1 t;
    CHECK(n && up_unpack_node1(f + UP_HEADER_LEN, f[5], &t));
    CHECK_EQ_INT(t.pump_duty, 0);
    CHECK(t.heater_duty == up_ratio_raw(ctl_applied(&a.ctl, CTL_MAIN)) && t.heater_duty > 0);
    CHECK(ctl_applied(&a.ctl, CTL_PUMP) > 0.0); /* the controller still asks for its pump duty */

    ctl_config_node2(&c);
    node_app_init(&a, &c);
    a.pump_held = true;
    node2_meas m2 = {11.0, 1.2, 50.0, 46.0, 23.0};
    n = node_app_tick_node2(&a, 1000, &m2, f, sizeof f);
    up_tlm_node2 t2;
    CHECK(n && up_unpack_node2(f + UP_HEADER_LEN, f[5], &t2));
    CHECK_EQ_INT(t2.pump_duty, 0);
}

/* pump_test (bench pump test): the frame reports the test duty; SAFE and pump_held still win */
static void test_pump_test(void)
{
    ctl_config c;
    node_app a;
    ctl_config_node1(&c);
    node_app_init(&a, &c);
    CHECK(isnan(a.pump_test));
    uint8_t f[UP_MAX_FRAME];
    node1_meas m = {150.0, false, 40.0, 39.0, 38.0, 37.0, 1.2, 40.0, 38.0, 24.0, false, NAN, false, NAN};
    up_tlm_node1 t;
    a.pump_test = 0.75;
    size_t n = node_app_tick_node1(&a, 1000, &m, f, sizeof f);
    CHECK(n && up_unpack_node1(f + UP_HEADER_LEN, f[5], &t));
    CHECK_EQ_INT(t.pump_duty, 7500);
    a.force_off = true;
    n = node_app_tick_node1(&a, 2000, &m, f, sizeof f);
    CHECK(n && up_unpack_node1(f + UP_HEADER_LEN, f[5], &t));
    CHECK_EQ_INT(t.pump_duty, 0);
    a.force_off = false;
    a.pump_held = true;
    n = node_app_tick_node1(&a, 3000, &m, f, sizeof f);
    CHECK(n && up_unpack_node1(f + UP_HEADER_LEN, f[5], &t));
    CHECK_EQ_INT(t.pump_duty, 0);
}

int main(void)
{
    test_leds();
    test_relay_window();
    test_safe_force_off();
    test_pump_held();
    test_pump_test();
    return test_summary("test_platform_logic");
}
