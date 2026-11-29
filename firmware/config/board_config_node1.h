/*
 * board_config_node1.h - node 1 (site1, esp32-01): heater, hot tank, pump 1, pipe outlet meter,
 * ambient, TEG. Sources: see board_config.h (DOC / SHEET / CHOSEN / BENCH).
 */
#ifndef ARGONAUTS_BOARD_CONFIG_NODE1_H
#define ARGONAUTS_BOARD_CONFIG_NODE1_H

#include "board_config.h"

/* DS18B20 positions (contract v4 order). BENCH: firmware/HARDWARE.md fills the ROM IDs. */
#define NODE1_DS18B20_COUNT 7
static const board_ds18b20 NODE1_DS18B20[NODE1_DS18B20_COUNT] = {
    {"tank_hot_1.T_top", {0}},   {"tank_hot_1.T_upper", {0}}, {"tank_hot_1.T_lower", {0}},
    {"tank_hot_1.T_bot", {0}},   {"meter_out_1.T_supply", {0}}, {"meter_out_1.T_return", {0}},
    {"ambient_1.T_amb", {0}},
};

/* Heater: 300 W (contract heater_1.P_nominal, DOC), KSD301 (60 degC) in series on the +12 V side
 * (DOC): see firmware/HARDWARE.md "KSD301 current" before powering it. NOT FITTED in this platform
 * configuration (the heater and its model are another session's): control.c still computes the
 * heater duty (logged on USART2), no pin is driven. */
#define NODE1_HEATER_FITTED 0
#define NODE1_HEATER_SUPPLY_V 12.0           /* DOC "12 V heater"; BENCH */

/* KSD301 status: an optocoupler (PC817) across the heater's + terminal (after the thermostat)
 * and ground: LED lit = contact closed. GPIO with pull-up: LOW = closed, HIGH = open = tripped.
 * Debounced 200 ms (sensors.c debounce_update). With the heater not fitted the input is not read
 * (cutoff_tripped false): a floating pull-up would read "tripped". Set FITTED 1 with the heater. */
#define NODE1_CUTOFF_FITTED 0
#define NODE1_CUTOFF_INPUT BOARD_PIN('C', 0)  /* Arduino A5 (D6 is the pump's ENA now) */
#define NODE1_CUTOFF_TRIPPED_LEVEL 1
#define NODE1_CUTOFF_DEBOUNCE_MS 200u

/* INA226 on the heater supply (when the heater is fitted): 0x40, a 75 mV / 50 A external shunt
 * (1.5 mOhm), current range 30 A (SHEET). BENCH: the shunt's printed value. Not read here. */
#define NODE1_INA226_ADDR 0x40u
#define NODE1_INA226_SHUNT_OHM 0.0015
#define NODE1_INA226_I_MAX_A 30.0

/* MPU6050 on pump_1 (contract pump_1.vib_rms, optional): I2C 0x68 (AD0 = GND, SHEET), +-2 g,
 * sampled every 5 ms; vib_rms = RMS of the acceleration minus its mean over the second (m/s2).
 * Not answering at boot: vib_rms not fitted (the frame's present bit 0). */
#define NODE1_MPU6050_ADDR 0x68u
#define NODE1_VIB_SAMPLE_MS 5u
#define NODE1_VIB_ALARM_MS2 3.0              /* yellow LED blinking above it (CHOSEN: pumps run ~1.4) */

/* Leak sensor (analog water sensor) on PA1, Arduino A1 (the TEG is not fitted any more: teg_1 is
 * never sent). Read after a short discharge through the pull-down (a floating input reads dry).
 * Leak = above the threshold for LEAK_HOLD_MS: SAFE (every output off, red LED steady). */
#define NODE1_LEAK_ADC BOARD_PIN('A', 1)
#define NODE1_LEAK_THRESHOLD_V 1.0           /* CHOSEN; BENCH: dry / wet readings in the log */
#define NODE1_LEAK_HOLD_MS 2000u

/* "chauffe" LED (heater status), PA8 = Arduino D7, through 330 Ohm to GND (lit = HIGH). The
 * heater is not fitted: the LED shows the heater duty control.c computes (PWM brightness = duty,
 * off in SAFE), so the heater logic can be seen working on the bench. */
#define NODE1_HEATER_LED BOARD_PIN('A', 8)

/* Ambient air: a BME280 on I2C (0x76, or 0x77 with SDO high), on the dry shelf. It gives
 * ambient_1.T_amb (the contract's one ambient temperature per node), plus humidity and pressure
 * for the LCD and the log (not in the v4 frame). A DS18B20 assigned to ambient_1.T_amb takes over
 * when the BME280 does not answer. A BMP280 (same board, no humidity) is accepted too. */
#define NODE1_BME280_ADDR_A 0x76u
#define NODE1_BME280_ADDR_B 0x77u

/* 16x2 LCD on a PCF8574 I2C backpack (0x27; 0x3F for the PCF8574A), powered at 5 V. BENCH: its
 * pull-ups go to 5 V and the BME280 shares the bus (firmware/HARDWARE.md "I2C at 5 V"). */
#define NODE1_LCD_ADDR_A 0x27u
#define NODE1_LCD_ADDR_B 0x3Fu
#define NODE1_LCD_PAGE_MS 3000u              /* the top line cycles: ambient, temperatures, link */

/* Status LEDs, each through 220 Ohm to GND (lit = HIGH), see status_led.h. Node 1 as built has
 * only the GREEN one (A2, 330 Ohm): NODE1_LED_SINGLE 1 = the whole state on it (status_led_single:
 * steady remote, slow blink local_fallback, flicker SAFE, blink boot_safe), plus the "pulse <n>"
 * flashes of the HIL bridge (a node-1 packet verified by the gateway: 1, a period anchored: 3). */
#define NODE1_LED_SINGLE 1
#define NODE1_LED_RED BOARD_PIN('A', 6)      /* Arduino D12 */
#define NODE1_LED_YELLOW BOARD_PIN('B', 0)   /* Arduino A3 */
#define NODE1_LED_GREEN BOARD_PIN('A', 4)    /* Arduino A2 */

#endif /* ARGONAUTS_BOARD_CONFIG_NODE1_H */
