# Hardware answers and bench checks (18 Nov 2026)

The values the board code uses live in **one header per node**: `config/board_config_node1.h` and `config/board_config_node2.h`, with the shared part in `config/board_config.h`. `tests/host/test_board_config.c` checks them against the spec and against each other.

Each value is tagged by where it comes from:

| Tag | Meaning |
|---|---|
| DOC | decided in the spec (`docs/uart.md`, the contract) |
| SHEET | the part's datasheet |
| CHOSEN | a free choice; any value that meets the comment works |
| BENCH | still to measure or confirm on the rig; the procedures are below |

Where an answer is unknown and safety depends on it, the default is the safe side.

## Decided

| Item | Value | Source |
|---|---|---|
| STM32 board | any Nucleo-64 (F401RE / F411RE / F446RE: same pinout); BENCH: read the board's name | DOC: "Nucleo", USART2 = ST-Link |
| ESP32 board, SDK | ESP32-DevKitC (WROOM-32), ESP-IDF v5.5.6 | DOC (handover A5, firmware README) |
| Link | 115200 8N1; STM32 USART1 PA9 TX / PA10 RX; ESP32 UART2 GPIO16 RX / GPIO17 TX | DOC (`docs/uart.md` §1) |
| DS18B20 | one 1-Wire bus per node on PB5 (D4), 4.7 kΩ pull-up to 3.3 V, 12 bit | SHEET, CHOSEN |
| I2C1 | PB8 SCL (D15), PB9 SDA (D14); INA226 at 0x40, ADXL345 at 0x53 | CHOSEN, SHEET |
| Flowmeter | YF-S201: 450 pulses/L (F = 7.5 × Q); PA0 (A0), timer external clock, 10 k / 20 k divider (5 V output) | SHEET |
| Heater PWM / pump PWM | PB4 (D5) 1 kHz / PC7 (D9) 20 kHz, low-side MOSFETs | CHOSEN |
| Peltier PWM | PB4 (D5) 20 kHz + LC filter (PWM ripple wears a Peltier) | CHOSEN |
| KSD301 status | PC817 optocoupler across the heater's + terminal: GPIO PB10 (D6) high = open = tripped, debounced 200 ms | CHOSEN |
| INA226 shunt (heater) | 75 mV / 50 A external shunt (1.5 mΩ), 30 A range; BENCH: the shunt's printed value | SHEET |
| Watchdog | IWDG 2 s | CHOSEN |

## Before powering the heater: the KSD301's current (safety)

The contract says `heater_1.P_nominal` = 300 W, and the handover says a 12 V heater. That is **25 A**.

A KSD301's contacts are typically rated **10 A** (resistive, AC). Breaking 25 A DC through it would arc and weld the contacts, and a welded thermostat no longer cuts at 60 °C.

Pick one before the first power-on:
1. **Contactor:** the KSD301 switches the coil of a relay or contactor rated for the heater's DC current (≥ 30 A DC), and the contactor's contacts carry the heater.
2. **Lower current:** a heater and supply whose current stays under the KSD301's DC rating, e.g. a 24 V supply for 12.5 A. Check the rating printed on the part.

Then test the cut before anything else (handover A7.3). Heat the KSD301 with a heat gun with the heater energised. It must open at about 60 °C and close again at about 50 °C, and `cutoff_tripped` must go true within 200 ms.

## Bench procedures (BENCH)

**DS18B20 positions.**
1. At boot the firmware runs a 1-Wire Search ROM and logs every ROM ID it finds.
2. To map them, warm one probe at a time in your hand: the ID whose reading rises is that position.
3. Copy the 8 bytes into the position's `rom` in `board_config_node{1,2}.h`.

Until a position is filled, its ROM is all zero, so it is never valid and reads "missing". The interlocks then hold its actuator at 0: no heater without `T_top`, no Peltier without `T_drive` or `T_cold`.

**Flowmeter K-factor.**
1. Run the pump at a fixed duty into a measuring jug for 60 s.
2. Count the pulses (the firmware logs them).
3. K = pulses ÷ litres collected.

Do it twice, at 0.6 and 1.0 duty. YF-S201 parts differ by ±10 % from the datasheet's 450.

**INA226.** Read the shunt's printed rating, e.g. "75 mV 50 A" = 1.5 mΩ. Then compare `P_heater` at full duty with a clamp meter's current × the supply voltage.

**KSD301 polarity.** With the heater energised and the thermostat closed, PB10 must read low. Open the thermostat with the heat gun: PB10 must read high.
