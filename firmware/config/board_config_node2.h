/*
 * board_config_node2.h - node 2 (site2, esp32-02): Peltier "chiller", cold tank, pump 2, pipe
 * inlet meter, ambient. Sources: see board_config.h (DOC / SHEET / CHOSEN / BENCH).
 */
#ifndef ARGONAUTS_BOARD_CONFIG_NODE2_H
#define ARGONAUTS_BOARD_CONFIG_NODE2_H

#include "board_config.h"

/* DS18B20 positions. meter_in_2.T_supply is also chiller_1.T_drive (the Peltier gate's sensor). */
#define NODE2_DS18B20_COUNT 4
static const board_ds18b20 NODE2_DS18B20[NODE2_DS18B20_COUNT] = {
    {"tank_cold_1.T_cold", {0}}, {"meter_in_2.T_supply", {0}}, {"meter_in_2.T_return", {0}},
    {"ambient_2.T_amb", {0}},
};

/* Peltier: 60 W (contract chiller_1.P_nominal, DOC), switched by a relay on PA6 (Arduino D12):
 * the duty becomes a slow on/off window (relay_window.c): 10 s windows, no on or off time shorter
 * than 1 s (CHOSEN: a relay must not chatter, and a Peltier prefers long steady periods to PWM
 * ripple). P_peltier stays "estimated" (P_nominal x duty) in contract v4. */
#define NODE2_PELTIER_RELAY BOARD_PIN('A', 6)
#define NODE2_PELTIER_RELAY_ACTIVE_HIGH 1    /* BENCH: many relay modules are active LOW */
#define NODE2_RELAY_PERIOD_MS 10000u
#define NODE2_RELAY_MIN_MS 1000u

/* Pump 2: the L298N of board_config.h (IN1 PB5, IN2 PB4, ENA PB10). No flowmeter on pump 2:
 * flowmeter 2 (PB3) is the pipe inlet meter. */

#endif /* ARGONAUTS_BOARD_CONFIG_NODE2_H */
