# ARGONAUTS node firmware (STM32 + ESP32)

Owner: Youssef El Mhamdi (branch `youssef/firmware`). Specification, not to be contradicted:
`docs/uart.md` (contract v4: telemetry frames `0x12` / `0x13`), `docs/variables.md`,
`contract/site.example.json`, `contract/README.md` §4 (signed envelope). Reference behaviour:
the simulated boards `security/tools/sim_nodes.py` and `security/tools/rig_model.py` (`Stm32`).

```
sensors ─► STM32 (1 Hz read, interlocks, PWM) ─UART 115200─► ESP32 (5 s window, sign_packet, MQTT/TLS) ─► laptop
                     ▲                                          │
                     └──────────── setpoint frame (0x20) ◄──────┘  ack (0x21)
```

## Status

| Part | Where | Status |
|---|---|---|
| Frame codec (both MCUs): CRC16, explicit little-endian packing, scaled values and missing markers, streaming decoder with resync and counters, v3 types rejected | `common/uart_proto/` | **Done, host-tested** |
| ESP32 5 s window: mean / last / any, null vs absent (`present`), values JSON per machine in contract order, `Q_drive` / `COP_used` / `Q_cold` (node 2), heartbeat mode | `esp32/node/main/window.c` | **Done, host-tested**, checked against `security/argosec/window.py` |
| STM32 control: `boot_safe` → `remote` → `local_fallback`, setpoint handling and ack statuses, interlocks (heater 59/57 °C clamp and `cutoff_tripped`, Peltier 45/46 °C and 5/6 °C gates), missing interlock sensor → actuator 0 | `stm32/node/app/control.c` | **Done, host-tested** |
| STM32 application core: measurements → control step → telemetry frame (applied duties, missing markers, `present` bits, estimated `P_peltier`); setpoint frames → acks; one STM32 → ESP32 seq counter | `stm32/node/app/node_app.c` | **Done, host-tested**: reproduces the 4 telemetry frames and the ack of `docs/uart.md` byte for byte from the doc's sensor values |
| STM32 sensor arithmetic: DS18B20 CRC-8 / scratchpad decoding (rejects bad CRC, an absent device, a bus held low, the 85.0 °C power-on value), YF-S201 pulses → L/min (K-factor from the config), INA226 calibration / power / bus voltage, KSD301 GPIO debounce | `stm32/node/app/sensors.c` | **Done, host-tested** |
| ESP32 decisions: kid → site / machines / actuators; the keeper's setpoint JSON → validated → frame `0x20` (ttl_s 60); publish gate (nothing before SNTP, nothing 3 s after the last valid frame); topics | `esp32/node/main/node_logic.c` | **Done, host-tested**: the doc's setpoint frame from the keeper's JSON byte for byte, 18 invalid setpoints refused |
| ESP32 signing component | `esp32/sign_packet/` (Mayssam, used unchanged) | Host-tested by Mayssam. **`esp32/sign_check/`**: the first ESP-IDF build (**OK, ESP-IDF v5.5.6, 0 warnings**) and the vectors on a real board (**pending: needs an ESP32 on USB**) |
| STM32 board code (HAL: 1-Wire bit timing, I2C, timer capture, GPIO, PWM, IWDG, USART1 DMA) | `stm32/node/` | To do: **needs the hardware answers** (board, pins, ROM IDs, K-factor, shunt) |
| ESP32 node application (ESP-IDF glue: WiFi STA with reconnect, SNTP, MQTT over TLS with the CA from NVS, UART2 driver into the decoder, 5 s window on the wall clock, sign + publish telemetry QoS 1 and heartbeats, setpoint subscription → frame `0x20`, NVS settings) | `esp32/node/` | **Builds** (ESP-IDF v5.5.6, target `esp32`, 0 warnings, 1.01 MB in the 1.5 MB factory partition). **Not yet run on a board** (needs an ESP32 and a USB-serial adapter) |
| Bring-up stand-in for the STM32: the stack's simulator sends real v4 frames to the ESP32 over a USB-serial adapter and answers its setpoints | `tools/fake_stm32.py` | **Done, host-tested** (`check_fake_stm32.py`) |
| Twin node (ESP32-S3) | `esp32/twin/` | Phase 4, optional |

The portable parts (`uart_proto`, `window`, `node_logic`, `control`, `node_app`, `sensors`)
have no HAL and no malloc; the board code only moves bytes and calls them.

## Safety rules implemented in `control.c` (docs/uart.md §5)

- The **KSD301** (60 °C) cuts the heater in hardware. The GPIO after it (`cutoff_tripped`) is a status
  bit; in addition, never instead, the heater duty is held at 0 while it reads tripped, and a heater
  setpoint gets ack status 2.
- Heater duty 0 from `T_top` ≥ 59 °C (`T_clamp`), released at ≤ 57 °C. Peltier duty 0 while
  `T_drive` < 45 °C (`T_drive_min`; `T_drive` = the pipe inlet probe `meter_in_2.T_supply`) or
  `T_cold` ≤ 5 °C, released at ≥ 46 °C and ≥ 6 °C.
- **A sensor an interlock needs that reads "missing" holds that actuator at 0** (heater without
  `T_top`; Peltier without `T_drive` or `T_cold`) until a valid reading releases it.
- A setpoint frame's `ttl_s` can shorten the 60 s timeout, never lengthen it (capped at
  `control.setpoint_timeout_s`; the simulated STM32 in `rig_model.py` does the same).
- Every duty is clipped to 0..1 and to the node's limit; a setpoint is a request. Modes:
  `boot_safe` heater 0 / Peltier 0 / pumps 0.3; `local_fallback` (60 s without a valid setpoint)
  a local thermostat on the interlock sensors: heater 1.0 at `T_top` ≤ 50 °C, 0 from 53 °C; Peltier
  0.5 from `T_cold` ≥ 12 °C, 0 at 10 °C; pumps 0.6. It replaces the fixed placeholder (heater 0.6 /
  Peltier 0.25): `docs/runs/2026-11-18/fallback-study.md` shows the fixed heater running the tank at
  57–59 °C on the clamp, or under the Peltier gate, once the rig's losses differ from the model. The
  next valid setpoint returns to `remote`; only a reset returns to `boot_safe`.

## Host tests (PC, no board)

```sh
# Linux / macOS / WSL (gcc or clang):
sh firmware/tests/host/build.sh

# Windows, Git Bash, with zig as the C compiler (pip install ziglang) and a venv that has the
# stack installed (pip install -e "./security[tools]" -e ./gateway):
CC="python -m ziglang cc" PY=python sh firmware/tests/host/build.sh
```

| Test | Checks |
|---|---|
| `test_uart` | CRC check value `0x29B1`; the 6 example frames of `docs/uart.md` (node 1 A/B, node 2 A/B, setpoint, ack) decode field by field and **re-encode byte for byte**; a corrupted byte, garbage, a truncated frame hiding a whole frame, v3 types (even with a correct CRC), an unknown type, a wrong length and a wrong version are dropped and counted, and the decoder resynchronises; seq gaps across the 255 wrap; value conversions saturate and use the missing markers |
| `test_window` | the doc examples as a window; the `Q_cold` worked example (189.2 W, 0.7, 132.4 W); null vs absent; mean / last / any over several frames; every field at its widest still fits (91 of 192 bytes); built again with a tiny `WIN_JSON_MAX`: an object that does not fit is counted (`dropped`), never published truncated |
| `test_control` | the mode sequence with a fake clock (including the uptime wrap); cutoff forces the heater to 0 in every mode; clipping and the 4 ack statuses; the clamp and gate hysteresis step by step; missing sensors |
| `test_stm32_app` | `node_app` turns the doc's sensor values into the doc's 4 telemetry frames and answers the doc's setpoint with the doc's ack, byte for byte; a sensor not answering is the missing marker, never 0; DS18B20 CRC-8 (Maxim AN27 vector) and scratchpad rejections; flowmeter; INA226; debounce |
| `test_esp32_app` | node map; the keeper's setpoint JSON (as `gateway/argogw/keeper.py` publishes it) to frame `0x20`, the doc's setpoint frame byte for byte; 18 invalid setpoints refused (wrong machine, not an actuator, other node, var, value range / type / null, mirror_of, version, id, malformed JSON); publish gate; topics |
| `check_window.py` | `window.c` against `security/argosec/window.py` on 600 random windows (both nodes, missing sensors, optional sensors fitted or not): same machines, same variables in contract order, nulls, values within half a printed digit; `Q_drive` / `Q_cold` recomputed from the signed `meter_in_2` values |
| `check_fake_stm32.py` | `tools/fake_stm32.py`: its setpoint parser and ack builder reproduce the doc frames, survive noise, split reads and bad CRCs; 10 simulated minutes per node through `host_window` (= `window.c`): every frame decodes with the gateway's reference decoder, every signed object passes the gateway's `check_values`, and the values match the simulator's own window to frame resolution (≤ 0.01 K, ≤ 0.1 W, `Q_*` ≤ 2 W); the setpoint loop (boot_safe → remote → local_fallback at 60 s, status 3 leaves the timer alone, a frame `ttl_s` of 20 s is honoured) |
| `gen_uart_vectors.py --check` | `tests/host/uart_vectors.h` is up to date with `docs/uart.md` (it is generated from the doc with the gateway's reference codec, `gateway/tests/test_uart_doc.py`) |

Last run (17 Nov 2026, Windows, zig 0.17.1 cc): all pass (`test_uart` 72 checks, `test_window`
41 + 6 (small buffer), `test_control` 60, `test_stm32_app` 56, `test_esp32_app` 56, `check_window`
600 windows / 1800 frames, 0 mismatches, `check_fake_stm32` all 4 sections). Reviewed independently on gcc 13 (WSL) at -O0 / -Og /
-Os / -O2 and under AddressSanitizer + UBSan, with 300 000 fuzzed setpoint messages.

### The signing component's own host tests on Windows (brief test 5)

```sh
# libsodium 1.0.20 for MinGW from download.libsodium.org (check its .minisig with the libsodium key)
CC="python -m ziglang cc -target x86_64-windows-gnu" SODIUM_DIR=/path/to/libsodium-win64   OUT=$TMP/host_sign.exe OUT_VECTORS=$TMP/host_vectors.exe sh firmware/esp32/sign_packet/host_test/build.sh
$TMP/host_vectors.exe                                     # 11/11 vectors match the Python reference
ARGO_HOST_SIGN=$TMP/host_sign.exe ARGO_HOST_VECTORS=$TMP/host_vectors.exe   python -m pytest security/tests/test_sign_vectors.py security/tests/test_esp32_host.py
```

Last run (17 Nov 2026, Windows, zig 0.17.1, libsodium 1.0.20 mingw, minisign signature verified):
11/11 vectors, 17 passed.

## Secrets

No private key, WiFi or MQTT password, `.env` or `*.nvs.csv` in git, ever. The signing key is
provisioned into the ESP32's NVS with `python security/keytool.py nvs <kid>`
(`esp32/sign_packet/README.md` §4); WiFi, MQTT and CA settings go in the same NVS image
(namespace `net`, `esp32/node/tools/make_net_nvs_csv.py`, output in the gitignored
`security/keys/`), never compiled in.

## Hardware: still to confirm (Youssef / Haffouz)

STM32 board and toolchain; pin map per node (DS18B20 buses, INA226 I2C bus and address, flowmeter
input, KSD301 GPIO and polarity, PWM pins and frequency); DS18B20 ROM ID per position; YF-S201
K-factor (pulses per litre); INA226 shunt and supply voltage; ESP32 board model (the node is built
for a plain `esp32`, 2 MB flash or more) and its UART2 pins (GPIO16 RX / GPIO17 TX assumed). They will go in one config header per node (`board_config_node1.h`,
`board_config_node2.h`), nowhere else.
