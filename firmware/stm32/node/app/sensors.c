/*
 * sensors.c - see sensors.h.
 */
#include "sensors.h"

#include <math.h>

uint8_t ds_crc8(const uint8_t *p, size_t n)
{
    uint8_t crc = 0;
    while (n--) {
        uint8_t b = *p++;
        for (int i = 0; i < 8; i++) {
            uint8_t mix = (uint8_t)((crc ^ b) & 0x01);
            crc >>= 1;
            if (mix) crc ^= 0x8C; /* 0x31 reflected */
            b >>= 1;
        }
    }
    return crc;
}

bool ds_rom_valid(const uint8_t rom[8])
{
    return rom[0] == DS18B20_FAMILY && ds_crc8(rom, 7) == rom[7];
}

double ds_scratchpad_to_c(const uint8_t sp[9])
{
    if (ds_crc8(sp, 8) != sp[8]) return NAN;
    if ((sp[4] & 0x9F) != 0x1F) return NAN; /* configuration register: 0 R1 R0 1 1 1 1 1 */
    int16_t raw = (int16_t)((uint16_t)sp[0] | ((uint16_t)sp[1] << 8));
    switch ((sp[4] >> 5) & 0x03) { /* resolution: clear the undefined low bits */
    case 0: raw = (int16_t)(raw & ~7); break;  /* 9 bit */
    case 1: raw = (int16_t)(raw & ~3); break;  /* 10 bit */
    case 2: raw = (int16_t)(raw & ~1); break;  /* 11 bit */
    default: break;                            /* 12 bit */
    }
    if (raw == 0x0550) return NAN; /* 85.0 degC: power-on reset value, no conversion done */
    return raw / 16.0;
}

double flow_lpm(uint32_t pulses, uint32_t interval_ms, double k_pulses_per_l)
{
    if (interval_ms == 0 || !(k_pulses_per_l > 0.0)) return NAN;
    return (double)pulses / k_pulses_per_l * 60000.0 / (double)interval_ms;
}

bool ina226_calibrate(double r_shunt_ohm, double i_max_a, ina226_cal *out)
{
    if (!(r_shunt_ohm > 0.0) || !(i_max_a > 0.0)) return false;
    double lsb = i_max_a / 32768.0;
    double cal = 0.00512 / (lsb * r_shunt_ohm);
    if (cal < 1.0 || cal > 32767.0) return false; /* register is 15 bits */
    out->calibration = (uint16_t)cal;              /* truncate: current_LSB stays >= the asked one */
    out->current_lsb_a = 0.00512 / ((double)out->calibration * r_shunt_ohm);
    return true;
}

double ina226_power_w(uint16_t power_reg, const ina226_cal *c) { return power_reg * 25.0 * c->current_lsb_a; }

double ina226_bus_v(uint16_t bus_reg) { return bus_reg * 1.25e-3; }

bool debounce_update(debounce *d, bool raw, uint32_t now_ms, uint32_t hold_ms)
{
    if (!d->init) {
        d->init = true;
        d->stable = d->last_raw = raw;
        d->since_ms = now_ms;
        return d->stable;
    }
    if (raw != d->last_raw) {
        d->last_raw = raw;
        d->since_ms = now_ms;
    } else if (raw != d->stable && (uint32_t)(now_ms - d->since_ms) >= hold_ms) {
        d->stable = raw;
    }
    return d->stable;
}

/* ---------------------------------------------------------------- BME280 / BMP280 */
static uint16_t le_u16(const uint8_t *p) { return (uint16_t)(p[0] | (p[1] << 8)); }
static int16_t le_s16(const uint8_t *p) { return (int16_t)le_u16(p); }

void bme280_parse_calib(const uint8_t calib_88[26], const uint8_t *calib_e1, bme280_calib *out)
{
    const uint8_t *c = calib_88;
    out->t1 = le_u16(c + 0);
    out->t2 = le_s16(c + 2);
    out->t3 = le_s16(c + 4);
    out->p1 = le_u16(c + 6);
    out->p2 = le_s16(c + 8);
    out->p3 = le_s16(c + 10);
    out->p4 = le_s16(c + 12);
    out->p5 = le_s16(c + 14);
    out->p6 = le_s16(c + 16);
    out->p7 = le_s16(c + 18);
    out->p8 = le_s16(c + 20);
    out->p9 = le_s16(c + 22);
    out->h1 = c[25];
    out->has_humidity = calib_e1 != NULL;
    if (calib_e1) {
        const uint8_t *e = calib_e1;
        out->h2 = le_s16(e + 0);
        out->h3 = e[2];
        out->h4 = (int16_t)(((int8_t)e[3] * 16) | (e[4] & 0x0F)); /* 12-bit signed: E4[7:0], E5[3:0] */
        out->h5 = (int16_t)(((int8_t)e[5] * 16) | (e[4] >> 4));   /* 12-bit signed: E6[7:0], E5[7:4] */
        out->h6 = (int8_t)e[6];
    } else {
        out->h2 = out->h4 = out->h5 = 0;
        out->h3 = 0;
        out->h6 = 0;
    }
}

void bme280_compensate(const bme280_calib *c, const uint8_t raw[8], bme280_reading *out)
{
    out->t_c = out->p_pa = out->rh = NAN;
    int32_t adc_p = (int32_t)(((uint32_t)raw[0] << 12) | ((uint32_t)raw[1] << 4) | (raw[2] >> 4));
    int32_t adc_t = (int32_t)(((uint32_t)raw[3] << 12) | ((uint32_t)raw[4] << 4) | (raw[5] >> 4));
    int32_t adc_h = (int32_t)(((uint32_t)raw[6] << 8) | raw[7]);
    if (c->t1 == 0 || adc_t == 0x80000) return; /* blank calibration / temperature not measured */

    /* temperature (datasheet 8.1 / BMP280 3.12, double precision) */
    double v1 = ((double)adc_t / 16384.0 - (double)c->t1 / 1024.0) * (double)c->t2;
    double d = (double)adc_t / 131072.0 - (double)c->t1 / 8192.0;
    double v2 = d * d * (double)c->t3;
    double t_fine = v1 + v2;
    double t = t_fine / 5120.0;
    if (!(t >= -40.0 && t <= 85.0)) return;
    out->t_c = t;

    /* pressure */
    if (c->p1 != 0 && adc_p != 0x80000) {
        double a = t_fine / 2.0 - 64000.0;
        double b = a * a * (double)c->p6 / 32768.0;
        b = b + a * (double)c->p5 * 2.0;
        b = b / 4.0 + (double)c->p4 * 65536.0;
        a = ((double)c->p3 * a * a / 524288.0 + (double)c->p2 * a) / 524288.0;
        a = (1.0 + a / 32768.0) * (double)c->p1;
        if (a != 0.0) {
            double p = 1048576.0 - (double)adc_p;
            p = (p - b / 4096.0) * 6250.0 / a;
            a = (double)c->p9 * p * p / 2147483648.0;
            b = p * (double)c->p8 / 32768.0;
            p = p + (a + b + (double)c->p7) / 16.0;
            if (p >= 30000.0 && p <= 110000.0) out->p_pa = p;
        }
    }

    /* humidity (BME280 only) */
    if (c->has_humidity && adc_h != 0x8000) {
        double h = t_fine - 76800.0;
        h = ((double)adc_h - ((double)c->h4 * 64.0 + (double)c->h5 / 16384.0 * h)) *
            ((double)c->h2 / 65536.0 * (1.0 + (double)c->h6 / 67108864.0 * h * (1.0 + (double)c->h3 / 67108864.0 * h)));
        h = h * (1.0 - (double)c->h1 * h / 524288.0);
        out->rh = h > 100.0 ? 100.0 : (h < 0.0 ? 0.0 : h);
    }
}
