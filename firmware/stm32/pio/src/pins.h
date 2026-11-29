/*
 * pins.h - board_config's BOARD_PIN('B', 5) encodes (port - 'A') * 16 + n, which is exactly the
 * STM32duino PinName (PB_5 = 0x15): this turns it into the Arduino pin number the core's API
 * takes (pinMode, digitalWrite, analogRead, OneWire, attachInterrupt).
 */
#pragma once

#include <Arduino.h>

static inline uint32_t arduino_pin(uint16_t board_pin) { return pinNametoDigitalPin((PinName)board_pin); }
static inline PinName pin_name(uint16_t board_pin) { return (PinName)board_pin; }
