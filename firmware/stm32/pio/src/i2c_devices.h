/*
 * i2c_devices - node 1's I2C parts on I2C1 (PB8 SCL / PB9 SDA, 100 kHz): the BME280 (ambient air)
 * and the 16x2 LCD on its PCF8574 backpack. The arithmetic (BME280 compensation) is portable C in
 * sensors.c; this file only moves bytes. Neither part is required: one that does not answer is
 * logged once and looked for again every 10 s (a loose wire put back works without a reset).
 * A failed transfer drops the part at once, so a broken bus never holds the loop (IWDG 2 s).
 */
#pragma once

#include <Arduino.h>

#include "sensors.h"

void i2c_bus_begin(Print &log);   /* idle levels checked, Wire on PB8 / PB9 at BOARD_I2C_HZ, a scan, logged */
bool i2c_bus_ok(void);            /* false: the bus was held low (I2C left off, looked at again every 2 s) */
bool i2c_present(uint8_t addr);   /* address-only probe: probe first, a NACKed data write jams the peripheral */
void i2c_recover(void);           /* re-initialise the I2C peripheral after a failed transfer */
void i2c_bus_lost_check(void);    /* after a failed transfer: lines low -> diagnose again, else i2c_recover() */

/* BME280 / BMP280: normal mode, x1 oversampling, a new value every ~1 s */
bool ambient_begin(Print &log);   /* 0x76 then 0x77; true when found */
bool ambient_ok(void);
bool ambient_has_humidity(void);
void ambient_read(bme280_reading *r, uint32_t now_ms); /* NAN fields when absent; retries every 10 s */

/* LCD: lcd_set_line() only changes a buffer; lcd_service() (every loop pass) writes at most a few
 * changed characters per call, so a full refresh never blocks the loop. */
bool lcd_begin(Print &log);       /* 0x27 / 0x3F, then 0x20..0x26 / 0x38..0x3E */
bool lcd_ok(void);
void lcd_set_line(uint8_t row, const char *text); /* padded / cut to 16 characters */
void lcd_service(uint32_t now_ms);
void lcd_dump(Print &log);        /* "lcd: |line 1|line 2| ok": what the screen shows now */
