/*
 * i2c_devices.cpp - see i2c_devices.h.
 */
#include "i2c_devices.h"

#include <IWatchdog.h>
#include <Wire.h>
#include <string.h>

#include "board_config.h"
#include "pins.h"

#if ARGO_NODE == 1
#include "board_config_node1.h"
#endif

#define RETRY_MS 10000u
#define BUS_RECHECK_MS 2000u /* a bad bus: its lines looked at again (cheap: ~0.1 ms) */

static Print *logp;
static uint32_t bme_retry_ms, lcd_retry_ms; /* the parts' own retries (10 s) */
static bool bme_found, lcd_found;
static bool bus_up;          /* Wire started on a healthy bus */
static uint32_t bus_retry_ms;

/* Diagnostic only, after the hardware scan timed out: the same scan bit-banged on the two pins
 * (open drain: released = input, the pull-ups take the line high). Finding the parts here but not
 * with the peripheral points at the peripheral; finding nothing points at the wiring / power. */
static bool bb_scl_release(uint32_t scl)
{
    pinMode(scl, INPUT);
    for (int i = 0; i < 1000; i++) { /* clock stretching, up to ~1 ms */
        if (digitalRead(scl)) return true;
        delayMicroseconds(1);
    }
    return false;
}
static void bb_low(uint32_t pin)
{
    digitalWrite(pin, LOW);
    pinMode(pin, OUTPUT);
}
static int bb_probe(uint32_t scl, uint32_t sda, uint8_t addr) /* 1 ACK, 0 NACK, -1 SCL held low */
{
    pinMode(sda, INPUT);
    if (!bb_scl_release(scl)) return -1;
    delayMicroseconds(5);
    bb_low(sda); /* START */
    delayMicroseconds(5);
    bb_low(scl);
    uint8_t b = (uint8_t)(addr << 1); /* write */
    for (int i = 7; i >= 0; i--) {
        if (b & (1 << i)) pinMode(sda, INPUT);
        else bb_low(sda);
        delayMicroseconds(5);
        if (!bb_scl_release(scl)) return -1;
        delayMicroseconds(5);
        bb_low(scl);
    }
    pinMode(sda, INPUT); /* ACK bit */
    delayMicroseconds(5);
    if (!bb_scl_release(scl)) return -1;
    delayMicroseconds(3);
    int ack = digitalRead(sda) == LOW;
    delayMicroseconds(2);
    bb_low(scl);
    bb_low(sda); /* STOP */
    delayMicroseconds(5);
    bb_scl_release(scl);
    delayMicroseconds(5);
    pinMode(sda, INPUT);
    delayMicroseconds(10);
    return ack;
}
/* pull `pin` low for 20 us, release it, and time how long the pull-up takes it back high (us;
 * -1 = still low after 5 ms). A healthy bus: a few us. The other line is sampled meanwhile. */
static long bb_rise_us(uint32_t pin, uint32_t other, int *other_low)
{
    bb_low(pin);
    delayMicroseconds(20);
    *other_low = digitalRead(other) == LOW;
    uint32_t t0 = micros();
    pinMode(pin, INPUT);
    while (!digitalRead(pin))
        if (micros() - t0 > 5000) return -1;
    return (long)(micros() - t0);
}
static void bb_lines_report(Print &log)
{
    uint32_t scl = arduino_pin(BOARD_I2C_SCL), sda = arduino_pin(BOARD_I2C_SDA);
    int o1, o2;
    long r_scl = bb_rise_us(scl, sda, &o1);
    delayMicroseconds(100);
    long r_sda = bb_rise_us(sda, scl, &o2);
    log.print("I2C1 lines: SCL back high after ");
    log.print(r_scl);
    log.print(" us (SDA ");
    log.print(o1 ? "pulled low with it" : "stayed high");
    log.print("), SDA back high after ");
    log.print(r_sda);
    log.print(" us (SCL ");
    log.print(o2 ? "pulled low with it" : "stayed high");
    log.println("); -1 = held low");
}

static void bb_scan(Print &log)
{
    uint32_t scl = arduino_pin(BOARD_I2C_SCL), sda = arduino_pin(BOARD_I2C_SDA);
    bb_lines_report(log);
    log.print("I2C1 bit-banged scan (diagnostic):");
    int n = 0;
    for (uint8_t a = 0x08; a < 0x78; a++) {
        int r = bb_probe(scl, sda, a);
        if (r < 0) {
            log.print(" SCL held low at 0x");
            log.print(a, HEX);
            break;
        }
        if (r) {
            log.print(" 0x");
            log.print(a, HEX);
            n++;
        }
    }
    log.println(n ? "" : " nothing answers");
    pinMode(scl, INPUT);
    pinMode(sda, INPUT);
}

/* Both lines must idle high (pull-ups present, nothing holding them low) before Wire touches
 * them: on a held-low line every transfer runs into the HAL's timeout, and a scan of 112 addresses
 * then outlasts the 2 s watchdog. A slave stuck mid-byte (SDA low, SCL high) is released by
 * clocking SCL up to 9 times. */
static int last_fault = -1; /* 0 ok, 1 held low, 2 floating, 3 shorted: logged when it changes */

static bool bus_lines_ok(Print &log, bool verbose)
{
    uint32_t scl = arduino_pin(BOARD_I2C_SCL), sda = arduino_pin(BOARD_I2C_SDA);
    pinMode(scl, INPUT);
    pinMode(sda, INPUT);
    delayMicroseconds(20);
    if (digitalRead(scl) && !digitalRead(sda)) {
        pinMode(scl, OUTPUT_OPEN_DRAIN);
        for (int i = 0; i < 9 && !digitalRead(sda); i++) {
            digitalWrite(scl, LOW);
            delayMicroseconds(10);
            digitalWrite(scl, HIGH);
            delayMicroseconds(10);
        }
        pinMode(scl, INPUT);
        delayMicroseconds(20);
    }
    int l_scl = digitalRead(scl), l_sda = digitalRead(sda);
    /* a floating line (no pull-up: no part powered / connected) can read high by chance: read again
     * against the internal ~40 kOhm pull-down (a few us), which only a real pull-up overrides */
    pinMode(scl, INPUT_PULLDOWN);
    pinMode(sda, INPUT_PULLDOWN);
    delayMicroseconds(5);
    int p_scl = digitalRead(scl), p_sda = digitalRead(sda);
    pinMode(scl, INPUT);
    pinMode(sda, INPUT);
    if (l_scl && l_sda && !(p_scl && p_sda)) {
        verbose = verbose || last_fault != 2;
        last_fault = 2;
        if (verbose) {
            log.print("I2C1: no pull-up on ");
            log.print(!p_scl && !p_sda ? "SCL D15 and SDA D14" : !p_scl ? "SCL D15" : "SDA D14");
            log.println(" (the line floats) -> I2C off, rechecked every 2 s. Nothing powered is connected there:"
                        " check the LCD's 5 V / GND, the BME280's 3.3 V / GND, and the SDA / SCL jumpers.");
        }
        return false;
    }
    if (l_scl && l_sda) {
        /* SDA and SCL bridged (one breadboard row): each follows the other down */
        int sda_followed, scl_followed;
        bb_rise_us(scl, sda, &sda_followed);
        delayMicroseconds(50);
        bb_rise_us(sda, scl, &scl_followed);
        if (sda_followed && scl_followed) {
            verbose = verbose || last_fault != 3;
            last_fault = 3;
            if (verbose)
                log.println("I2C1: SDA (D14) and SCL (D15) are SHORTED together (pulling one low pulls the other)"
                            " -> I2C off, rechecked every 2 s. Look for the two wires, or two pins of the BME280 /"
                            " LCD, in the same breadboard row; power off and check continuity D14-D15.");
            return false;
        }
        last_fault = 0;
        return true;
    }
    verbose = verbose || last_fault != 1;
    last_fault = 1;
    if (verbose) {
        log.print("I2C1: bus held LOW at idle (SCL D15 = ");
        log.print(l_scl);
        log.print(", SDA D14 = ");
        log.print(l_sda);
        log.println(") -> I2C off, rechecked every 2 s. Check: a part without power (LCD 5 V, BME280 3.3 V)"
                    " clamps the lines; SDA/SCL swapped or touching GND; no pull-ups.");
    }
    return false;
}

static void bus_start(Print &log)
{
    Wire.setSDA(arduino_pin(BOARD_I2C_SDA));
    Wire.setSCL(arduino_pin(BOARD_I2C_SCL));
    Wire.begin();
    Wire.setClock(BOARD_I2C_HZ);
    bus_up = true;
    log.print("I2C1 PB8 SCL / PB9 SDA, 100 kHz, idle levels high, devices:");
    int n = 0;
    uint32_t t0 = millis();
    for (uint8_t a = 0x08; a < 0x78; a++) {
        IWatchdog.reload();
        uint32_t t = millis();
        Wire.beginTransmission(a);
        bool ack = Wire.endTransmission() == 0;
        if (ack) {
            log.print(" 0x");
            if (a < 16) log.print('0');
            log.print(a, HEX);
            n++;
        }
        if (millis() - t > 50) { /* a NACK takes ~0.1 ms: this is a timeout, the bus is not answering */
            log.print(" ... address 0x");
            log.print(a, HEX);
            log.println(" timed out: scan stopped (bus jammed?)");
            Wire.end();
            bus_up = false;
            bb_scan(log);
            return;
        }
    }
    log.print(n ? "" : " none (check SDA D14 / SCL D15 and the parts' power)");
    log.print(" (");
    log.print(millis() - t0);
    log.println(" ms)");
}

void i2c_bus_begin(Print &log)
{
    logp = &log;
    if (bus_lines_ok(log, true)) bus_start(log);
}

bool i2c_bus_ok(void) { return bus_up; }

/* called by the retry paths: a bus that was held low at boot is looked at again every 10 s */
static bool bus_ready(uint32_t now_ms)
{
    if (bus_up) return true;
    if ((uint32_t)(now_ms - bus_retry_ms) < BUS_RECHECK_MS) return false;
    bus_retry_ms = now_ms;
    if (!logp || !bus_lines_ok(*logp, false)) return false;
    logp->println("I2C1: lines high now, starting the bus");
    bus_start(*logp);
    if (bus_up) bme_retry_ms = lcd_retry_ms = now_ms - RETRY_MS; /* look for the parts right away */
    return bus_up;
}

__attribute__((unused)) static bool reg_write(uint8_t addr, uint8_t reg, uint8_t v)
{
    Wire.beginTransmission(addr);
    Wire.write(reg);
    Wire.write(v);
    return Wire.endTransmission() == 0;
}

__attribute__((unused)) static bool reg_read(uint8_t addr, uint8_t reg, uint8_t *buf, uint8_t n)
{
    /* register address with a STOP, then the read: a NACK after a repeated-start write (no STOP)
     * left the STM32's I2C peripheral busy, and every later transfer on the bus failed */
    Wire.beginTransmission(addr);
    Wire.write(reg);
    if (Wire.endTransmission() != 0) return false;
    if (Wire.requestFrom(addr, n) != n) return false;
    for (uint8_t i = 0; i < n; i++) buf[i] = (uint8_t)Wire.read();
    return true;
}

static bool present(uint8_t addr)
{
    Wire.beginTransmission(addr);
    return Wire.endTransmission() == 0;
}

bool i2c_present(uint8_t addr) { return bus_up && present(addr); }

void i2c_recover(void);

/* after a failed transfer: lines low (a part plugged in shorted / clamped the bus) -> stop Wire and
 * go back to the 2 s line check, which reports the fault and restarts the bus once it is gone;
 * lines high -> re-initialise the peripheral (see i2c_recover) */
void i2c_bus_lost_check(void)
{
    if (!bus_up) return;
    if (!digitalRead(arduino_pin(BOARD_I2C_SCL)) || !digitalRead(arduino_pin(BOARD_I2C_SDA))) {
        Wire.end();
        bus_up = false;
        last_fault = -1; /* log the next diagnosis */
        bus_retry_ms = millis() - BUS_RECHECK_MS;
        bme_found = lcd_found = false;
        if (logp) logp->println("I2C1: lines low after a failed transfer -> bus stopped, diagnosing");
        return;
    }
    i2c_recover();
}

/* STM32duino 4.x: a transfer with data bytes that is NACKed (or any HAL error) can leave the I2C
 * peripheral in an error state where every later transfer returns 4 (seen on the bench, 19 Nov).
 * Re-initialising the peripheral clears it; the parts keep their own state. */
void i2c_recover(void)
{
    if (!bus_up) return;
    Wire.end();
    Wire.setSDA(arduino_pin(BOARD_I2C_SDA));
    Wire.setSCL(arduino_pin(BOARD_I2C_SCL));
    Wire.begin();
    Wire.setClock(BOARD_I2C_HZ);
}

/* ------------------------------------------------------------------ BME280 */
#if ARGO_NODE == 1
static uint8_t bme_addr;
static bool bme_logged_missing;
static bme280_calib bme_cal;

bool ambient_begin(Print &log)
{
    bme_found = false;
    if (!bus_up) return false;
    const uint8_t addrs[2] = {NODE1_BME280_ADDR_A, NODE1_BME280_ADDR_B};
    for (uint8_t a : addrs) {
        uint8_t id = 0;
        if (!present(a) || !reg_read(a, 0xD0, &id, 1) || (id != BME280_CHIP_ID && id != BMP280_CHIP_ID)) continue;
        bool hum = id == BME280_CHIP_ID;
        uint8_t c88[26], ce1[7];
        reg_write(a, 0xE0, 0xB6); /* soft reset: reloads the calibration */
        delay(5);
        if (!reg_read(a, 0x88, c88, sizeof c88) || (hum && !reg_read(a, 0xE1, ce1, sizeof ce1))) continue;
        bme280_parse_calib(c88, hum ? ce1 : NULL, &bme_cal);
        /* ctrl_hum x1 (written before ctrl_meas, which latches it); config: standby 1000 ms,
         * IIR filter 4; ctrl_meas: T x1, P x1, normal mode */
        bool ok = (!hum || reg_write(a, 0xF2, 0x01)) && reg_write(a, 0xF5, 0xA8) && reg_write(a, 0xF4, 0x27);
        if (!ok) continue;
        bme_addr = a;
        bme_found = true;
        bme_logged_missing = false;
        log.print(hum ? "BME280" : "BMP280 (no humidity)");
        log.print(" at 0x");
        log.print(a, HEX);
        log.println(hum ? " -> ambient_1.T_amb, humidity, pressure" : " -> ambient_1.T_amb, pressure");
        return true;
    }
    if (!bme_logged_missing) {
        log.println("BME280: not answering at 0x76 / 0x77 -> T_amb from a DS18B20 if one is assigned, else missing");
        bme_logged_missing = true;
    }
    return false;
}

bool ambient_ok(void) { return bme_found; }
bool ambient_has_humidity(void) { return bme_found && bme_cal.has_humidity; }

void ambient_read(bme280_reading *r, uint32_t now_ms)
{
    r->t_c = r->p_pa = r->rh = NAN;
    if (!bme_found) {
        if (!bus_ready(now_ms)) return;
        if ((uint32_t)(now_ms - bme_retry_ms) >= RETRY_MS) {
            bme_retry_ms = now_ms;
            if (logp) ambient_begin(*logp);
        }
        return;
    }
    uint8_t raw[8];
    if (!reg_read(bme_addr, 0xF7, raw, sizeof raw)) {
        i2c_bus_lost_check();
        bme_found = false;
        bme_retry_ms = now_ms;
        if (logp) logp->println("BME280 stopped answering -> T_amb missing (rechecked every 2 s)");
        return;
    }
    bme280_compensate(&bme_cal, raw, r);
}
#else
bool ambient_begin(Print &) { return false; }
bool ambient_ok(void) { return false; }
bool ambient_has_humidity(void) { return false; }
void ambient_read(bme280_reading *r, uint32_t) { r->t_c = r->p_pa = r->rh = NAN; }
#endif

/* ------------------------------------------------------------------ LCD (HD44780 via PCF8574) */
/* PCF8574 backpack wiring (the common one): P0 RS, P1 RW, P2 EN, P3 backlight, P4..P7 = D4..D7 */
#define LCD_RS 0x01
#define LCD_EN 0x04
#define LCD_BL 0x08
#define LCD_COLS 16
#define LCD_CHARS_PER_CALL 4

static uint8_t lcd_addr;
static bool lcd_logged_missing;
static char want[2][LCD_COLS], shown[2][LCD_COLS];
static int8_t cur_row = -1, cur_col = -1; /* where the LCD's address counter is; -1 = unknown */

/* one byte as two nibbles, each latched on EN's falling edge: one I2C transfer of 4 bytes */
static uint8_t lcd_last_err; /* Wire.endTransmission(): 2 address NACK, 3 data NACK, 4 other, 5 timeout */

static bool lcd_byte(uint8_t v, uint8_t rs)
{
    uint8_t hi = (uint8_t)((v & 0xF0) | rs | LCD_BL), lo = (uint8_t)(((v << 4) & 0xF0) | rs | LCD_BL);
    Wire.beginTransmission(lcd_addr);
    Wire.write((uint8_t)(hi | LCD_EN));
    Wire.write(hi);
    Wire.write((uint8_t)(lo | LCD_EN));
    Wire.write(lo);
    lcd_last_err = Wire.endTransmission();
    return lcd_last_err == 0;
}

static bool lcd_nibble(uint8_t hi4)
{
    Wire.beginTransmission(lcd_addr);
    Wire.write((uint8_t)(hi4 | LCD_BL | LCD_EN));
    Wire.write((uint8_t)(hi4 | LCD_BL));
    return Wire.endTransmission() == 0;
}

static bool lcd_init_controller(void)
{
    delay(50); /* > 40 ms after power-up */
    /* the HD44780 "initialisation by instruction" into 4-bit mode */
    bool ok = lcd_nibble(0x30);
    delay(5);
    ok = ok && lcd_nibble(0x30);
    delay(1);
    ok = ok && lcd_nibble(0x30);
    delay(1);
    ok = ok && lcd_nibble(0x20);
    delay(1);
    ok = ok && lcd_byte(0x28, 0) /* 4-bit, 2 lines, 5x8 */ && lcd_byte(0x08, 0) /* display off */ &&
         lcd_byte(0x01, 0); /* clear */
    delay(3);           /* clear takes 1.52 ms */
    ok = ok && lcd_byte(0x06, 0) /* entry: increment, no shift */ && lcd_byte(0x0C, 0); /* on, no cursor */
    return ok;
}

bool lcd_begin(Print &log)
{
    static const uint8_t addrs[] = {0x27, 0x3F, 0x20, 0x21, 0x22, 0x23, 0x24, 0x25, 0x26,
                                    0x38, 0x39, 0x3A, 0x3B, 0x3C, 0x3D, 0x3E};
    lcd_found = false;
    if (!bus_up) return false;
    for (uint8_t a : addrs) {
        if (!present(a)) continue;
        lcd_addr = a;
        if (!lcd_init_controller()) continue;
        memset(shown, ' ', sizeof shown); /* cleared */
        cur_row = cur_col = -1;
        lcd_found = true;
        lcd_logged_missing = false;
        log.print("LCD 16x2 (PCF8574) at 0x");
        log.println(a, HEX);
        return true;
    }
    if (!lcd_logged_missing) {
        log.println("LCD: no PCF8574 backpack answering (0x27 / 0x3F / 0x20-0x26 / 0x38-0x3E)");
        lcd_logged_missing = true;
    }
    return false;
}

bool lcd_ok(void) { return lcd_found; }

void lcd_dump(Print &log)
{
    log.print("lcd: |");
    for (int r = 0; r < 2; r++) {
        for (int c = 0; c < LCD_COLS; c++) log.print(shown[r][c] >= 32 && shown[r][c] < 127 ? shown[r][c] : '?');
        log.print('|');
    }
    log.println(lcd_found ? " ok" : " NOT ANSWERING");
}

void lcd_set_line(uint8_t row, const char *text)
{
    if (row > 1) return;
    size_t n = strlen(text);
    for (int i = 0; i < LCD_COLS; i++) want[row][i] = i < (int)n ? text[i] : ' ';
}

void lcd_service(uint32_t now_ms)
{
    if (!lcd_found) {
        if (!bus_ready(now_ms)) return;
        if ((uint32_t)(now_ms - lcd_retry_ms) >= RETRY_MS) {
            lcd_retry_ms = now_ms;
            if (logp) lcd_begin(*logp);
        }
        return;
    }
    int written = 0;
    for (int r = 0; r < 2 && written < LCD_CHARS_PER_CALL; r++) {
        for (int c = 0; c < LCD_COLS && written < LCD_CHARS_PER_CALL; c++) {
            if (want[r][c] == shown[r][c]) continue;
            if (cur_row != r || cur_col != c) {
                if (!lcd_byte((uint8_t)(0x80 | (r ? 0x40 : 0x00) | c), 0)) goto lost; /* set DDRAM address */
                cur_row = (int8_t)r;
                cur_col = (int8_t)c;
            }
            if (!lcd_byte((uint8_t)want[r][c], LCD_RS)) goto lost;
            shown[r][c] = want[r][c];
            cur_col = (int8_t)(c + 1 < LCD_COLS ? c + 1 : -1);
            written++;
        }
    }
    return;
lost:
    lcd_found = false;
    lcd_retry_ms = now_ms;
    if (logp) {
        logp->print("LCD stopped answering (Wire error ");
        logp->print(lcd_last_err);
        logp->print(", SCL ");
        logp->print(digitalRead(arduino_pin(BOARD_I2C_SCL)));
        logp->print(" SDA ");
        logp->print(digitalRead(arduino_pin(BOARD_I2C_SDA)));
        logp->println(")");
    }
    i2c_bus_lost_check();
}
