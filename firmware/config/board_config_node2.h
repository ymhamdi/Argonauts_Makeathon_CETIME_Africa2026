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

/* Peltier: 60 W (contract chiller_1.P_nominal, DOC). PWM ripple shortens a Peltier's life and
 * wastes power (I^2 R at the peaks): 20 kHz plus an LC filter (or a buck stage), CHOSEN.
 * P_peltier stays "estimated" (P_nominal x duty) in contract v4: no INA226 needed on node 2. */
#define NODE2_PELTIER_PWM BOARD_PIN('B', 4)  /* TIM3_CH1, Arduino D5 */
#define NODE2_PELTIER_PWM_HZ 20000u

/* Pump 2: as pump 1 (no flowmeter on pump 2: flowmeter 2 is the pipe inlet meter) */
#define NODE2_PUMP_PWM BOARD_PIN('C', 7)     /* TIM3_CH2, Arduino D9 */
#define NODE2_PUMP_PWM_HZ 20000u

#endif /* ARGONAUTS_BOARD_CONFIG_NODE2_H */
