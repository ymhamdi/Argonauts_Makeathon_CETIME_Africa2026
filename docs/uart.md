# STM32 ↔ ESP32 UART frames (PROPOSAL: to confirm with Haffouz)

> **Status: proposal, to confirm with Haffouz.** Nothing in the trust layer depends on
> it yet: the ESP32 can build its signed packets from any frame format. It is written so
> that the STM32 and ESP32 firmware can start from the same page. Field order follows
> [`docs/variables.md`](variables.md) (machines in `site.json` order, variables in their
> type's order), except `bool` variables, which are bits of the `flags` byte at the
> start of the payload; units and scales are the contract's.
> `gateway/tests/test_uart_doc.py` decodes the example frames below with the tables
> below and checks the CRCs, so the examples stay correct when the tables change.

```
sensors ─► STM32 (1 Hz read, interlocks, PWM) ─UART─► ESP32 (5 s window, sign_packet, MQTT/TLS) ─► laptop
                     ▲                                  │
                     └──────── setpoint frame ◄─────────┘  (from argonauts.<site>.<machine>.setpoint)
```

## 1. Link

| | |
|---|---|
| UART | 115200 baud, 8N1, no flow control, 3.3 V levels. Pins: *to confirm* |
| Direction | STM32 → ESP32: one telemetry frame per second. ESP32 → STM32: setpoint frames when the controller sends one; STM32 answers each with an ack |
| Byte order | little-endian (both MCUs); pack fields explicitly, do not `memcpy` a C struct (padding) |

## 2. Frame

| Offset | Size | Field | Value |
|---|---|---|---|
| 0 | 2 | SOF | `A5 5A` |
| 2 | 1 | `ver` | `01` |
| 3 | 1 | `type` | `10` telemetry node 1, `11` telemetry node 2, `20` setpoint, `21` setpoint ack |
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
| `bool` | bit of `flags` | 1 = `true` | | – |

A missing value becomes JSON `null` in the signed packet (the gateway accepts `null`).
The STM32 sends what it **measured** (and, for `duty`, what it **commanded**), never a
setpoint it was asked for.

## 4. Telemetry (STM32 → ESP32, 1 Hz)

### Telemetry node 1 (type 0x10)

| # | Field | Type | Scale | Unit | Maps to |
|---|---|---|---|---|---|
| 1 | `t_ms` | `uint32` | 1 | ms | STM32 uptime (frame time; not sent to the laptop) |
| 2 | `flags` | `uint8` | bit0 | bool | `heater_1.cutoff_tripped` (bits 1–7 reserved, 0) |
| 3 | `P_heater` | `uint16` | 0.1 | W | `heater_1.P_heater` |
| 4 | `duty` | `uint16` | 0.0001 | ratio | `heater_1.duty` |
| 5 | `T_top` | `int16` | 0.01 | degC | `tank_hot_1.T_top` |
| 6 | `T_mid` | `int16` | 0.01 | degC | `tank_hot_1.T_mid` |
| 7 | `T_bot` | `int16` | 0.01 | degC | `tank_hot_1.T_bot` |
| 8 | `flow_rate` | `uint16` | 0.001 | L/min | `pump_1.flow_rate` |
| 9 | `P_pump` | `uint16` | 0.1 | W | `pump_1.P_pump` |
| 10 | `duty` | `uint16` | 0.0001 | ratio | `pump_1.duty` |
| 11 | `flow` | `uint16` | 0.001 | L/min | `meter_out_1.flow` |
| 12 | `T_supply` | `int16` | 0.01 | degC | `meter_out_1.T_supply` |
| 13 | `T_return` | `int16` | 0.01 | degC | `meter_out_1.T_return` |
| 14 | `T_amb` | `int16` | 0.01 | degC | `ambient_1.T_amb` |

Payload 29 bytes, frame 37 bytes (≈ 3.2 ms at 115200 baud). Example:

```text node1
A5 5A 01 10 2A 1D 40 E2 01 00 00 C7 0B 34 21 22 15 EC 13 B6 12 B0 04 37 00 70 17 B0 04 5E 15 62 11 24 09 9E F0
```
```json node1
{"heater_1": {"P_heater": 301.5, "duty": 0.85, "cutoff_tripped": false},
 "tank_hot_1": {"T_top": 54.1, "T_mid": 51.0, "T_bot": 47.9},
 "pump_1": {"flow_rate": 1.2, "P_pump": 5.5, "duty": 0.6},
 "meter_out_1": {"flow": 1.2, "T_supply": 54.7, "T_return": 44.5},
 "ambient_1": {"T_amb": 23.4}}
```

### Telemetry node 2 (type 0x11)

| # | Field | Type | Scale | Unit | Maps to |
|---|---|---|---|---|---|
| 1 | `t_ms` | `uint32` | 1 | ms | STM32 uptime (frame time; not sent to the laptop) |
| 2 | `flags` | `uint8` | – | – | reserved (0) |
| 3 | `T_drive` | `int16` | 0.01 | degC | `chiller_1.T_drive` |
| 4 | `P_peltier` | `uint16` | 0.1 | W | `chiller_1.P_peltier` |
| 5 | `duty` | `uint16` | 0.0001 | ratio | `chiller_1.duty` |
| 6 | `Q_cold` | `uint16` | 0.1 | W | `chiller_1.Q_cold` (**estimated** on the STM32: `COP_nominal * P_peltier`) |
| 7 | `T_cold` | `int16` | 0.01 | degC | `tank_cold_1.T_cold` |
| 8 | `flow_rate` | `uint16` | 0.001 | L/min | `pump_2.flow_rate` |
| 9 | `P_pump` | `uint16` | 0.1 | W | `pump_2.P_pump` |
| 10 | `duty` | `uint16` | 0.0001 | ratio | `pump_2.duty` |
| 11 | `flow` | `uint16` | 0.001 | L/min | `meter_in_2.flow` |
| 12 | `T_supply` | `int16` | 0.01 | degC | `meter_in_2.T_supply` |
| 13 | `T_return` | `int16` | 0.01 | degC | `meter_in_2.T_return` |
| 14 | `T_amb` | `int16` | 0.01 | degC | `ambient_2.T_amb` |

Payload 29 bytes, frame 37 bytes. Example:

```text node2
A5 5A 01 11 2B 1D 40 E2 01 00 00 B4 14 40 02 80 25 93 01 E8 03 B0 04 37 00 70 17 B0 04 2C 15 62 11 06 09 6F 1F
```
```json node2
{"chiller_1": {"T_drive": 53.0, "P_peltier": 57.6, "duty": 0.96, "Q_cold": 40.3},
 "tank_cold_1": {"T_cold": 10.0},
 "pump_2": {"flow_rate": 1.2, "P_pump": 5.5, "duty": 0.6},
 "meter_in_2": {"flow": 1.2, "T_supply": 54.2, "T_return": 44.5},
 "ambient_2": {"T_amb": 23.1}}
```

### What the ESP32 does with them

1. Check SOF, `ver`, `len`, CRC; drop bad frames (keep counters: bad CRC, `seq` gaps).
2. Collect the frames of a **5 s window** (B2: STM32 1 Hz, ESP32 one packet per 5 s).
3. At the end of the window, per machine, build `values` in the order of the tables:
   numbers = **mean** of the valid samples (`null` if none), `duty` = mean,
   `bool` = **OR** over the window (a cutoff seen once in 5 s is reported).
   Format e.g. `%.2f` °C, `%.1f` W, `%.3f` L/min, `%.4f` duty.
4. `sign_packet(machine, ts_ms, values, …)` with `ts_ms` = the ESP32's SNTP Unix time at
   the end of the window (the STM32 `t_ms` is only used to order and gap-check frames).
5. Publish `argonauts/<site>/<machine>/telemetry` (+ heartbeat) per machine.
6. No valid frame for 3 s: stop publishing telemetry **and** heartbeats for this node's
   machines, so the gateway shows them offline (15 s) instead of stale values.

## 5. Setpoint (ESP32 → STM32) and ack (STM32 → ESP32)

The controller publishes on `argonauts.<site>.<machine>.setpoint` (payload format owned
by the control team, not defined yet; NATS lets only the `controller` user publish there
and each ESP32 subscribe only to its own machines). The ESP32 turns a valid setpoint into:

### Setpoint (type 0x20)

| # | Field | Type | Scale | Unit | Maps to |
|---|---|---|---|---|---|
| 1 | `setpoint_id` | `uint16` | 1 | – | echoed in the ack |
| 2 | `machine_idx` | `uint8` | 1 | – | index in the node's machine list (§5.1) |
| 3 | `var` | `uint8` | 1 | – | `0x01` = `duty` (only one for now) |
| 4 | `value` | `uint16` | 0.0001 | ratio | requested duty 0 … 1 |
| 5 | `ttl_s` | `uint16` | 1 | s | after `ttl_s` without a new setpoint the STM32 returns to its safe default (duty 0 / local schedule) |

Example (pump of node 1 → 0.75 for 30 s):

```text setpoint
A5 5A 01 20 05 08 07 00 02 01 4C 1D 1E 00 90 20
```
```json setpoint
{"setpoint_id": 7, "machine_idx": 2, "var": 1, "value": 0.75, "ttl_s": 30}
```

### Setpoint ack (type 0x21)

| # | Field | Type | Scale | Unit | Maps to |
|---|---|---|---|---|---|
| 1 | `setpoint_id` | `uint16` | 1 | – | the setpoint answered |
| 2 | `status` | `uint8` | 1 | – | `0` applied, `1` clipped, `2` refused by an interlock, `3` unknown machine/var |
| 3 | `applied` | `uint16` | 0.0001 | ratio | duty actually applied |

```text ack
A5 5A 01 21 2C 05 07 00 01 70 17 1D 8A
```
```json ack
{"setpoint_id": 7, "status": 1, "applied": 0.6}
```

The STM32 **always** clips (`duty` to 0..1 and to its own limits) and keeps the
interlocks (KSD301 cutoff, `T_max`, chiller off below `T_drive_min`): a setpoint is a
request, not a command. The setpoint path is not signed yet (only NATS permissions
protect it); the STM32 clipping is what keeps the rig safe.

### 5.1 `machine_idx`

| idx | node 1 | node 2 | actuator |
|---|---|---|---|
| 0 | `heater_1` | `chiller_1` | duty |
| 1 | `tank_hot_1` | `tank_cold_1` | – |
| 2 | `pump_1` | `pump_2` | duty |
| 3 | `meter_out_1` | `meter_in_2` | – |
| 4 | `ambient_1` | `ambient_2` | – |

## 6. To confirm with Haffouz

1. Baud rate, pins, and whether the STM32 sends 1 frame/s (proposed) or the ESP32 polls.
2. How `cutoff_tripped` is sensed (supply voltage after the KSD301 while PWM is on?).
3. Who computes `Q_cold`: STM32 (proposed, it already applies the COP) or ESP32.
4. Sensor availability: `P_pump` needs a power sensor per pump (parts list: 2–3 power
   sensors for heater and Peltier); `pump_1.flow_rate` vs `meter_out_1.flow` may be the
   same flowmeter; `T_amb` needs one more temperature sensor per node.
5. Mean vs last sample over the 5 s window (proposed: mean; bool: OR).
6. Setpoint TTL and the safe default per actuator.
