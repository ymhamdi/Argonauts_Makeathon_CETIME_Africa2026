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

/* Heater: 300 W (contract heater_1.P_nominal, DOC), low-side MOSFET, PWM 1 kHz (resistive load:
 * any frequency; CHOSEN). The KSD301 (60 degC) is in series on the +12 V side (DOC): see
 * firmware/HARDWARE.md "KSD301 current" before powering it. */
#define NODE1_HEATER_PWM BOARD_PIN('B', 4)   /* TIM3_CH1, Arduino D5 */
#define NODE1_HEATER_PWM_HZ 1000u
#define NODE1_HEATER_SUPPLY_V 12.0           /* DOC "12 V heater"; BENCH */

/* KSD301 status: an optocoupler (PC817) across the heater's + terminal (after the thermostat)
 * and ground: LED lit = contact closed. GPIO with pull-up: LOW = closed, HIGH = open = tripped.
 * Debounced 200 ms (sensors.c debounce_update). CHOSEN; BENCH: open it with a heat gun once. */
#define NODE1_CUTOFF_INPUT BOARD_PIN('B', 10) /* Arduino D6 */
#define NODE1_CUTOFF_TRIPPED_LEVEL 1
#define NODE1_CUTOFF_DEBOUNCE_MS 200u

/* Pump 1: 12 V DC pump, low-side MOSFET, PWM 20 kHz (above hearing; CHOSEN) */
#define NODE1_PUMP_PWM BOARD_PIN('C', 7)     /* TIM3_CH2, Arduino D9 */
#define NODE1_PUMP_PWM_HZ 20000u

/* INA226 on the heater supply: I2C address 0x40 (A0 = A1 = GND, SHEET). 300 W / 12 V = 25 A:
 * an external 75 mV / 50 A shunt (1.5 mOhm), current range 30 A (45 mV, under the INA226's
 * 81.92 mV; SHEET). BENCH: the shunt's printed value. */
#define NODE1_INA226_ADDR 0x40u
#define NODE1_INA226_SHUNT_OHM 0.0015
#define NODE1_INA226_I_MAX_A 30.0

/* optional sensors (contract: optional, `present` bits): ADXL345 on pump_1 at 0x53 (SDO = GND,
 * SHEET), the TEG on an ADC input through a divider (V_teg < 3.3 V at this rig's lift). */
#define NODE1_ADXL345_ADDR 0x53u
#define NODE1_TEG_ADC BOARD_PIN('A', 1)       /* ADC1_IN1, Arduino A1 */

#endif /* ARGONAUTS_BOARD_CONFIG_NODE1_H */
