/* Host tests of the STM32 application core (firmware/stm32/node/app):
 *  - node_app: from the sensor values of the docs/uart.md examples, the 4 telemetry frames come
 *    out BYTE FOR BYTE (node 1 remote / local_fallback with cutoff, node 2 remote / boot_safe),
 *    and the doc's setpoint frame is answered with the doc's ack frame
 *  - a sensor not answering is sent as the missing marker, never 0
 *  - sensors.c: DS18B20 CRC-8 (Maxim AN27 vector), scratchpad decoding and its rejections,
 *    flowmeter, INA226 calibration and power, debounce */
#include <math.h>

#include "node_app.h"
#include "sensors.h"
#include "test_util.h"
#include "uart_vectors.h"

static const uart_vector *vec(const char *name)
{
    for (size_t i = 0; i < N_UART_VECTORS; i++)
        if (strcmp(UART_VECTORS[i].name, name) == 0) return &UART_VECTORS[i];
    return NULL;
}

static void check_frame(const char *name, const uint8_t *got, size_t n)
{
    const uart_vector *v = vec(name);
    CHECK_EQ_INT(n, v->len);
    int same = n == v->len && memcmp(got, v->frame, n) == 0;
    if (!same) {
        printf("  %s:\n    got     ", name);
        for (size_t i = 0; i < n; i++) printf("%02X ", got[i]);
        printf("\n    expected");
        for (size_t i = 0; i < v->len; i++) printf(" %02X", v->frame[i]);
        printf("\n");
    }
    CHECK(same);
}

static void setpoint(node_app *a, uint32_t now, uint8_t idx, double duty)
{
    uint8_t pl[UP_LEN_SETPOINT], fr[UP_MAX_FRAME], ack[64];
    up_setpoint s = {1, idx, UP_VAR_DUTY, up_ratio_raw(duty), 60};
    size_t n = up_frame_build(UP_TYPE_SETPOINT, 0, pl, (uint8_t)up_pack_setpoint(&s, pl), fr, sizeof fr);
    CHECK(node_app_rx(a, now, fr, n, ack, sizeof ack) > 0);
}

static void test_doc_frames(void)
{
    ctl_config c;
    node_app a;
    uint8_t out[UP_MAX_FRAME];
    size_t n;

    /* node 1 example A: remote, heater 0.72, pump 0.6, both optional sensors fitted */
    ctl_config_node1(&c);
    node_app_init(&a, &c);
    setpoint(&a, 100000, UP_IDX_HEATER_OR_CHILLER, 0.72);
    setpoint(&a, 100000, UP_IDX_PUMP, 0.6);
    a.tx_seq = 0x2A;
    node1_meas m1a = {216.0, false, 53.84, 52.13, 51.38, 51.41, 1.2, 53.84, 51.46, 23.4, true, 1.35, true, 0.756};
    n = node_app_tick_node1(&a, 123456, &m1a, out, sizeof out);
    check_frame("node1a", out, n);

    /* node 1 example B: local_fallback (60 s without a setpoint), KSD301 open (cutoff) at
     * 60.12 degC: heater forced to 0, pump on its schedule 0.6, no optional sensor fitted */
    node_app_init(&a, &c);
    setpoint(&a, 0, UP_IDX_PUMP, 0.6);
    a.tx_seq = 0x2B;
    node1_meas m1b = {0.0, true, 60.12, 58.4, 55.03, 52.6, 1.2, 60.1, 57.47, 24.1, false, NAN, false, NAN};
    n = node_app_tick_node1(&a, 123456, &m1b, out, sizeof out);
    CHECK_EQ_INT(a.ctl.mode, UP_MODE_LOCAL_FALLBACK);
    check_frame("node1b", out, n);

    /* node 2 example A: remote, Peltier 0.2 (P_peltier estimated 12.0 W), pump 0.6 */
    ctl_config_node2(&c);
    node_app_init(&a, &c);
    setpoint(&a, 100000, UP_IDX_HEATER_OR_CHILLER, 0.2);
    setpoint(&a, 100000, UP_IDX_PUMP, 0.6);
    a.tx_seq = 0x2C;
    node2_meas m2a = {11.7, 1.2, 53.76, 51.5, 23.1};
    n = node_app_tick_node2(&a, 123456, &m2a, out, sizeof out);
    check_frame("node2a", out, n);

    /* node 2 example B: boot_safe after a reset, inlet 31.2 degC (< 45: gate holds the Peltier off) */
    node_app_init(&a, &c);
    a.tx_seq = 0x2D;
    node2_meas m2b = {18.4, 0.6, 31.2, 30.9, 23.0};
    n = node_app_tick_node2(&a, 123456, &m2b, out, sizeof out);
    CHECK_EQ_INT(a.ctl.mode, UP_MODE_BOOT_SAFE);
    check_frame("node2b", out, n);

    /* the doc's setpoint (pump of node 1 -> 0.75) on a node whose pump limit is 0.6: the doc's
     * ack (status 1 clipped, applied 0.6) */
    ctl_config_node1(&c);
    c.max_duty[CTL_PUMP] = 0.6;
    node_app_init(&a, &c);
    a.tx_seq = 0x2C;
    const uart_vector *sp = vec("setpoint");
    n = node_app_rx(&a, 5000, sp->frame, sp->len, out, sizeof out);
    check_frame("ack", out, n);
    CHECK_EQ_INT(a.tx_seq, 0x2D); /* acks and telemetry share the STM32 -> ESP32 counter */
    CHECK_EQ_INT(a.acks_dropped, 0);
    uint8_t tiny[8];
    CHECK_EQ_INT(node_app_rx(&a, 6000, sp->frame, sp->len, tiny, sizeof tiny), 0); /* 13-byte ack, 8-byte buffer */
    CHECK_EQ_INT(a.acks_dropped, 1);
    CHECK_EQ_INT(a.ctl.mode, UP_MODE_REMOTE); /* the setpoint itself was applied */

    /* a sensor not answering: the missing marker, never 0 */
    up_tlm_node1 t;
    node1_meas mm = m1a;
    mm.t_upper = NAN;
    mm.flow = NAN;
    mm.p_heater = NAN;
    node_app_fill_node1(&a.ctl, 1, &mm, &t);
    CHECK_EQ_INT(t.t_upper, UP_MISSING_I16);
    CHECK_EQ_INT(t.flow, UP_MISSING_U16);
    CHECK_EQ_INT(t.p_heater, UP_MISSING_U16);
}

static void test_ds18b20(void)
{
    /* Maxim application note 27: ROM 02 1C B8 01 00 00 00 has CRC A2 */
    const uint8_t an27[] = {0x02, 0x1C, 0xB8, 0x01, 0x00, 0x00, 0x00};
    CHECK_EQ_INT(ds_crc8(an27, sizeof an27), 0xA2);
    /* the classic power-on scratchpad (85.0 degC, CRC 1C): valid CRC but no conversion -> NAN */
    const uint8_t por[9] = {0x50, 0x05, 0x4B, 0x46, 0x7F, 0xFF, 0x0C, 0x10, 0x1C};
    CHECK_EQ_INT(ds_crc8(por, 8), 0x1C);
    CHECK(isnan(ds_scratchpad_to_c(por)));

    struct { uint16_t raw; uint8_t cfg; double c; } ok[] = {
        {0x0191, 0x7F, 25.0625}, {0xFF5E, 0x7F, -10.125}, {0x035C, 0x7F, 53.75}, {0x0000, 0x7F, 0.0},
        {0x0195, 0x1F, 25.0} /* 9-bit: undefined low bits cleared */};
    for (size_t i = 0; i < sizeof ok / sizeof ok[0]; i++) {
        uint8_t sp[9] = {(uint8_t)(ok[i].raw & 0xFF), (uint8_t)(ok[i].raw >> 8), 0x4B, 0x46, ok[i].cfg, 0xFF, 0x0C, 0x10, 0};
        sp[8] = ds_crc8(sp, 8);
        double v = ds_scratchpad_to_c(sp);
        if (!(fabs(v - ok[i].c) < 1e-9)) printf("  ds18b20 %04X -> %f (expected %f)\n", ok[i].raw, v, ok[i].c);
        CHECK(fabs(v - ok[i].c) < 1e-9);
    }
    uint8_t sp[9] = {0x91, 0x01, 0x4B, 0x46, 0x7F, 0xFF, 0x0C, 0x10, 0};
    sp[8] = ds_crc8(sp, 8);
    sp[0] ^= 0x01; /* one bit flipped on the wire */
    CHECK(isnan(ds_scratchpad_to_c(sp)));
    uint8_t ff[9], zero[9] = {0};
    memset(ff, 0xFF, sizeof ff);
    CHECK(isnan(ds_scratchpad_to_c(ff)));   /* no device answers: bus idles high */
    CHECK(isnan(ds_scratchpad_to_c(zero))); /* bus held low: CRC 0 matches, config byte does not */

    uint8_t rom[8] = {DS18B20_FAMILY, 0xAA, 0xBB, 0xCC, 0xDD, 0xEE, 0x01, 0};
    rom[7] = ds_crc8(rom, 7);
    CHECK(ds_rom_valid(rom));
    rom[0] = 0x10; /* DS18S20 family */
    CHECK(!ds_rom_valid(rom));
}

static void test_flow_ina_debounce(void)
{
    CHECK(fabs(flow_lpm(9, 1000, 450.0) - 1.2) < 1e-12); /* 9 pulses in 1 s at 450 p/L */
    CHECK(fabs(flow_lpm(0, 1000, 450.0)) < 1e-12);
    CHECK(isnan(flow_lpm(9, 0, 450.0)));
    CHECK(isnan(flow_lpm(9, 1000, 0.0)));

    ina226_cal cal;
    CHECK(ina226_calibrate(0.002, 32.768, &cal)); /* 2 mOhm, 32.8 A full scale: 1 mA / bit */
    CHECK_EQ_INT(cal.calibration, 2560);
    CHECK(fabs(cal.current_lsb_a - 0.001) < 1e-12);
    CHECK(fabs(ina226_power_w(8640, &cal) - 216.0) < 1e-9);
    CHECK(fabs(ina226_bus_v(9600) - 12.0) < 1e-12);
    CHECK(!ina226_calibrate(0.0, 10.0, &cal));
    CHECK(!ina226_calibrate(100.0, 10.0, &cal)); /* CAL < 1: out of range */

    debounce d = {0};
    CHECK(!debounce_update(&d, false, 0, 5));
    CHECK(!debounce_update(&d, true, 10, 5));  /* changed, not held yet */
    CHECK(!debounce_update(&d, false, 12, 5)); /* bounce */
    CHECK(!debounce_update(&d, true, 13, 5));
    CHECK(!debounce_update(&d, true, 17, 5));
    CHECK(debounce_update(&d, true, 18, 5));   /* held 5 ms */
    CHECK(debounce_update(&d, false, 19, 5));
}

static void put_le(uint8_t *b, int v)
{
    b[0] = (uint8_t)(v & 0xFF);
    b[1] = (uint8_t)((v >> 8) & 0xFF);
}

static void put_adc20(uint8_t *b, uint32_t adc)
{
    b[0] = (uint8_t)(adc >> 12);
    b[1] = (uint8_t)(adc >> 4);
    b[2] = (uint8_t)((adc & 0x0F) << 4);
}

/* BME280 / BMP280: the BMP280 datasheet's worked example (section 3.12): adc_T 519888 ->
 * t_fine 128422, 25.08 degC; adc_P 415148 -> 100653.27 Pa. Then humidity's packed calibration,
 * the clamp and the "not measured" markers. */
static void test_bme280(void)
{
    const int dig[12] = {27504, 26435, -1000, 36477, -10685, 3024, 2855, 140, -7, 15500, -14600, 6000};
    uint8_t c88[26] = {0};
    for (int i = 0; i < 12; i++) put_le(c88 + 2 * i, dig[i]);
    c88[25] = 75; /* H1 */
    bme280_calib cal;
    bme280_parse_calib(c88, NULL, &cal); /* a BMP280 */
    CHECK(cal.t1 == 27504 && cal.t3 == -1000 && cal.p1 == 36477 && cal.p6 == -7 && cal.p9 == 6000);
    CHECK(!cal.has_humidity);
    uint8_t raw[8] = {0};
    put_adc20(raw, 415148);
    put_adc20(raw + 3, 519888);
    bme280_reading r;
    bme280_compensate(&cal, raw, &r);
    CHECK(fabs(r.t_c - 25.08) < 0.005);
    CHECK(fabs(r.p_pa - 100653.27) < 0.5);
    CHECK(isnan(r.rh)); /* BMP280: no humidity */

    /* BME280: H4 / H5 are 12-bit values packed in 0xE4..0xE6 (E5 split in two nibbles) */
    const uint8_t e1[7] = {0x6A, 0x01, 0x00, 0xFE, 0x35, 0x03, 0x1E}; /* H2 362, H3 0, H4 -27, H5 51, H6 30 */
    bme280_parse_calib(c88, e1, &cal);
    CHECK(cal.has_humidity && cal.h1 == 75 && cal.h2 == 362 && cal.h3 == 0);
    CHECK_EQ_INT(cal.h4, -27);
    CHECK_EQ_INT(cal.h5, 51);
    CHECK_EQ_INT(cal.h6, 30);
    const uint8_t e1_real[7] = {0x6A, 0x01, 0x00, 0x13, 0x28, 0x03, 0x1E}; /* H4 0x138 = 312, H5 50 */
    bme280_parse_calib(c88, e1_real, &cal);
    CHECK_EQ_INT(cal.h4, 312);
    CHECK_EQ_INT(cal.h5, 50);
    for (uint32_t adc_h = 0; adc_h < 0x8000; adc_h += 997) { /* any reading stays 0..100 % */
        raw[6] = (uint8_t)(adc_h >> 8);
        raw[7] = (uint8_t)adc_h;
        bme280_compensate(&cal, raw, &r);
        CHECK(r.rh >= 0.0 && r.rh <= 100.0);
    }
    raw[6] = 0x80; /* humidity skipped */
    raw[7] = 0x00;
    bme280_compensate(&cal, raw, &r);
    CHECK(isnan(r.rh) && !isnan(r.t_c));

    put_adc20(raw + 3, 0x80000); /* temperature not measured yet: everything missing */
    bme280_compensate(&cal, raw, &r);
    CHECK(isnan(r.t_c) && isnan(r.p_pa) && isnan(r.rh));
    memset(c88, 0, sizeof c88); /* blank calibration (bus read failed as zeros) */
    bme280_parse_calib(c88, e1, &cal);
    put_adc20(raw + 3, 519888);
    bme280_compensate(&cal, raw, &r);
    CHECK(isnan(r.t_c) && isnan(r.p_pa));
}

int main(void)
{
    test_doc_frames();
    test_ds18b20();
    test_flow_ina_debounce();
    test_bme280();
    return test_summary("test_stm32_app");
}
