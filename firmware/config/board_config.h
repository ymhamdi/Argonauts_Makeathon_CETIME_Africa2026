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

/* Pins follow the node as built (node 1 wiring, 18 Nov 2026): firmware/HARDWARE.md "Node wiring".
 * DS18B20 on one 1-Wire bus per node (every probe's yellow wire on one breadboard row), a 4.7 kOhm
 * pull-up to 3.3 V and the probes powered on VDD (3 wires, not parasitic) (SHEET), 12-bit (750 ms
 * conversion: started each second, read the next one, never blocking the loop). Positions are
 * mapped by ROM ID: an all-zero ID = not assigned yet, that position reads "missing" (safe: see
 * the interlocks). BENCH: firmware/HARDWARE.md "DS18B20". */
#define BOARD_ONEWIRE BOARD_PIN('A', 0)      /* Arduino A0 */
#define BOARD_DS18B20_RESOLUTION_BITS 12
typedef struct {
    const char *position;   /* the contract variable it measures */
    uint8_t rom[8];         /* 28 xx xx xx xx xx xx crc; all 0 = unassigned */
} board_ds18b20;

/* I2C1, Arduino D15 / D14: node 1's BME280 (0x76 / 0x77), 16x2 LCD on a PCF8574 backpack
 * (0x27 / 0x3F), MPU6050 (0x68, optional). 100 kHz: the PCF8574's maximum (SHEET). */
#define BOARD_I2C_SCL BOARD_PIN('B', 8)
#define BOARD_I2C_SDA BOARD_PIN('B', 9)
#define BOARD_I2C_HZ 100000u

/* YF-S201 flowmeter: F (Hz) = 7.5 x Q (L/min) = 450 pulses per litre (SHEET), +-10 %:
 * BENCH calibration with a measuring jug. Powered at 5 V, its output pulled up to 5 V inside the
 * meter (high > 4.7 V, SHEET). PB3 is 5 V tolerant (FT) only with its internal pull-up/down OFF
 * (STM32F401 datasheet, abs. max.), so the input has no pull; a 10 k / 20 k divider (to 3.3 V) in
 * the signal wire is still recommended (firmware/HARDWARE.md). */
#define BOARD_FLOW_K_PULSES_PER_L 450.0
#define BOARD_FLOW_INPUT BOARD_PIN('B', 3)   /* Arduino D3 (5 V tolerant), counted by interrupt (falling edge) */

/* the node's pump (pump_1 | pump_2) on an L298N, channel A (OUT1 / OUT2), 12 V on the L298N:
 * IN1 / IN2 set the direction (IN1 high, IN2 low = forward; both low = stopped), ENA (its jumper
 * removed) takes the PWM. 1 kHz: the L298N's bipolar outputs switch in ~2 us, so 20 kHz would
 * spend a large part of each period switching (CHOSEN). The L298N drops ~2 V: the pump sees ~10 V
 * at full duty (SHEET). BENCH: pump running backwards -> set BOARD_PUMP_REVERSED 1 (or swap OUT1 / OUT2). */
#define BOARD_PUMP_IN1 BOARD_PIN('B', 5)     /* Arduino D4 */
#define BOARD_PUMP_IN2 BOARD_PIN('B', 4)     /* Arduino D5 */
#define BOARD_PUMP_PWM BOARD_PIN('B', 10)    /* Arduino D6 = L298N ENA (TIM2_CH3) */
#define BOARD_PUMP_PWM_HZ 1000u
#define BOARD_PUMP_REVERSED 0

/* USART2 = the ST-Link virtual COM port (PA2 / PA3 on Nucleo-64): boot and 1 Hz status logs */
#define BOARD_LOG_BAUD 115200u

/* Watchdog: IWDG, 2 s (the 1 Hz loop kicks it; a hang resets to boot_safe) (CHOSEN) */
#define BOARD_IWDG_TIMEOUT_MS 2000u

#endif /* ARGONAUTS_BOARD_CONFIG_H */
