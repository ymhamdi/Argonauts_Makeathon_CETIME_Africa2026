/*
 * board_config.h - what both node configs share. A pin is BOARD_PIN('B', 5) = PB5 (port letter,
 * pin number), so the configs stay plain C the host tests can check (no HAL here).
 * Every value says where it comes from:
 *   DOC     decided in docs/uart.md / docs/variables.md / contract/site.example.json
 *   SHEET   the part's datasheet
 *   CHOSEN  chosen here (free choice, any value meeting the comment works)
 *   BENCH   to measure or confirm on the rig: the procedure is in firmware/HARDWARE.md
 * An unknown that matters for safety defaults to the SAFE side (an unassigned temperature probe
 * reads "missing", and the interlocks hold its actuator at 0).
 */
#ifndef ARGONAUTS_BOARD_CONFIG_H
#define ARGONAUTS_BOARD_CONFIG_H

#include <stdint.h>

#define BOARD_PIN(port, n) ((uint16_t)(((port) - 'A') * 16 + (n)))
#define BOARD_PIN_PORT(p) ((char)('A' + (p) / 16))
#define BOARD_PIN_NUM(p) ((p) % 16)

/* STM32: any Nucleo-64 (NUCLEO-F401RE / F411RE / F446RE share the pinout and the Arduino headers
 * used below). CHOSEN: Nucleo, per docs/handover/04_hardware.md ("Nucleo / Blue Pill") and
 * docs/uart.md (USART2 = ST-Link virtual COM on Nucleo). BENCH: read the board's printed name. */
#define BOARD_STM32_NAME "Nucleo-64 (F401RE / F411RE / F446RE)"
#define BOARD_STM32_TIMER_CLK_HZ 84000000u   /* F401 at 84 MHz: the slowest of the three (SHEET) */

/* STM32 <-> ESP32 link: DOC (docs/uart.md section 1, decided) */
#define BOARD_UART_BAUD 115200u
#define BOARD_STM32_UART_TX BOARD_PIN('A', 9)  /* USART1 TX */
#define BOARD_STM32_UART_RX BOARD_PIN('A', 10) /* USART1 RX */
#define BOARD_ESP32_UART_RX_GPIO 16          /* UART2 RX (ESP32 GPIO number) */
#define BOARD_ESP32_UART_TX_GPIO 17          /* UART2 TX */

/* ESP32: DOC "ESP32 DevKit" (docs/handover/04_hardware.md A5); ESP-IDF v5.5.6 (firmware/README.md) */
#define BOARD_ESP32_NAME "ESP32-DevKitC (ESP32-WROOM-32)"

/* DS18B20 on one 1-Wire bus per node, 4.7 kOhm pull-up to 3.3 V (SHEET), 12-bit (750 ms conversion,
 * inside the 1 Hz loop). Positions are mapped by ROM ID: an all-zero ID = not assigned yet, that
 * position reads "missing" (safe: see the interlocks). BENCH: firmware/HARDWARE.md "DS18B20". */
#define BOARD_ONEWIRE BOARD_PIN('B', 5)      /* Arduino D4 (CHOSEN) */
#define BOARD_DS18B20_RESOLUTION_BITS 12
typedef struct {
    const char *position;   /* the contract variable it measures */
    uint8_t rom[8];         /* 28 xx xx xx xx xx xx crc; all 0 = unassigned */
} board_ds18b20;

/* I2C1 for the INA226 (and node 1's optional ADXL345): Arduino D15 / D14 (CHOSEN) */
#define BOARD_I2C_SCL BOARD_PIN('B', 8)
#define BOARD_I2C_SDA BOARD_PIN('B', 9)

/* YF-S201 flowmeter: F (Hz) = 7.5 x Q (L/min) = 450 pulses per litre (SHEET), +-10 %:
 * BENCH calibration with a measuring jug. Hall output pulled up to its 5 V supply: through a
 * 10 kOhm / 20 kOhm divider to the STM32 input (3.3 V). Counted by a timer in external-clock mode. */
#define BOARD_FLOW_K_PULSES_PER_L 450.0
#define BOARD_FLOW_INPUT BOARD_PIN('A', 0)   /* TIM2_ETR / CH1, Arduino A0 (CHOSEN) */

/* Watchdog: IWDG, 2 s (the 1 Hz loop kicks it; a hang resets to boot_safe) (CHOSEN) */
#define BOARD_IWDG_TIMEOUT_MS 2000u

#endif /* ARGONAUTS_BOARD_CONFIG_H */
