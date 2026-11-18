# STM32 ↔ ESP32 UART frames

> **Status: decided 2026-11-15, updated 2026-11-16 for contract v4 (Haffouz's hardware
> review: 4 hot-tank layers, `T_drive` = the pipe inlet probe, `P_peltier` estimated,
> optional `vib_rms` and `teg_1.V_teg`, YF-S201 range, 55/59/60 °C limits).**
> The hardware answers are in §6, the link, `Q_cold`, window and setpoint decisions in
> §7; everything below already applies them. Field order follows
> [`docs/variables.md`](variables.md) (machines in `site.json` order, variables in their
> type's order), except `bool` variables, which are bits of the `flags` byte at the
> start of the payload, the node's control `mode` byte right after it, **one flow field
> per physical sensor** (a shared sensor is sent once: see §4.1), and the values the ESP32
> computes itself (`agg: formula`: chiller `Q_drive`, `COP_used`, `Q_cold`), which are
> not in any frame. Units and scales are the contract's.
> `gateway/tests/test_uart_doc.py` decodes the example frames below with the tables
> below and checks the CRCs, the field order and the 5 s column against `site.json`, so
> the examples stay correct when the tables change.

```
sensors ─► STM32 (1 Hz read, interlocks, PWM) ─UART─► ESP32 (5 s window, sign_packet, MQTT/TLS) ─► laptop
                     ▲                                  │
                     └──────── setpoint frame ◄─────────┘  (from argonauts.<site>.<machine>.setpoint, every 10 s)
```

## 1. Link

| | |
|---|---|
| UART | **115200 baud, 8N1**, no flow control |
| STM32 pins | **USART1: PA9 = TX, PA10 = RX** (USART2 is wired to the ST-Link virtual COM port on Nucleo boards: keep it for debug logs) |
| ESP32 pins | **UART2: GPIO16 = RX, GPIO17 = TX** |
| Wiring | STM32 PA9 (TX) → ESP32 GPIO16 (RX); ESP32 GPIO17 (TX) → STM32 PA10 (RX); **common ground**. Both sides are **3.3 V**: no level shifter |
| Direction | STM32 → ESP32: **one telemetry frame per second**, pushed by the STM32 (the ESP32 never polls). ESP32 → STM32: every setpoint the controller sends (keep-alive every 10 s, §5); the STM32 answers each with an ack |
| Byte order | little-endian (both MCUs); pack fields explicitly, do not `memcpy` a C struct (padding) |

## 2. Frame

| Offset | Size | Field | Value |
|---|---|---|---|
| 0 | 2 | SOF | `A5 5A` |
| 2 | 1 | `ver` | `01` |
| 3 | 1 | `type` | `12` telemetry node 1 (v4), `13` telemetry node 2 (v4), `20` setpoint, `21` setpoint ack; `10`/`11` (v3 telemetry) are **rejected** |
| 4 | 1 | `seq` | frame counter per direction, wraps at 255 (gap = lost frame) |
| 5 | 1 | `len` | payload length N (≤ 64) |
| 6 | N | payload | §4 / §5 |
| 6+N | 2 | CRC16 | over bytes 2 .. 5+N (`ver` … end of payload), little-endian |

**CRC16** = CRC-16/CCITT-FALSE: polynomial `0x1021`, init `0xFFFF`, no reflection, no
final XOR. Check value: CRC of ASCII `123456789` = `0x29B1`. A frame with a wrong SOF,
version, length or CRC is dropped (count it); the receiver resynchronises on the next
`A5 5A`.

```c
uint16_t crc16_ccitt(const uint8_t *p, size_t n) {
    uint16_t crc = 0xFFFF;
    while (n--) {
        crc ^= (uint16_t)(*p++) << 8;
        for (int i = 0; i < 8; i++)
            crc = (crc & 0x8000) ? (uint16_t)((crc << 1) ^ 0x1021) : (uint16_t)(crc << 1);
    }
    return crc;
}
```

## 3. Encoding of values

Scaled integers, so the STM32 never formats floats:

| Unit (contract) | C type | Scale (raw → value) | Range | Missing sensor |
|---|---|---|---|---|
| `degC` | `int16` | raw / 100 | −327.68 … 327.67 °C | `0x8000` |
| `W` | `uint16` | raw / 10 | 0 … 6553.4 W | `0xFFFF` |
| `L/min` | `uint16` | raw / 1000 | 0 … 65.534 L/min | `0xFFFF` |
| `ratio` (duty) | `uint16` | raw / 10000 | 0 … 1 (raw ≤ 10000) | `0xFFFF` |
| `m/s2` | `uint16` | raw / 1000 | 0 … 65.534 m/s² | `0xFFFF` |
| `V` | `int16` | raw / 1000 | −32.767 … 32.767 V | `0x8000` |
| `bool` | bit of `flags` | 1 = `true` | | – |
| control mode | `uint8` | code (§5.2) | `0` … `2` | – |

A missing value becomes JSON `null` in the signed packet (the gateway accepts `null`).
The STM32 sends what it **measured** (and, for `duty`, what it **applied**), never a
setpoint it was asked for.

## 4. Telemetry (STM32 → ESP32, 1 Hz)

The last column is how the ESP32 turns the 5 samples of a window into the signed value
(`agg` in `site.json`, §4.3).

### Telemetry node 1 (type 0x12, v4)

| # | Field | Type | Scale | Unit | Maps to | 5 s value |
|---|---|---|---|---|---|---|
| 1 | `t_ms` | `uint32` | 1 | ms | STM32 uptime (frame time; not sent to the laptop) | – |
| 2 | `flags` | `uint8` | bit0 | bool | `heater_1.cutoff_tripped` (bit0, status bit: GPIO after the KSD301, debounced); bit1 = `tank_hot_1.leak` (drip-tray leak sensor, only if `present` bit2; any); bit2 / bit3 = mode `safe` latched by the **leak** / by **overheat** (the heartbeat's `trip`, §5.2; last frame); bits 4–7 reserved, 0 | any |
| 3 | `mode` | `uint8` | 1 | – | node control mode (§5.2), sent in the heartbeat of every machine of the node | last |
| 4 | `present` | `uint8` | bits | – | optional sensors fitted: bit0 `pump_1.vib_rms`, bit1 `teg_1.V_teg`, bit2 `tank_hot_1.leak` (bits 3–7 reserved, 0) | – |
| 5 | `P_heater` | `uint16` | 0.1 | W | `heater_1.P_heater` (**INA226** on the heater supply) | mean |
| 6 | `duty` | `uint16` | 0.0001 | ratio | `heater_1.duty` (applied; 0 while `cutoff_tripped` or at the clamp, §5) | last |
| 7 | `T_top` | `int16` | 0.01 | degC | `tank_hot_1.T_top` | mean |
| 8 | `T_upper` | `int16` | 0.01 | degC | `tank_hot_1.T_upper` | mean |
| 9 | `T_lower` | `int16` | 0.01 | degC | `tank_hot_1.T_lower` | mean |
| 10 | `T_bot` | `int16` | 0.01 | degC | `tank_hot_1.T_bot` | mean |
| 11 | `duty` | `uint16` | 0.0001 | ratio | `pump_1.duty` | last |
| 12 | `vib_rms` | `uint16` | 0.001 | m/s2 | `pump_1.vib_rms` (ADXL345, **optional**: only if `present` bit0) | mean |
| 13 | `flow` | `uint16` | 0.001 | L/min | `meter_out_1.flow`: flowmeter 1, YF-S201 (pipe_12 outlet). Also `pump_1.flow_rate` (`shared_sensor`): **not sent twice** | mean |
| 14 | `T_supply` | `int16` | 0.01 | degC | `meter_out_1.T_supply` | mean |
| 15 | `T_return` | `int16` | 0.01 | degC | `meter_out_1.T_return` | mean |
| 16 | `T_amb` | `int16` | 0.01 | degC | `ambient_1.T_amb` (the node's one DS18B20 in the air) | mean |
| 17 | `V_teg` | `int16` | 0.001 | V | `teg_1.V_teg` (TEG on the hot tank, **optional**: only if `present` bit1) | mean |

Payload 33 bytes, frame 41 bytes (≈ 4 ms at 115200 baud). Fixed layout: an optional
field is always in the frame; **`present` says whether its sensor is fitted**. Bit clear →
the ESP32 leaves the variable out of the packet (not fitted: optional, absent); bit set
and `0xFFFF`/`0x8000` → `null` (fitted, no valid sample). `pump_1.P_pump` is not in the v4
frame (optional, estimated: absent until a power sensor is fitted).

Example A (mode `1` = remote, both optional sensors fitted):

```text node1a
A5 5A 01 12 2A 21 40 E2 01 00 00 01 03 70 08 20 1C 08 15 5D 14 12 14 15 14 70 17 46 05 B0 04 08 15 1A 14 24 09 F4 02 B5 29
```
```json node1a
{"heater_1": {"P_heater": 216.0, "duty": 0.72, "cutoff_tripped": false},
 "tank_hot_1": {"T_top": 53.84, "T_upper": 52.13, "T_lower": 51.38, "T_bot": 51.41},
 "pump_1": {"duty": 0.6, "vib_rms": 1.35},
 "meter_out_1": {"flow": 1.2, "T_supply": 53.84, "T_return": 51.46},
 "ambient_1": {"T_amb": 23.4},
 "teg_1": {"V_teg": 0.756},
 "heartbeat": {"mode": "remote"}}
```

Example B (mode `2` = local_fallback, schedule heater 0.6 / pump 0.6, but the KSD301 is
open: `cutoff_tripped`, heater duty forced to 0; no ADXL345 and no TEG fitted, `present`
= 0, their fields `FF FF` / `00 80` are ignored):

```text node1b
A5 5A 01 12 2B 21 40 E2 01 00 01 02 00 00 00 00 00 7C 17 D0 16 7F 15 8C 14 70 17 FF FF B0 04 7A 17 73 16 6A 09 00 80 FD 67
```
```json node1b
{"heater_1": {"P_heater": 0.0, "duty": 0.0, "cutoff_tripped": true},
 "tank_hot_1": {"T_top": 60.12, "T_upper": 58.4, "T_lower": 55.03, "T_bot": 52.6},
 "pump_1": {"duty": 0.6},
 "meter_out_1": {"flow": 1.2, "T_supply": 60.1, "T_return": 57.47},
 "ambient_1": {"T_amb": 24.1},
 "heartbeat": {"mode": "local_fallback"}}
```

### Telemetry node 2 (type 0x13, v4)

| # | Field | Type | Scale | Unit | Maps to | 5 s value |
|---|---|---|---|---|---|---|
| 1 | `t_ms` | `uint32` | 1 | ms | STM32 uptime (frame time; not sent to the laptop) | – |
| 2 | `flags` | `uint8` | – | – | reserved (0) | – |
| 3 | `mode` | `uint8` | 1 | – | node control mode (§5.2), sent in the heartbeat of every machine of the node | last |
| 4 | `P_peltier` | `uint16` | 0.1 | W | `chiller_1.P_peltier` (**estimated** `P_nominal × duty` by default; a power sensor later = `measured` in `site.json`, same field) | mean |
| 5 | `duty` | `uint16` | 0.0001 | ratio | `chiller_1.duty` (applied; 0 while the Peltier gates hold it off, §5) | last |
| 6 | `T_cold` | `int16` | 0.01 | degC | `tank_cold_1.T_cold` | mean |
| 7 | `duty` | `uint16` | 0.0001 | ratio | `pump_2.duty` | last |
| 8 | `flow` | `uint16` | 0.001 | L/min | `meter_in_2.flow`: flowmeter 2, YF-S201 (pipe_12 inlet), a **different physical sensor** from flowmeter 1 | mean |
| 9 | `T_supply` | `int16` | 0.01 | degC | `meter_in_2.T_supply`: the pipe inlet probe. Also `chiller_1.T_drive` (`shared_sensor`): **not sent twice** | mean |
| 10 | `T_return` | `int16` | 0.01 | degC | `meter_in_2.T_return` | mean |
| 11 | `T_amb` | `int16` | 0.01 | degC | `ambient_2.T_amb` (the node's one DS18B20 in the air) | mean |

No `Q_cold` field: node 2's **ESP32** computes `chiller_1.Q_drive`, `COP_used` and
`Q_cold` at the end of each window (§4.3). No `T_drive` field: the drive temperature is
the pipe inlet probe, signed once as `meter_in_2.T_supply` (§4.1); the STM32 reads that
same probe for the Peltier gate. `pump_2.flow_rate` (no flowmeter), `pump_2.vib_rms` (no
ADXL345) and `pump_2.P_pump` have no field. Payload 22 bytes, frame 30 bytes.

Example A (mode `1` = remote, the demo plan):

```text node2a
A5 5A 01 13 2C 16 40 E2 01 00 00 01 78 00 D0 07 92 04 70 17 B0 04 00 15 1E 14 06 09 6C 97
```
```json node2a
{"chiller_1": {"P_peltier": 12.0, "duty": 0.2},
 "tank_cold_1": {"T_cold": 11.7},
 "pump_2": {"duty": 0.6},
 "meter_in_2": {"flow": 1.2, "T_supply": 53.76, "T_return": 51.5},
 "ambient_2": {"T_amb": 23.1},
 "heartbeat": {"mode": "remote"}}
```

Example B (mode `0` = boot_safe after a reset: Peltier 0, pump 0.3; the inlet is cold,
`T_drive` = 31.2 °C < 45: the Peltier gate holds it off anyway; 0.6 L/min is under the
YF-S201 range: the gateway marks this period `warming_up` from the boot_safe heartbeats):

```text node2b
A5 5A 01 13 2D 16 40 E2 01 00 00 00 00 00 00 00 30 07 B8 0B 58 02 30 0C 12 0C FC 08 2D BD
```
```json node2b
{"chiller_1": {"P_peltier": 0.0, "duty": 0.0},
 "tank_cold_1": {"T_cold": 18.4},
 "pump_2": {"duty": 0.3},
 "meter_in_2": {"flow": 0.6, "T_supply": 31.2, "T_return": 30.9},
 "ambient_2": {"T_amb": 23.0},
 "heartbeat": {"mode": "boot_safe"}}
```

**v3 frames are rejected:** types `0x10` / `0x11` (the v3 layouts: 3 hot-tank layers,
`T_drive` and `P_pump` fields, no `present`) are counted as bad frames and never
decoded, like a wrong CRC. A board with v3 firmware stays offline until flashed with v4.
Reference codec and its tests: `gateway/tests/test_uart_doc.py` (decodes and re-encodes
every example above, rejects `0x10`/`0x11`).

### 4.1 Shared sensors and flowmeters: one field per physical sensor

The rig has exactly **2 flowmeters** (YF-S201), one at each end of `pipe_12`, and the
pipe inlet probe on node 2 doubles as the chiller's drive temperature:

| Sensor | Frame field | Signed once as | Also fills (`site.json` `shared_sensor`) |
|---|---|---|---|
| Flowmeter 1, site1 outlet (pump_1 drives pipe_12) | node 1 `flow` | `meter_out_1.flow` | `pump_1.flow_rate`: the gateway copies `meter_out_1`'s signed readings into pump_1's record and lists them under `"shared"` |
| Flowmeter 2, site2 inlet | node 2 `flow` | `meter_in_2.flow` | nothing (`pump_2.flow_rate` stays `null`); also the input of `chiller_1.Q_drive` (§4.3) |
| Pipe inlet probe, site2 | node 2 `T_supply` | `meter_in_2.T_supply` | `chiller_1.T_drive` (same board): the STM32 of node 2 also uses it for the Peltier interlock (§5) |

**Range:** a YF-S201 measures from **1.0 L/min** (`site.json` `flow_range_min` of each
pipe meter). Below it (0 included: no pulses cannot be told from a slow flow) the
reading is still signed and accepted, but the gateway flags it `below_range` on the
verified feed, and a settlement period with any such reading is **`unmetered`**: not a
mismatch, never anchored (`docs/dashboard-api.md` §7). Pump duties below 0.5 (`flow_max`
2 L/min) give unmetered periods, `duty_boot_safe` 0.3 included.

The ESP32 publishes the flow **only** in `meter_out_1` (and the inlet temperature only
in `meter_in_2`); a `pump_1` packet that carries `flow_rate`, or a `chiller_1` packet
that carries `T_drive`, is rejected (`bad_values`), so one sensor never appears as two
independent signed measurements. The two pipe meters must be two different sensors: settlement
compares them, and the config check refuses a `shared_sensor` on a pipe meter. When
pump_1 gets its own flowmeter later, delete its `shared_sensor` line in `site.json`,
add a field to the frame, and publish `pump_1.flow_rate`: no gateway code change.

### 4.2 What the ESP32 does with the frames

1. Check SOF, `ver`, `len`, CRC; drop bad frames (keep counters: bad CRC, `seq` gaps).
2. Collect the frames of a **5 s window** (STM32 1 frame/s, ESP32 one packet per machine
   per 5 s).
3. At the end of the window, per machine, build `values` in the order of the tables,
   per variable as in the **5 s value** column (§4.3). Each frame field goes to the
   machine it maps to; a shared flowmeter value goes only to the pipe meter
   (`meter_out_1`), never also to `pump_1`. Format e.g. `%.2f` °C, `%.1f` W, `%.3f`
   L/min, `%.4f` duty.
4. Node 2 only: compute `chiller_1.Q_drive`, `COP_used`, `Q_cold` from the
   `meter_in_2` values **just built for this window** (§4.3).
5. `sign_packet(machine, ts_ms, values, …)` with `ts_ms` = the ESP32's SNTP Unix time at
   the end of the window (the STM32 `t_ms` is only used to order and gap-check frames).
6. Publish `argonauts/<site>/<machine>/telemetry` per machine, and the heartbeat
   `{"mode": "<mode of the last valid frame>"}` per machine (§5.2).
7. No valid frame for 3 s: stop publishing telemetry **and** heartbeats for this node's
   machines, so the gateway shows them offline (15 s) instead of stale values.

### 4.3 5 s window, per variable (decided)

| 5 s value | Rule | Variables |
|---|---|---|
| `mean` | mean of the valid samples of the window | every temperature (`T_*`), power (`P_heater`, `P_peltier`, `P_pump`), flow (`flow`), `vib_rms` and `V_teg` |
| `last` | last valid sample | every `duty` (the duty in force at the end of the window); the control `mode` (heartbeat) |
| `any` | `true` if `true` at **any** sample | `cutoff_tripped` (a trip seen once in 5 s is reported) |
| `formula` | computed by node 2's ESP32 at the end of the window, from the values it signs in that window | `chiller_1.Q_drive`, `COP_used`, `Q_cold` |

No valid sample of a variable in the window (all `0x8000`/`0xFFFF`, or no frame) → `null`.
The per-variable list is `docs/variables.md` (column "5 s value") and `site.json`
(`agg`); the reference code is `security/argosec/window.py`.

**`Q_cold` (node 2's ESP32, every window):**

```
Q_drive  = meter_in_2.flow / 60 * rho * c_p * (meter_in_2.T_supply - meter_in_2.T_return)   [W]
COP_used = COP_nominal                (the value configured on the ESP32 when it computed this window)
Q_cold   = COP_used * Q_drive         [W]
```

`rho` (1.0 kg/L) and `c_p` (4186 J/(kg·K)) are `meter_in_2`'s parameters. The inputs
are the `meter_in_2` window values the ESP32 signs in the same window, so anyone can
recompute `Q_drive` and `Q_cold` from the two signed packets. With node 2's example A
above: `Q_drive = 1.2/60 · 1.0 · 4186 · (53.76 − 51.5) = 189.2 W`, `Q_cold = 0.7 · 189.2 =
132.4 W`, signed as
`{"P_peltier":12.0,"duty":0.2,"Q_drive":189.2,"COP_used":0.7,"Q_cold":132.4}`.
`Q_cold` is the **emulated absorption chiller** (software COP law), not the Peltier's
real cooling: in the same window the Peltier draws `P_peltier` = 12 W and really
removes only a few watts from the cold tank. Never read one as producing the other.
A `null` meter value gives `null` `Q_drive`/`Q_cold`. When the RLS (later) refines the
COP, `COP_nominal` is updated in `site.json` and on the ESP32: new windows carry the new
`COP_used`; past signed values are never rewritten.

## 5. Setpoint (ESP32 → STM32) and ack (STM32 → ESP32)

The **planner** (Haffouz's MPC or fixed schedule, NATS user `planner`) **decides every
5 min** and publishes `argonauts.<site>.<machine>.setpoint_request`. The **setpoint
keeper** (`python -m argogw.keeper`, NATS user `controller`, the only one allowed to
publish setpoints) validates it against `site.json` and **republishes the current
setpoint of every actuator every 10 s** as a keep-alive on
`argonauts.<site>.<machine>.setpoint`, for at most 15 min after the last request
(`site.json` → `control`; payloads: `docs/dashboard-api.md` §10). Each ESP32 may
subscribe only to its own machines' setpoints. The ESP32 turns each valid setpoint into:

### Setpoint (type 0x20)

| # | Field | Type | Scale | Unit | Maps to |
|---|---|---|---|---|---|
| 1 | `setpoint_id` | `uint16` | 1 | – | echoed in the ack |
| 2 | `machine_idx` | `uint8` | 1 | – | index in the node's machine list (§5.1) |
| 3 | `var` | `uint8` | 1 | – | `0x01` = `duty` (only one for now) |
| 4 | `value` | `uint16` | 0.0001 | ratio | requested duty 0 … 1 |
| 5 | `ttl_s` | `uint16` | 1 | s | setpoint timeout: always `site.json` `control.setpoint_timeout_s` = **60** (§5.2) |

Example (pump of node 1 → 0.75; a keep-alive is the same frame with the current value):

```text setpoint
A5 5A 01 20 05 08 07 00 02 01 4C 1D 3C 00 14 40
```
```json setpoint
{"setpoint_id": 7, "machine_idx": 2, "var": 1, "value": 0.75, "ttl_s": 60}
```

### Setpoint ack (type 0x21)

| # | Field | Type | Scale | Unit | Maps to |
|---|---|---|---|---|---|
| 1 | `setpoint_id` | `uint16` | 1 | – | the setpoint answered |
| 2 | `status` | `uint8` | 1 | – | `0` applied, `1` clipped, `2` refused by an interlock (e.g. heater while `cutoff_tripped`), `3` unknown machine/var |
| 3 | `applied` | `uint16` | 0.0001 | ratio | duty actually applied |

```text ack
A5 5A 01 21 2C 05 07 00 01 70 17 1D 8A
```
```json ack
{"setpoint_id": 7, "status": 1, "applied": 0.6}
```

The STM32 **always** clips (`duty` to 0..1 and to its own limits) and keeps the
interlocks: a setpoint is a request, not a command. Hot side, three limits in a row
(`site.json`, checked `T_max_mpc < T_clamp < T_max`):

| Limit | Value | Who | What |
|---|---|---|---|
| `control.T_max_mpc` | **55 °C** | the MPC (planner) | hard bound on `tank_hot_1.T_top` in its plan; never reaches the STM32 |
| `heater_1.T_clamp` | **59 °C** | STM32 firmware | heater duty forced to 0 when `T_top ≥ 59`, released at 57 (2 K hysteresis) |
| `heater_1.T_max` | **60 °C** | KSD301 thermostat | opens by itself, cuts the heater power (hard interlock), closes at 50 °C |

Cold side: **the Peltier duty is forced to 0 while `T_drive < T_drive_min` (45 °C)**,
`T_drive` being node 2's pipe inlet probe (`meter_in_2.T_supply`, same board), released
at `T_drive_min + 1` (46 °C); also at `T_min` (5 °C) of the cold tank. On the rig as
built (`ctl_config_node2`): also while the drive flow `meter_in_2.flow` is below
`flow_range_min` (1.0 L/min), and the Peltier is on a **relay**: a duty ≥ 0.5 closes it
(applied duty 1.0, 17 W), below it stays open (0).

**Safety trip (node 1, mode `safe`):** the drip-tray leak sensor reads wet, or `T_top`
reads above `control.T_safe_trip` (55 °C, a missing reading never trips): the STM32
latches mode `safe` (code 3), every actuator of the node at 0, every setpoint answered
with status 2 (timer untouched), until an explicit reset (`ctl_reset`: button / power
cycle → `boot_safe`). The reason goes in `flags` bit2 (leak) / bit3 (overheat) and the
ESP32 puts it in the heartbeat: `{"mode": "safe", "trip": "leak"}`.

**Firmware summary (STM32, v4):**

| Rule | Cut | Release | Source |
|---|---|---|---|
| Heater clamp on `tank_hot_1.T_top` | ≥ **59 °C** (`T_clamp`) | ≤ **57 °C** | `heater_1` params |
| Heater while `cutoff_tripped` (KSD301 open, ≥ 60 °C) | duty 0 | contact closed again (≈ 50 °C) | `heater_1.T_max` |
| Peltier gate on `T_drive` = `meter_in_2.T_supply` | < **45 °C** (`T_drive_min`) | ≥ **46 °C** | `chiller_1` params |
| Peltier gate on `tank_cold_1.T_cold` | ≤ **5 °C** (`T_min`) | ≥ **6 °C** | `tank_cold_1` params |
| Peltier gate on the drive flow `meter_in_2.flow` (rig as built) | < **1.0 L/min** (`flow_range_min`) | ≥ **1.0 L/min** | `meter_in_2` params |
| Mode `safe` (node 1): leak sensor wet, or `T_top` > **55 °C** (`T_safe_trip`) | every actuator 0, latched | explicit reset only | `control.T_safe_trip`, `tank_hot_1.leak` |

| Mode | Heater | Pumps | Peltier |
|---|---|---|---|
| `boot_safe` (`duty_boot_safe`) | 0 | 0.3 | 0 |
| `local_fallback` (fixed schedule) | 0.6 | 0.6 | 0.25 |

Interlocks apply in every mode, after the mode's duty. Pumps at 0.6 run pipe_12 at
1.2 L/min, inside the YF-S201 range (≥ 1.0 L/min): fallback periods are metered (§4.1).
`boot_safe` pumps (0.3 = 0.6 L/min) are below it: those periods are `warming_up`.

The **KSD301 60 °C
thermostat is a hard interlock in series with the heater power**: it cuts the heater by
itself, with no software. The STM32 GPIO that reads the
line after it (`cutoff_tripped`, debounced a few ms) is a **status bit for logging and
alerts**; no firmware, gateway or controller logic may rely on it to enforce the
cutoff. In addition (never instead), **while `cutoff_tripped` the STM32 forces the
heater duty to 0 whatever the setpoint or mode**, so the heater does not restart at full
duty when the thermostat closes again. The setpoint path is not signed yet (only NATS
permissions protect it); the STM32 clipping is what keeps the rig safe.

### 5.1 `machine_idx`

| idx | node 1 | node 2 | actuator |
|---|---|---|---|
| 0 | `heater_1` | `chiller_1` | duty |
| 1 | `tank_hot_1` | `tank_cold_1` | – |
| 2 | `pump_1` | `pump_2` | duty |
| 3 | `meter_out_1` | `meter_in_2` | – |
| 4 | `ambient_1` | `ambient_2` | – |
| 5 | `teg_1` | – | – |

### 5.2 Control mode (STM32)

| Code | `mode` | When | Actuators |
|---|---|---|---|
| `0` | `boot_safe` | after power-on / reset, until the first valid setpoint | each at its `duty_boot_safe` (`site.json`): **heater 0, pumps 0.3, Peltier 0** |
| `1` | `remote` | a valid setpoint arrived less than 60 s ago | the controller's setpoints (an actuator without one yet keeps its boot-safe duty) |
| `2` | `local_fallback` | no valid setpoint for **60 s** (`ttl_s`) | the STM32's **local fixed schedule** (in its firmware; not all-off): **heater 0.6, pumps 0.6, Peltier 0.25** |
| `3` | `safe` | node 1: leak sensor wet or `T_top` > `control.T_safe_trip` (55 °C); latched until an explicit reset | **every actuator 0** (heater, pump); setpoints refused (ack status 2); the reason in `flags` bits 2–3 and the heartbeat `trip` |

* The 60 s timer restarts on every valid setpoint frame of the node; the keep-alive
  (every 10 s) means 6 lost setpoints in a row before the fallback. The next valid
  setpoint switches `local_fallback` back to `remote`. Only a reset returns to
  `boot_safe`; it is also the only way out of `safe`.
* A frame's `ttl_s` may shorten the timeout, never lengthen it (`control.c`): the jury demo
  runs the keeper with `--ttl-s 30` (dev mode only) so a cut board falls back after 30 s;
  the contract keeps `setpoint_timeout_s` 60.
* Interlocks win in every mode: `cutoff_tripped` → heater duty 0; heater 0 from
  `T_clamp` (59 °C); Peltier 0 while `T_drive < T_drive_min` (45 °C); and the KSD301 cuts
  the heater by itself at 60 °C.
* The mode is byte 3 of every telemetry frame; the ESP32 puts the mode of the last
  valid frame in every heartbeat of the node's machines (`{"mode": "remote"}`); the
  gateway shows it in `<machine>.status` (`docs/dashboard-api.md` §4). The twin
  (site3) has no STM32 and sends no mode.

## 6. Hardware answers (Haffouz, applied)

| Question | Answer |
|---|---|
| `P_pump` | No power sensor on the pumps for now: `P_pump` is **optional, estimated** (`P_nominal × duty`, or `0xFFFF` → `null`), never blocking. Cheap upgrade later: INA219/INA226 current sensor on the pump driver line (current × known supply voltage); then set its kind to `measured` in `site.json`. |
| `T_amb` | Exactly **one DS18B20 per node** (per site, not per machine): `ambient_N.T_amb`, required. It feeds the tank loss term `UA_loss·(T − T_amb)` and the RLS estimate of `UA_loss`. |
| `cutoff_tripped` | GPIO on the line after the KSD301, debounced in firmware (a few ms). A digital **status** bit (kind `status`), not a measurement; logging/alerts only. The KSD301 alone enforces the cutoff. |
| Flowmeters | Exactly **2** YF-S201, one per end of `pipe_12` (§4.1). `pump_1.flow_rate` = flowmeter 1 (`shared_sensor`), `pump_2.flow_rate` none (optional, `null`). Range from 1.0 L/min (`flow_range_min`): below it, `below_range` and `unmetered` settlement periods. |
| Hot tank | **4 DS18B20 layers**: `T_top`, `T_upper`, `T_lower`, `T_bot` (contract v4). Volume 2 L to measure (`to_measure`). |
| `T_drive` | No separate probe: node 2's pipe inlet probe, `meter_in_2.T_supply` (`shared_sensor` of `chiller_1`, same board). The STM32 uses it for the Peltier interlock. |
| `P_heater` | **INA226** on the heater supply: measured. |
| `P_peltier` | No sensor by default: **estimated** `P_nominal × duty` by the STM32. With an INA226 later, `variable_overrides: {"P_peltier": {"kind": "measured"}}` in `site.json`, same frame field. |
| Cold tank | A small insulated container on the cold loop: `volume_m3` 0.001 (design, `to_measure`). |
| Optional sensors | ADXL345 on pump_1 → `pump_1.vib_rms` (m/s²); TEG on the hot tank → `teg_1.V_teg` (V). Both optional, logged only: nothing depends on them. |
| Limits | MPC 55 °C (`control.T_max_mpc`), STM32 clamp 59 °C (`T_clamp`), KSD301 60 °C (`T_max`); `cutoff_tripped` = the KSD301 contact (§5). |

## 7. Decided (2026-11-15, decided by Mayssam, Haffouz to confirm on hardware)

| # | Question | Decision |
|---|---|---|
| 1 | Link | **115200 baud, 8N1**, the STM32 pushes **one frame per second** (no polling). STM32 **USART1 (PA9 TX, PA10 RX)**, because USART2 goes to the ST-Link on Nucleo boards; ESP32 **UART2 (GPIO16 RX, GPIO17 TX)**. Common ground, 3.3 V both sides, no level shifter (§1). |
| 2 | Who computes `Q_cold` | **Node 2's ESP32**, every 5 s window: `Q_cold = COP_nominal × Q_drive`, `Q_drive = ṁ·c_p·(T_supply − T_return)` from `meter_in_2` (same board). Signed in the body, kind `estimated`, with the COP used (`COP_used`). The RLS (later) refines the COP; it never rewrites past signed values (§4.3). |
| 3 | 5 s window | **mean** for temperatures, powers and flows; **last** for duty; `cutoff_tripped` = **true if true at any sample**. Per variable: §4 tables, §4.3, `docs/variables.md`. |
| 4 | Setpoints | Controller republishes the current setpoint **every 10 s** (keep-alive; decisions still every 5 min). STM32 timeout **60 s** → **local fixed schedule** (not all-off). Mode `remote` / `local_fallback` / `boot_safe` in the frame and the heartbeat. Boot-safe before any setpoint: **heater 0, pumps 0.3, Peltier 0**. `cutoff_tripped` forces heater duty 0 whatever the setpoint (§5, §5.2). |

To check on the hardware (Haffouz): the pins on the actual boards, the local fixed
schedule itself (§5.2), and that 115200 baud is clean over the wire length used.
