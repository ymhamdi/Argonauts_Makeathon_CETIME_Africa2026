# sign_packet — ESP-IDF signing component (for Haffouz)

Signs every MQTT payload with the board's Ed25519 key, so the laptop can prove each
reading came from *this* ESP32 and was not changed or replayed. You call one function,
`sign_packet()`, and publish the string it gives you. Format: `contract/README.md` §4.

| Path | What |
|---|---|
| `components/argonauts_sign/` | the ESP-IDF component (`sign_packet()`, libsodium, seq counter in NVS) |
| `test_vectors/vectors.json`, `vectors.h` | C ↔ Python test vectors: same body → same signature, byte for byte |
| `test_vectors/gen_vectors.py` | regenerates both from the Python reference (`security/argosec/envelope.py`) |
| `host_test/` | builds the exact `.c` on a PC (stubbed NVS/FreeRTOS, real libsodium): `host_sign`, `host_vectors` |

Owner of this folder's content: trust layer (Mayssam). Integration into the firmware: Haffouz.

## 1. Which board signs what (`contract/site.example.json`)

| Board | Site | `source` (in NVS) | Machines it may sign (MQTT topic `argonauts/<site>/<machine>/telemetry`) |
|---|---|---|---|
| `esp32-01` | `site1` | `measured` | `heater_1`, `tank_hot_1`, `pump_1`, `meter_out_1` (pipe outlet meter), `ambient_1` |
| `esp32-02` | `site2` | `measured` | `chiller_1`, `tank_cold_1`, `pump_2`, `meter_in_2` (pipe inlet meter), `ambient_2` |
| `esp32-03` (ESP32-S3 twin) | `site3` | `simulated` | `twin_heater_1`, `twin_tank_hot_1`, `twin_chiller_1`, `twin_tank_cold_1`, `meter_in_3`, `ambient_3` |

**Which variables each machine sends, with units: [`docs/variables.md`](../../../docs/variables.md)**
(generated from the `machine_types` in `contract/site.example.json`). Proposed STM32 → ESP32
UART frame carrying them: [`docs/uart.md`](../../../docs/uart.md) (to confirm with you).

Pipe meters send `{"flow": <L/min>, "T_supply": <degC>, "T_return": <degC>}`: the
laptop computes the heat in the pipe from them (Q = ṁ·c_p·ΔT) and settles site1 ↔ site2.

## 2. Add it to your firmware project

Copy (or symlink) `components/argonauts_sign/` into your project's `components/` folder.
`idf_component.yml` pulls in `espressif/libsodium` automatically on the next
`idf.py build` (ESP-IDF ≥ 5.0). In your main component's `CMakeLists.txt`:

```cmake
idf_component_register(SRCS "main.c" INCLUDE_DIRS "." REQUIRES argonauts_sign nvs_flash mqtt)
```

## 3. Use it

```c
#include "argonauts_sign.h"

void app_main(void) {
    ESP_ERROR_CHECK(nvs_flash_init());      // (or nvs_flash_secure_init, see §5)
    ESP_ERROR_CHECK(argonauts_sign_init()); // loads kid + source + key, restores seq; logs the pubkey
    // ... WiFi, SNTP (ts must be real Unix time!), MQTT over TLS ...
}

// every 5 s (B2), per machine this board handles
static void publish_heater(esp_mqtt_client_handle_t mqtt, float p_heater, float duty, bool cutoff) {
    static char env[ARGONAUTS_ENVELOPE_MAX];
    char values[96];
    snprintf(values, sizeof values, "{\"P_heater\":%.1f,\"duty\":%.3f,\"cutoff_tripped\":%s}",
             p_heater, duty, cutoff ? "true" : "false");

    struct timeval tv; gettimeofday(&tv, NULL);
    int64_t ts_ms = (int64_t)tv.tv_sec * 1000 + tv.tv_usec / 1000;

    if (sign_packet("heater_1", ts_ms, values, env, sizeof env, NULL) == ESP_OK)
        esp_mqtt_client_publish(mqtt, "argonauts/site1/heater_1/telemetry", env, 0, 1, 0);

    // heartbeat: same call, empty values
    if (sign_packet("heater_1", ts_ms, "{}", env, sizeof env, NULL) == ESP_OK)
        esp_mqtt_client_publish(mqtt, "argonauts/site1/heater_1/heartbeat", env, 0, 0, 0);
}
```

The signed body is
`{"device":"esp32-01","machine":"heater_1","seq":42,"ts":1763028000123,"source":"measured","values":{...}}`.
You never pass `source`: it is read from NVS at init, so the twin board can never sign
`measured` data and a real node can never sign `simulated` data by mistake.

Rules the gateway enforces (it **drops** the message otherwise):

| Rule | Why |
|---|---|
| Only the variables of the machine's type, names exactly as in `docs/variables.md` (`P_heater`, `T_top`, `flow`, …) | `bad_values` otherwise; records/kWh/settlement are computed per name |
| Numbers for numeric units, `true`/`false` for `bool` (`cutoff_tripped`), `duty` within 0..1 | `bad_values` otherwise (clamp the duty before formatting) |
| `pump_1` never sends `flow_rate`: its flowmeter is `meter_out_1.flow` (`shared_sensor`); publish the flow once, in `meter_out_1`. `pump_2.flow_rate` and `P_pump` may be omitted or `null` (no sensor) | `bad_values` if `pump_1` sends `flow_rate` |
| Only your machines, under your site: `argonauts/<your site>/<machine>/…` | per-kid machine binding (NATS also refuses other topics) |
| `source` in NVS = your site's source | `source_mismatch` otherwise |
| `ts` within ±5 min of the laptop clock | start SNTP before publishing; don't publish while `tv_sec < 1700000000` |
| Never re-send an old envelope | the gateway remembers the last seq per kid; duplicates are rejected as `replay` |
| No NaN/inf: a missing sensor is `null` | `malformed` otherwise |

You may send a subset of the variables (e.g. a sensor not wired yet). Float
formatting doesn't matter (`54.2`, `54.20`, `5.42e1` all fine): the signature
covers the exact bytes you sent, and the gateway never re-formats them.

`sign_packet()` is thread-safe. If it ever returns an error, skip that sample — never
try to "fix up" an envelope after it is signed.

## 4. Provisioning (once per board, on the laptop)

```sh
python security/keytool.py gen esp32-01   # done already for esp32-01/02/03 on Mayssam's laptop
python security/keytool.py nvs esp32-01   # -> security/keys/esp32-01.nvs.csv  (kid, source, SECRET seed)

# build an NVS image and flash it to the 'nvs' partition (offset/size from your partitions.csv)
python $IDF_PATH/components/nvs_flash/nvs_partition_generator/nvs_partition_gen.py \
       generate security/keys/esp32-01.nvs.csv security/keys/esp32-01-nvs.bin 0x6000
esptool.py --port COM5 write_flash 0x9000 security/keys/esp32-01-nvs.bin
rm security/keys/esp32-01.nvs.csv security/keys/esp32-01-nvs.bin
```

`keytool.py nvs` writes `source` from the board's site in `site.json` (`esp32-03` →
`simulated`). Flashing the NVS image erases the old `seq_resv`. That's only safe for a
**new** key. For a key that has already sent data, also run
`python security/keytool.py gen esp32-01 --rotate` (the gateway then registers the new
key on Hedera), otherwise the restarted sequence is rejected as replays.

On boot the log shows `kid=esp32-01 source=measured pubkey=...`. Check that it matches
`python security/keytool.py list`.

## 5. Protect the key (recommended before the demo)

* Enable **NVS encryption** (`CONFIG_NVS_ENCRYPTION`, with flash encryption or the
  HMAC-based scheme) so the seed can't be read with `esptool read_flash`.
* The seed is wiped from RAM after the key pair is derived. The 64-byte secret key
  stays in RAM (needed to sign).

## 6. Sequence counter

`seq` is one counter per board, shared by all its machines and by heartbeats. It's
persisted in NVS key `seq_resv` in blocks of `ARGONAUTS_SEQ_BLOCK` (100). After a
reboot it jumps to the next block, so numbers are skipped but never reused. That's about
one flash write every ~50 s at our rates, well within NVS wear levelling. If the
reservation can't be written, `sign_packet()` fails and signs nothing.

## 7. Test vectors: C and Python sign identically

`test_vectors/vectors.json` (and the same data as `vectors.h`) holds envelopes built and
signed by the **Python reference** with TEST-ONLY seeds (never provision them). The C
function `argonauts_build_envelope()` (the deterministic core of `sign_packet()`) must
rebuild every one of them byte for byte:

```sh
sh firmware/esp32/sign_packet/host_test/build.sh   # host_sign + host_vectors
firmware/esp32/sign_packet/host_test/host_vectors  # PASS x9, "9/9 vectors match the Python reference"
```

Vectors cover the heater with a `bool` (`cutoff_tripped`), both pipe meters, a sequence
number above 2³², a heartbeat, negative/null values on the chiller, the 3-layer hot tank,
an ambient sensor, the twin (`simulated`) and C-style float formatting (`3.015e2`,
`8.50e-1`: Python would write the body differently, but the **same body bytes give the
same signature**). Every vector is also a reading the gateway accepts (variable names,
units and kid binding of `contract/site.example.json`). `security/tests/test_sign_vectors.py` checks the Python side
and, with `ARGO_HOST_VECTORS=…/host_vectors`, the C side.

## 8. Tested how? What's left for you

`host_test/` builds this exact `.c` on a PC (zig cc + libsodium 1.0.20, `-Wall -Wextra
-Werror`). The Python verifier accepts every envelope, including after a simulated
reboot, and all 9 vectors match. It has **not** been compiled with the ESP-IDF toolchain
yet: please run `idf.py build` on a real project and report any errors. Optional
on-target check: call `argonauts_build_envelope()` with vector 1's test seed and compare
the output with `vectors.json` (proves the ESP32 build signs exactly like the PC one).
