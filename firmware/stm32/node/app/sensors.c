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
