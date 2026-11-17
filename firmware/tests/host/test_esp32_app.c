/* Host tests of the ESP32 decisions (firmware/esp32/node/main/node_logic.c):
 *  - node map: kid -> site, machines (machine_idx order), actuators
 *  - the keeper's setpoint JSON (as gateway/argogw/keeper.py publishes it) -> UART frame 0x20;
 *    the docs/uart.md setpoint example is reproduced byte for byte
 *  - every invalid setpoint is refused, nothing is forwarded
 *  - publish gate: nothing before SNTP, nothing 3 s after the last valid frame
 *  - topics */
#include "node_logic.h"
#include "test_util.h"
#include "uart_vectors.h"

static const uart_vector *vec(const char *name)
{
    for (size_t i = 0; i < N_UART_VECTORS; i++)
        if (strcmp(UART_VECTORS[i].name, name) == 0) return &UART_VECTORS[i];
    return NULL;
}

static sp_result parse(const node_info *n, const char *topic_machine, const char *json, up_setpoint *sp)
{
    return setpoint_from_json(n, topic_machine, json, strlen(json), 0, sp);
}

static void test_node_map(void)
{
    const node_info *n1 = node_by_kid("esp32-01"), *n2 = node_by_kid("esp32-02");
    CHECK(n1 && n2 && !node_by_kid("esp32-03") && !node_by_kid(NULL));
    CHECK_EQ_STR(n1->site, "site1");
    CHECK_EQ_INT(n1->telemetry_type, UP_TYPE_TLM_NODE1);
    CHECK_EQ_INT(node_machine_idx(n1, "pump_1"), 2);
    CHECK_EQ_INT(node_machine_idx(n1, "teg_1"), 5);
    CHECK_EQ_INT(node_machine_idx(n1, "chiller_1"), -1);
    CHECK(node_is_actuator(n1, "heater_1") && node_is_actuator(n1, "pump_1") && !node_is_actuator(n1, "tank_hot_1"));
    CHECK_EQ_STR(n2->site, "site2");
    CHECK_EQ_INT(n2->telemetry_type, UP_TYPE_TLM_NODE2);
    CHECK(node_is_actuator(n2, "chiller_1") && node_is_actuator(n2, "pump_2") && !node_is_actuator(n2, "meter_in_2"));
}

static void test_setpoints(void)
{
    const node_info *n1 = node_by_kid("esp32-01"), *n2 = node_by_kid("esp32-02");
    up_setpoint sp;

    /* the keeper's message (docs/dashboard-api.md section 10, keeper.py separators) */
    const char *heater = "{\"v\":1,\"machine\":\"heater_1\",\"var\":\"duty\",\"value\":0.72,\"ttl_s\":60,"
                         "\"setpoint_id\":9,\"plan_id\":\"mpc-20261117-030439\",\"valid_until\":1794822800891,"
                         "\"mirror_of\":null,\"ts\":1794821941456}";
    CHECK_EQ_INT(parse(n1, "heater_1", heater, &sp), SP_OK);
    CHECK_EQ_INT(sp.setpoint_id, 9);
    CHECK_EQ_INT(sp.machine_idx, UP_IDX_HEATER_OR_CHILLER);
    CHECK_EQ_INT(sp.var, UP_VAR_DUTY);
    CHECK_EQ_INT(sp.value, 7200);
    CHECK_EQ_INT(sp.ttl_s, 60);

    /* docs/uart.md setpoint example: pump of node 1 -> 0.75, id 7, frame seq 5 */
    const char *pump = "{ \"v\": 1, \"machine\": \"pump_1\", \"var\": \"duty\", \"value\": 0.75, \"ttl_s\": 60, "
                       "\"setpoint_id\": 7, \"mirror_of\": null }";
    CHECK_EQ_INT(parse(n1, "pump_1", pump, &sp), SP_OK);
    uint8_t pl[UP_LEN_SETPOINT], fr[UP_MAX_FRAME];
    size_t n = up_frame_build(UP_TYPE_SETPOINT, 5, pl, (uint8_t)up_pack_setpoint(&sp, pl), fr, sizeof fr);
    const uart_vector *v = vec("setpoint");
    CHECK(n == v->len && memcmp(fr, v->frame, n) == 0);

    /* node 2 */
    CHECK_EQ_INT(parse(n2, "chiller_1", "{\"v\":1,\"machine\":\"chiller_1\",\"var\":\"duty\",\"value\":0,"
                                        "\"ttl_s\":60,\"setpoint_id\":70000,\"mirror_of\":null}", &sp), SP_OK);
    CHECK_EQ_INT(sp.value, 0);
    CHECK_EQ_INT(sp.setpoint_id, 70000 - 65536); /* 16-bit field, echoed in the ack only */
    CHECK_EQ_INT(parse(n2, "pump_2", "{\"v\":1,\"machine\":\"pump_2\",\"var\":\"duty\",\"value\":1,"
                                     "\"setpoint_id\":3}", &sp), SP_OK);
    CHECK_EQ_INT(sp.value, 10000);

    /* refusals: nothing is forwarded */
    struct { const node_info *n; const char *topic, *json; sp_result want; } bad[] = {
        {n1, "heater_1", "{\"v\":1,\"machine\":\"pump_1\",\"var\":\"duty\",\"value\":0.5,\"setpoint_id\":1}", SP_WRONG_MACHINE},
        {n1, "tank_hot_1", "{\"v\":1,\"machine\":\"tank_hot_1\",\"var\":\"duty\",\"value\":0.5,\"setpoint_id\":1}", SP_NOT_ACTUATOR},
        {n1, "chiller_1", "{\"v\":1,\"machine\":\"chiller_1\",\"var\":\"duty\",\"value\":0.5,\"setpoint_id\":1}", SP_NOT_ACTUATOR},
        {n1, "heater_1", "{\"v\":1,\"machine\":\"heater_1\",\"var\":\"power\",\"value\":0.5,\"setpoint_id\":1}", SP_BAD_VAR},
        {n1, "heater_1", "{\"v\":1,\"machine\":\"heater_1\",\"var\":\"duty\",\"value\":1.2,\"setpoint_id\":1}", SP_BAD_VALUE},
        {n1, "heater_1", "{\"v\":1,\"machine\":\"heater_1\",\"var\":\"duty\",\"value\":-0.1,\"setpoint_id\":1}", SP_BAD_VALUE},
        {n1, "heater_1", "{\"v\":1,\"machine\":\"heater_1\",\"var\":\"duty\",\"value\":\"0.5\",\"setpoint_id\":1}", SP_BAD_VALUE},
        {n1, "heater_1", "{\"v\":1,\"machine\":\"heater_1\",\"var\":\"duty\",\"value\":null,\"setpoint_id\":1}", SP_BAD_VALUE},
        {n1, "heater_1", "{\"v\":1,\"machine\":\"heater_1\",\"var\":\"duty\",\"setpoint_id\":1}", SP_BAD_VALUE},
        {n1, "heater_1", "{\"v\":1,\"machine\":\"heater_1\",\"var\":\"duty\",\"value\":0.5,\"setpoint_id\":1,"
                         "\"mirror_of\":\"heater_1\"}", SP_MIRROR},
        {n1, "heater_1", "{\"v\":2,\"machine\":\"heater_1\",\"var\":\"duty\",\"value\":0.5,\"setpoint_id\":1}", SP_BAD_VERSION},
        {n1, "heater_1", "{\"machine\":\"heater_1\",\"var\":\"duty\",\"value\":0.5,\"setpoint_id\":1}", SP_BAD_VERSION},
        {n1, "heater_1", "{\"v\":1,\"machine\":\"heater_1\",\"var\":\"duty\",\"value\":0.5,\"setpoint_id\":1.5}", SP_BAD_ID},
        {n1, "heater_1", "{\"v\":1,\"machine\":\"heater_1\",\"var\":\"duty\",\"value\":0.5}", SP_BAD_ID},
        {n1, "heater_1", "{\"v\":1,\"machine\":\"heater_1\",\"var\":\"duty\",\"value\":0.5,\"setpoint_id\":1", SP_BAD_JSON},
        {n1, "heater_1", "{\"v\":1,\"machine\":\"heater_1\",\"var\":{\"x\":1}}", SP_BAD_JSON},
        {n1, "heater_1", "not json", SP_BAD_JSON},
        {n1, "heater_1", "{\"v\":1,\"machine\":\"heater_1\",\"var\":\"duty\",\"value\":0.5,\"setpoint_id\":1} trailing", SP_BAD_JSON},
    };
    /* valid_until already passed on the SNTP clock: refused (clock unknown: not checked) */
    CHECK_EQ_INT(setpoint_from_json(n1, "heater_1", heater, strlen(heater), 1794822800891LL, &sp), SP_OK);
    CHECK_EQ_INT(setpoint_from_json(n1, "heater_1", heater, strlen(heater), 1794822800892LL, &sp), SP_EXPIRED);
    CHECK_EQ_INT(setpoint_from_json(n1, "heater_1", heater, strlen(heater), 0, &sp), SP_OK);

    for (size_t i = 0; i < sizeof bad / sizeof bad[0]; i++) {
        sp_result r = parse(bad[i].n, bad[i].topic, bad[i].json, &sp);
        if (r != bad[i].want)
            printf("  case %zu: %s -> %s (expected %s)\n", i, bad[i].json, sp_result_name(r), sp_result_name(bad[i].want));
        CHECK(r == bad[i].want);
    }
}

static void test_publish_gate(void)
{
    link_state l = {0};
    int64_t now_s = 1794821941; /* SNTP-synced */
    CHECK_EQ_INT(publish_gate(&l, 0, now_s, 5), PUB_LINK_DOWN); /* no frame yet */
    link_on_frame(&l, 10000);
    CHECK_EQ_INT(publish_gate(&l, 10500, now_s, 5), PUB_OK);
    CHECK_EQ_INT(publish_gate(&l, 12999, now_s, 5), PUB_OK);
    CHECK_EQ_INT(publish_gate(&l, 13000, now_s, 5), PUB_LINK_DOWN); /* 3 s without a valid frame */
    CHECK_EQ_INT(publish_gate(&l, 10500, 1600000000, 5), PUB_NO_CLOCK); /* before SNTP: never */
    CHECK_EQ_INT(publish_gate(&l, 10500, now_s, 0), PUB_NO_DATA);
    link_on_frame(&l, 0xFFFFFF00u); /* uptime wrap */
    CHECK(link_up(&l, 0x00000100u));
}

static void test_topics(void)
{
    char t[64];
    CHECK(topic_for("site1", "heater_1", "telemetry", t, sizeof t) > 0);
    CHECK_EQ_STR(t, "argonauts/site1/heater_1/telemetry");
    CHECK(topic_for("site2", "chiller_1", "setpoint", t, sizeof t) > 0);
    CHECK_EQ_STR(t, "argonauts/site2/chiller_1/setpoint");
    CHECK_EQ_INT(topic_for("site1", "heater_1", "telemetry", t, 10), 0);
}

int main(void)
{
    test_node_map();
    test_setpoints();
    test_publish_gate();
    test_topics();
    return test_summary("test_esp32_app");
}
