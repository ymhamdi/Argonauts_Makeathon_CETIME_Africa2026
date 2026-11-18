/* Host tests of firmware/esp32/node/main/window.c on fixed cases: the doc examples as a
 * one-frame window (docs/uart.md section 4), the Q_cold worked example (189.2 W / 0.7 /
 * 132.4 W), null vs absent, mean / last / any over several frames. The random comparison
 * with security/argosec/window.py is check_window.py. */
#include "test_util.h"
#include "uart_proto.h"
#include "uart_vectors.h"
#include "window.h"


static const uart_vector *vec(const char *name)
{
    for (size_t i = 0; i < N_UART_VECTORS; i++)
        if (strcmp(UART_VECTORS[i].name, name) == 0) return &UART_VECTORS[i];
    return NULL;
}


#if WIN_JSON_MAX >= 128 /* the normal build */
static const win_chiller_params CHILLER = {0.7, 1.0, 4186.0};

static const char *find(win_machine *m, size_t n, const char *machine)
{
    for (size_t i = 0; i < n; i++)
        if (strcmp(m[i].machine, machine) == 0) return m[i].json;
    return "(absent)";
}

static void test_node1_examples(void)
{
    win_node1 w;
    win_machine m[WIN_MAX_MACHINES];
    up_tlm_node1 t;
    const uart_vector *a = vec("node1a"), *b = vec("node1b");

    win_node1_reset(&w);
    CHECK(up_unpack_node1(a->frame + 6, a->frame[5], &t));
    win_node1_add(&w, &t);
    size_t n = win_node1_render(&w, m, NULL);
    CHECK_EQ_INT(n, 6);
    CHECK_EQ_STR(find(m, n, "heater_1"), "{\"P_heater\":216.0,\"duty\":0.7200,\"cutoff_tripped\":false}");
    CHECK_EQ_STR(find(m, n, "tank_hot_1"), "{\"T_top\":53.84,\"T_upper\":52.13,\"T_lower\":51.38,\"T_bot\":51.41}");
    CHECK_EQ_STR(find(m, n, "pump_1"), "{\"duty\":0.6000,\"vib_rms\":1.350}");
    CHECK_EQ_STR(find(m, n, "meter_out_1"), "{\"flow\":1.200,\"T_supply\":53.84,\"T_return\":51.46}");
    CHECK_EQ_STR(find(m, n, "ambient_1"), "{\"T_amb\":23.40}");
    CHECK_EQ_STR(find(m, n, "teg_1"), "{\"V_teg\":0.756}");
    char hb[48];
    CHECK(win_heartbeat_json(w.frames, w.mode, hb, sizeof hb));
    CHECK_EQ_STR(hb, "{\"mode\":\"remote\"}");

    /* example B: cutoff tripped, no optional sensor fitted (absent, not null) */
    win_node1_reset(&w);
    CHECK(up_unpack_node1(b->frame + 6, b->frame[5], &t));
    win_node1_add(&w, &t);
    n = win_node1_render(&w, m, NULL);
    CHECK_EQ_INT(n, 5); /* no teg_1 */
    CHECK_EQ_STR(find(m, n, "heater_1"), "{\"P_heater\":0.0,\"duty\":0.0000,\"cutoff_tripped\":true}");
    CHECK_EQ_STR(find(m, n, "pump_1"), "{\"duty\":0.6000}");
    CHECK_EQ_STR(find(m, n, "teg_1"), "(absent)");
    CHECK(win_heartbeat_json(w.frames, w.mode, hb, sizeof hb));
    CHECK_EQ_STR(hb, "{\"mode\":\"local_fallback\"}");

    /* a window: example A, then B: means, last duty, cutoff = any, optional sensor fitted in
     * one frame only = the mean of that frame */
    win_node1_reset(&w);
    CHECK(up_unpack_node1(a->frame + 6, a->frame[5], &t));
    win_node1_add(&w, &t);
    t.t_top = UP_MISSING_I16; /* a DS18B20 not answering: missing, never 0 */
    t.present = 0;
    win_node1_add(&w, &t);
    CHECK(up_unpack_node1(b->frame + 6, b->frame[5], &t));
    win_node1_add(&w, &t);
    n = win_node1_render(&w, m, NULL);
    CHECK_EQ_STR(find(m, n, "heater_1"), "{\"P_heater\":144.0,\"duty\":0.0000,\"cutoff_tripped\":true}");
    CHECK_EQ_STR(find(m, n, "tank_hot_1"), "{\"T_top\":56.98,\"T_upper\":54.22,\"T_lower\":52.60,\"T_bot\":51.81}");
    CHECK_EQ_STR(find(m, n, "pump_1"), "{\"duty\":0.6000,\"vib_rms\":1.350}");
    CHECK_EQ_STR(find(m, n, "teg_1"), "{\"V_teg\":0.756}");

    /* every sample of a sensor missing: null */
    win_node1_reset(&w);
    CHECK(up_unpack_node1(a->frame + 6, a->frame[5], &t));
    t.t_amb = UP_MISSING_I16;
    t.flow = UP_MISSING_U16;
    win_node1_add(&w, &t);
    win_node1_add(&w, &t);
    n = win_node1_render(&w, m, NULL);
    CHECK_EQ_STR(find(m, n, "ambient_1"), "{\"T_amb\":null}");
    CHECK_EQ_STR(find(m, n, "meter_out_1"), "{\"flow\":null,\"T_supply\":53.84,\"T_return\":51.46}");

    /* no frame in the window: nothing to publish */
    win_node1_reset(&w);
    CHECK_EQ_INT(win_node1_render(&w, m, NULL), 0);
    CHECK(!win_heartbeat_json(w.frames, w.mode, hb, sizeof hb));
}

/* the drip-tray leak sensor (present bit2, flags bit1, agg any) and mode safe with its reason
 * (flags bit2 leak / bit3 overheat) in the heartbeat */
static void test_node1_leak_and_safe(void)
{
    win_node1 w;
    win_machine m[WIN_MAX_MACHINES];
    up_tlm_node1 t;
    char hb[48];
    const uart_vector *a = vec("node1a");

    win_node1_reset(&w);
    CHECK(up_unpack_node1(a->frame + 6, a->frame[5], &t));
    t.present |= UP_PRESENT_LEAK; /* fitted, dry */
    win_node1_add(&w, &t);
    t.flags |= UP_FLAG_LEAK;      /* wet in the 2nd frame: the STM32 latches safe (leak) */
    t.mode = UP_MODE_SAFE;
    t.flags |= UP_FLAG_TRIP_LEAK;
    win_node1_add(&w, &t);
    size_t n = win_node1_render(&w, m, NULL);
    CHECK_EQ_STR(find(m, n, "tank_hot_1"),
                 "{\"T_top\":53.84,\"T_upper\":52.13,\"T_lower\":51.38,\"T_bot\":51.41,\"leak\":true}");
    CHECK(win_heartbeat_json_trip(w.frames, w.mode, up_trip_name(w.trip_flags), hb, sizeof hb));
    CHECK_EQ_STR(hb, "{\"mode\":\"safe\",\"trip\":\"leak\"}");

    /* overheat: the reason of the last frame */
    win_node1_reset(&w);
    t.flags = UP_FLAG_TRIP_OVERHEAT;
    win_node1_add(&w, &t);
    n = win_node1_render(&w, m, NULL);
    CHECK_EQ_STR(find(m, n, "tank_hot_1"),
                 "{\"T_top\":53.84,\"T_upper\":52.13,\"T_lower\":51.38,\"T_bot\":51.41,\"leak\":false}");
    CHECK(win_heartbeat_json_trip(w.frames, w.mode, up_trip_name(w.trip_flags), hb, sizeof hb));
    CHECK_EQ_STR(hb, "{\"mode\":\"safe\",\"trip\":\"overheat\"}");

    /* sensor not fitted: no leak variable; outside mode safe no trip, whatever the flags */
    win_node1_reset(&w);
    CHECK(up_unpack_node1(a->frame + 6, a->frame[5], &t));
    t.flags |= UP_FLAG_LEAK;
    win_node1_add(&w, &t);
    n = win_node1_render(&w, m, NULL);
    CHECK_EQ_STR(find(m, n, "tank_hot_1"), "{\"T_top\":53.84,\"T_upper\":52.13,\"T_lower\":51.38,\"T_bot\":51.41}");
    CHECK(win_heartbeat_json_trip(w.frames, w.mode, "leak", hb, sizeof hb));
    CHECK_EQ_STR(hb, "{\"mode\":\"remote\"}");
}

static void test_node2_q_cold(void)
{
    win_node2 w;
    win_machine m[WIN_MAX_MACHINES];
    up_tlm_node2 t;
    const uart_vector *a = vec("node2a");

    win_node2_reset(&w);
    CHECK(up_unpack_node2(a->frame + 6, a->frame[5], &t));
    win_node2_add(&w, &t);
    size_t n = win_node2_render(&w, &CHILLER, m, NULL);
    CHECK_EQ_INT(n, 5);
    /* docs/uart.md 4.3: Q_drive = 1.2/60 * 1.0 * 4186 * (53.76 - 51.5) = 189.2 W, Q_cold = 132.4 W */
    CHECK_EQ_STR(find(m, n, "chiller_1"),
                 "{\"P_peltier\":12.0,\"duty\":0.2000,\"Q_drive\":189.2,\"COP_used\":0.700,\"Q_cold\":132.4}");
    CHECK_EQ_STR(find(m, n, "tank_cold_1"), "{\"T_cold\":11.70}");
    CHECK_EQ_STR(find(m, n, "pump_2"), "{\"duty\":0.6000}");
    CHECK_EQ_STR(find(m, n, "meter_in_2"), "{\"flow\":1.200,\"T_supply\":53.76,\"T_return\":51.50}");
    CHECK_EQ_STR(find(m, n, "ambient_2"), "{\"T_amb\":23.10}");

    /* a null meter value gives null Q_drive and Q_cold (COP_used is still signed) */
    win_node2_reset(&w);
    t.t_return = UP_MISSING_I16;
    win_node2_add(&w, &t);
    n = win_node2_render(&w, &CHILLER, m, NULL);
    CHECK_EQ_STR(find(m, n, "chiller_1"),
                 "{\"P_peltier\":12.0,\"duty\":0.2000,\"Q_drive\":null,\"COP_used\":0.700,\"Q_cold\":null}");
}

/* every field at its widest value: the JSON still fits WIN_JSON_MAX, nothing is dropped */
static void test_worst_case_fits(void)
{
    win_node1 w1;
    win_node2 w2;
    win_machine m[WIN_MAX_MACHINES];
    size_t dropped = 99;
    up_tlm_node1 t1 = {0xFFFFFFFFu, 0xFF, UP_MODE_LOCAL_FALLBACK, 0x03, 65534, 9999, -32767, -32767, -32767, -32767,
                       9999, 65534, 65534, -32767, 32767, -32767, -32767};
    up_tlm_node2 t2 = {0xFFFFFFFFu, 0, UP_MODE_LOCAL_FALLBACK, 65534, 9999, -32767, 9999, 65534, 32767, -32767, -32767};
    win_chiller_params wide = {9.999, 1.0, 4186.0};
    win_node1_reset(&w1);
    win_node1_add(&w1, &t1);
    CHECK_EQ_INT(win_node1_render(&w1, m, &dropped), 6);
    CHECK_EQ_INT(dropped, 0);
    size_t longest = 0;
    for (int i = 0; i < 6; i++) longest = strlen(m[i].json) > longest ? strlen(m[i].json) : longest;
    win_node2_reset(&w2);
    win_node2_add(&w2, &t2);
    dropped = 99;
    CHECK_EQ_INT(win_node2_render(&w2, &wide, m, &dropped), 5);
    CHECK_EQ_INT(dropped, 0);
    for (int i = 0; i < 5; i++) longest = strlen(m[i].json) > longest ? strlen(m[i].json) : longest;
    printf("  worst case: longest values object %zu bytes (WIN_JSON_MAX %d)\n", longest, WIN_JSON_MAX);
    CHECK(longest < WIN_JSON_MAX);
}

#else /* the small-buffer build */
/* built a second time with a tiny WIN_JSON_MAX: an object that does not fit is left out and
 * counted, never published truncated */
static void test_overflow_counted(void)
{
    win_node1 w;
    win_machine m[WIN_MAX_MACHINES];
    up_tlm_node1 t;
    const uart_vector *a = vec("node1a");
    size_t dropped = 0;
    win_node1_reset(&w);
    CHECK(up_unpack_node1(a->frame + 6, a->frame[5], &t));
    win_node1_add(&w, &t);
    size_t n = win_node1_render(&w, m, &dropped);
    CHECK(dropped > 0);
    CHECK_EQ_INT(n + dropped, 6);
    for (size_t i = 0; i < n; i++) CHECK(m[i].json[strlen(m[i].json) - 1] == '}');
}

#endif

int main(void)
{
#if WIN_JSON_MAX >= 128
    test_node1_examples();
    test_node1_leak_and_safe();
    test_node2_q_cold();
    test_worst_case_fits();
    return test_summary("test_window");
#else
    test_overflow_counted();
    return test_summary("test_window (WIN_JSON_MAX small)");
#endif
}
