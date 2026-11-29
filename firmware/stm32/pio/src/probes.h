/*
 * probes - the node's DS18B20 on its 1-Wire bus (PA0 = A0), non-blocking at 1 Hz:
 * every second probes_tick() reads the conversion started one second before (>= 750 ms for
 * 12 bits), then starts the next one on the bus. Positions come from board_config_nodeN.h
 * (NODEn_DS18B20: contract variable + ROM ID). A position whose ROM
 * is unassigned (all zero), not found on a bus, or whose scratchpad fails (CRC, 85.0 degC
 * power-on value, bus held low: sensors.c ds_scratchpad_to_c) reads NAN = "missing".
 */
#pragma once

#include <Arduino.h>

#include "board_config.h"

#define PROBES_MAX 8

void probes_begin(Print &log);           /* search the bus, log every ROM found and the mapping */
void probes_tick(double values[PROBES_MAX]); /* values[i] for position i of the node's table */
int probes_count(void);
const char *probes_name(int i);           /* "tank_hot_1.T_top" */
int probes_index(const char *position);   /* -1 if the node has no such position */
