/* Host tests of firmware/config/board_config_node{1,2}.h: the values the board code will use are
 * consistent with the spec and with each other (pins, link, INA226, flowmeter, PWM, DS18B20). */
#include <math.h>
#include <string.h>

#include "board_config_node1.h"
#include "board_config_node2.h"
#include "sensors.h"
#include "test_util.h"

static int distinct(const uint16_t *p, size_t n)
{
    for (size_t i = 0; i < n; i++)
        for (size_t j = i + 1; j < n; j++)
            if (p[i] == p[j]) {
                printf("  pin P%c%d used twice\n", BOARD_PIN_PORT(p[i]), BOARD_PIN_NUM(p[i]));
                return 0;
            }
    return 1;
}

static int unique_positions(const board_ds18b20 *d, size_t n)
{
    for (size_t i = 0; i < n; i++)
        for (size_t j = i + 1; j < n; j++)
            if (!strcmp(d[i].position, d[j].position)) return 0;
    return 1;
}

int main(void)
{
    /* the link: docs/uart.md section 1 */
    CHECK_EQ_INT(BOARD_UART_BAUD, 115200);
    CHECK(BOARD_STM32_UART_TX == BOARD_PIN('A', 9) && BOARD_STM32_UART_RX == BOARD_PIN('A', 10));
    CHECK(BOARD_ESP32_UART_RX_GPIO == 16 && BOARD_ESP32_UART_TX_GPIO == 17);

    /* no pin used twice on a node */
    /* (PA2 / PA3 = USART2, the ST-Link virtual COM port: never used for anything else) */
    const uint16_t n1[] = {BOARD_STM32_UART_TX, BOARD_STM32_UART_RX, BOARD_ONEWIRE, BOARD_I2C_SCL, BOARD_I2C_SDA,
                           BOARD_FLOW_INPUT, BOARD_PUMP_IN1, BOARD_PUMP_IN2, BOARD_PUMP_PWM, NODE1_CUTOFF_INPUT,
                           NODE1_LEAK_ADC, NODE1_HEATER_LED, NODE1_LED_RED, NODE1_LED_YELLOW, NODE1_LED_GREEN,
                           BOARD_PIN('A', 2), BOARD_PIN('A', 3)};
    const uint16_t n2[] = {BOARD_STM32_UART_TX, BOARD_STM32_UART_RX, BOARD_ONEWIRE, BOARD_I2C_SCL, BOARD_I2C_SDA,
                           BOARD_FLOW_INPUT, BOARD_PUMP_IN1, BOARD_PUMP_IN2, BOARD_PUMP_PWM, NODE2_PELTIER_RELAY,
                           BOARD_PIN('A', 2), BOARD_PIN('A', 3)};
    CHECK(distinct(n1, sizeof n1 / sizeof n1[0]));
    CHECK(distinct(n2, sizeof n2 / sizeof n2[0]));

    /* INA226: the calibration register is valid, the heater current fits the range, and the
     * shunt voltage at full range stays under the INA226's 81.92 mV */
    ina226_cal cal;
    CHECK(ina226_calibrate(NODE1_INA226_SHUNT_OHM, NODE1_INA226_I_MAX_A, &cal));
    CHECK(cal.current_lsb_a >= NODE1_INA226_I_MAX_A / 32768.0 && cal.current_lsb_a < NODE1_INA226_I_MAX_A / 32768.0 * 1.01);
    double i_heater = 300.0 / NODE1_HEATER_SUPPLY_V;  /* heater_1.P_nominal 300 W */
    CHECK(i_heater < NODE1_INA226_I_MAX_A);
    CHECK(NODE1_INA226_I_MAX_A * NODE1_INA226_SHUNT_OHM < 0.08192);
    CHECK(fabs(ina226_power_w(2000, &cal) - 2000 * 25.0 * cal.current_lsb_a) < 1e-9);

    /* YF-S201: 1.2 L/min (pumps 0.6) = 9 pulses a second at 450 pulses / L */
    CHECK(fabs(flow_lpm(9, 1000, BOARD_FLOW_K_PULSES_PER_L) - 1.2) < 1e-9);
    CHECK(fabs(flow_lpm(75, 10000, BOARD_FLOW_K_PULSES_PER_L) - 1.0) < 1e-9); /* the flow_range_min */

    /* the node as built (18 Nov, firmware/HARDWARE.md "Node wiring"): 1-Wire A0 (PA0), flow D3
     * (PB3), L298N IN1 D4 (PB5) / IN2 D5 (PB4) / ENA D6 (PB10), "chauffe" LED D7 (PA8), I2C D15 /
     * D14 (PB8 / PB9), leak A1 (PA1); node 1 status LEDs red PA6 / yellow PB0 / green PA4, node 2
     * Peltier relay PA6 */
    CHECK(BOARD_ONEWIRE == BOARD_PIN('A', 0) && BOARD_FLOW_INPUT == BOARD_PIN('B', 3));
    CHECK(BOARD_PUMP_IN1 == BOARD_PIN('B', 5) && BOARD_PUMP_IN2 == BOARD_PIN('B', 4) && BOARD_PUMP_PWM == BOARD_PIN('B', 10));
    CHECK(NODE1_HEATER_LED == BOARD_PIN('A', 8));
    /* the I2C devices: distinct addresses, the PCF8574's 100 kHz */
    const uint16_t i2c[] = {NODE1_BME280_ADDR_A, NODE1_BME280_ADDR_B, NODE1_LCD_ADDR_A, NODE1_LCD_ADDR_B, NODE1_MPU6050_ADDR};
    CHECK(distinct(i2c, sizeof i2c / sizeof i2c[0]));
    CHECK(BOARD_I2C_HZ <= 100000u);
    CHECK(BOARD_I2C_SCL == BOARD_PIN('B', 8) && BOARD_I2C_SDA == BOARD_PIN('B', 9));
    CHECK(NODE1_LEAK_ADC == BOARD_PIN('A', 1));
    CHECK(NODE1_LED_RED == BOARD_PIN('A', 6) && NODE1_LED_YELLOW == BOARD_PIN('B', 0) && NODE1_LED_GREEN == BOARD_PIN('A', 4));
    CHECK(NODE2_PELTIER_RELAY == BOARD_PIN('A', 6));
    CHECK_EQ_INT(NODE1_MPU6050_ADDR, 0x68);
    CHECK(NODE1_HEATER_FITTED == 0 && NODE1_CUTOFF_FITTED == 0); /* heater: another session's */
    /* pump PWM: at least 1000 timer counts per period (0.1 % duty resolution) on the slowest clock */
    CHECK(BOARD_STM32_TIMER_CLK_HZ / BOARD_PUMP_PWM_HZ >= 1000);
    /* the relay window: room for both the shortest on and the shortest off time */
    CHECK(NODE2_RELAY_PERIOD_MS >= 2 * NODE2_RELAY_MIN_MS && NODE2_RELAY_MIN_MS >= 500);
    CHECK(NODE1_LEAK_THRESHOLD_V > 0.2 && NODE1_LEAK_THRESHOLD_V < 3.3 && NODE1_LEAK_HOLD_MS >= 1000);

    /* DS18B20: one entry per contract position; an unassigned (all-zero) ROM is never "valid",
     * so its position reads missing and the interlocks hold the actuator at 0 */
    CHECK_EQ_INT(NODE1_DS18B20_COUNT, 7);
    CHECK_EQ_INT(NODE2_DS18B20_COUNT, 4);
    CHECK(unique_positions(NODE1_DS18B20, NODE1_DS18B20_COUNT));
    CHECK(unique_positions(NODE2_DS18B20, NODE2_DS18B20_COUNT));
    CHECK(!ds_rom_valid(NODE1_DS18B20[0].rom));
    CHECK(!strcmp(NODE1_DS18B20[0].position, "tank_hot_1.T_top")); /* the heater clamp's sensor */
    CHECK(!strcmp(NODE2_DS18B20[1].position, "meter_in_2.T_supply")); /* the Peltier gate's sensor */
    CHECK_EQ_INT(BOARD_DS18B20_RESOLUTION_BITS, 12);
    CHECK(BOARD_IWDG_TIMEOUT_MS > 1000); /* longer than the 1 Hz loop */
    return test_summary("test_board_config");
}
