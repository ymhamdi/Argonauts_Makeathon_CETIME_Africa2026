/*
 * sensors - the hardware-independent half of the STM32's sensor drivers (portable C, host
 * tested). The board code (HAL: 1-Wire bit timing, I2C, timer capture, GPIO) moves the bytes;
 * these functions check and convert them. Every reading that cannot be trusted becomes NAN,
 * which the telemetry frame sends as the "missing" marker: NEVER 0 (docs/uart.md section 3).
 * Pins, ROM IDs, the flowmeter K-factor and the INA226 shunt live in board_config_nodeN.h.
 */
#ifndef ARGONAUTS_SENSORS_H
#define ARGONAUTS_SENSORS_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* ---------------------------------------------------------------- DS18B20 (1-Wire) */
#define DS18B20_FAMILY 0x28
#define DS18B20_CONVERT_MS_12BIT 750 /* "convert T" for the whole bus, read each ROM after it */

uint8_t ds_crc8(const uint8_t *p, size_t n); /* Dallas/Maxim CRC-8 (x^8 + x^5 + x^4 + 1) */
bool ds_rom_valid(const uint8_t rom[8]);     /* CRC and DS18B20 family code */
/* Scratchpad (9 bytes, as read) -> degC. NAN if: CRC wrong (noise, no device: all 0xFF), the
 * configuration byte is not a DS18B20's (all 0x00: bus held low), or the power-on value 85.0
 * (no conversion done; the rig's water never exceeds 60 degC). */
double ds_scratchpad_to_c(const uint8_t sp[9]);

/* ---------------------------------------------------------------- YF-S201 flowmeter */
/* pulses counted over interval_ms -> L/min with K pulses per litre (board_config). NAN if the
 * interval or K is not positive. 0 pulses -> 0.0 L/min (a stopped pump reads 0, and the gateway
 * flags it below_range: below 1.0 L/min a YF-S201 cannot tell slow from stopped). */
double flow_lpm(uint32_t pulses, uint32_t interval_ms, double k_pulses_per_l);

/* ---------------------------------------------------------------- INA226 power monitor */
typedef struct {
    double current_lsb_a; /* A per bit of the current register */
    uint16_t calibration; /* value for register 0x05 */
} ina226_cal;

/* CAL = 0.00512 / (current_LSB x R_shunt), current_LSB = I_max / 2^15. false if out of range. */
bool ina226_calibrate(double r_shunt_ohm, double i_max_a, ina226_cal *out);
double ina226_power_w(uint16_t power_reg, const ina226_cal *c); /* P = reg x 25 x current_LSB */
double ina226_bus_v(uint16_t bus_reg);                            /* V = reg x 1.25 mV */

/* ---------------------------------------------------------------- BME280 / BMP280 (I2C) */
#define BME280_CHIP_ID 0x60
#define BMP280_CHIP_ID 0x58 /* same board, no humidity */

typedef struct {
    uint16_t t1;
    int16_t t2, t3;
    uint16_t p1;
    int16_t p2, p3, p4, p5, p6, p7, p8, p9;
    uint8_t h1, h3;
    int16_t h2, h4, h5;
    int8_t h6;
    bool has_humidity;
} bme280_calib;

typedef struct {
    double t_c;  /* degC */
    double p_pa; /* Pa */
    double rh;   /* % (NAN on a BMP280) */
} bme280_reading;

/* calib_88: the 26 bytes at 0x88..0xA1; calib_e1: the 7 bytes at 0xE1..0xE7 (NULL on a BMP280). */
void bme280_parse_calib(const uint8_t calib_88[26], const uint8_t *calib_e1, bme280_calib *out);
/* raw: the 8 bytes at 0xF7..0xFE (press, temp, hum). Datasheet floating-point compensation.
 * NAN for a skipped / not-yet-measured value (0x80000, 0x8000), a blank calibration (t1 = 0, p1 = 0)
 * or a result outside the sensor's range (-40..85 degC, 300..1100 hPa); humidity clamped 0..100. */
void bme280_compensate(const bme280_calib *c, const uint8_t raw[8], bme280_reading *out);

/* ---------------------------------------------------------------- debounce (KSD301 status GPIO) */
typedef struct {
    bool stable;
    bool last_raw;
    uint32_t since_ms;
    bool init;
} debounce;

/* The stable level: the raw level once it has held for hold_ms ("a few ms", board_config). */
bool debounce_update(debounce *d, bool raw, uint32_t now_ms, uint32_t hold_ms);

#ifdef __cplusplus
}
#endif
#endif /* ARGONAUTS_SENSORS_H */
