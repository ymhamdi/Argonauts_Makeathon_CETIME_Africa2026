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
(generated from the `machine_types` in `contract/site.example.json`). STM32 → ESP32 UART
frames carrying them: [`docs/uart.md`](../../../docs/uart.md) (decided 2026-11-15, please
confirm on the hardware): 115200 8N1, STM32 USART1 (PA9 TX, PA10 RX) ↔ ESP32 UART2 (GPIO16
RX, GPIO17 TX), common ground, 3.3 V, one frame per second.

Each signed value is one **5 s window** of those 1 Hz frames (`agg` in `site.json`):
**mean** for temperatures, powers and flows, **last** for `duty`, `cutoff_tripped` =
**true if true at any sample**; no valid sample → `null` (`docs/uart.md` §4.3).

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

static const char *MODE[] = {"boot_safe", "remote", "local_fallback"};   // UART mode byte (uart.md §5.2)

// every 5 s (B2), per machine this board handles; mode = mode byte of the last valid frame
static void publish_heater(esp_mqtt_client_handle_t mqtt, float p_heater, float duty, bool cutoff,
                           uint8_t mode) {
    static char env[ARGONAUTS_ENVELOPE_MAX];
    char values[96];
    snprintf(values, sizeof values, "{\"P_heater\":%.1f,\"duty\":%.3f,\"cutoff_tripped\":%s}",
             p_heater, duty, cutoff ? "true" : "false");

    struct timeval tv; gettimeofday(&tv, NULL);
    int64_t ts_ms = (int64_t)tv.tv_sec * 1000 + tv.tv_usec / 1000;

    if (sign_packet("heater_1", ts_ms, values, env, sizeof env, NULL) == ESP_OK)
        esp_mqtt_client_publish(mqtt, "argonauts/site1/heater_1/telemetry", env, 0, 1, 0);

    // heartbeat: same call, values = the STM32's control mode
    char hb[48];
    snprintf(hb, sizeof hb, "{\"mode\":\"%s\"}", mode < 3 ? MODE[mode] : "boot_safe");
    if (sign_packet("heater_1", ts_ms, hb, env, sizeof env, NULL) == ESP_OK)
        esp_mqtt_client_publish(mqtt, "argonauts/site1/heater_1/heartbeat", env, 0, 0, 0);
}
```

Node 2 (`esp32-02`) also computes the chiller's cold output itself, at the end of every
window, from the `meter_in_2` values it signs in the **same** window (the STM32 frame has
no `Q_cold`):

```c
// flow [L/min], t_sup/t_ret [degC]: meter_in_2 window means; NAN if no valid sample
float q_drive = flow / 60.0f * RHO * C_P * (t_sup - t_ret);   // W  (RHO 1.0 kg/L, C_P 4186)
float q_cold  = COP_NOMINAL * q_drive;                         // W  (COP_NOMINAL from site.json, 0.7)
snprintf(values, sizeof values,
         "{\"P_peltier\":%.1f,\"duty\":%.4f,\"Q_drive\":%.1f,\"COP_used\":%.3f,\"Q_cold\":%.1f}",
         p_peltier, duty, q_drive, COP_NOMINAL, q_cold);   // print null, not nan, if an input is missing
// no T_drive: it is the pipe inlet probe, signed once as meter_in_2.T_supply (contract v4 shared_sensor)
```

`COP_used` is signed with every window, so a later COP refinement (RLS) changes new
packets only, never the ones already signed.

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
| A heartbeat carries only `{"mode": "boot_safe" \| "remote" \| "local_fallback"}` (or `{}`); telemetry never carries `mode` | `bad_values` otherwise; the gateway shows the mode in `<machine>.status` |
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
firmware/esp32/sign_packet/host_test/host_vectors  # PASS x11, "11/11 vectors match the Python reference"
```

On the Windows demo laptop, in WSL Ubuntu (gcc 13 + libsodium 1.0.18; binaries in `/tmp`, nothing written to the repo):

```powershell
wsl -u root -e sh -c "apt-get install -y gcc libsodium-dev"     # once
wsl --cd /mnt/c/Users/USER/smart-provable-trigeneration_IASCHALLENGE_TSYP14/firmware/esp32/sign_packet/host_test -e sh -c "OUT=/tmp/argo_host_sign OUT_VECTORS=/tmp/argo_host_vectors sh ./build.sh && /tmp/argo_host_vectors"
```

Last run (16 Nov, contract v4 vectors): **11/11 vectors match the Python reference**.

Vectors cover the heater with a `bool` (`cutoff_tripped`), both pipe meters, a sequence
number above 2³², a heartbeat with the control mode, null values on the chiller (no `T_drive`: v4
shared sensor), a negative optional `teg_1.V_teg`, `pump_1.vib_rms`, the 4-layer hot tank (v4),
an ambient sensor, the twin (`simulated`, 4 layers) and C-style float formatting (`3.015e2`,
`8.50e-1`: Python would write the body differently, but the **same body bytes give the
same signature**). Every vector is also a reading the gateway accepts (variable names,
units and kid binding of `contract/site.example.json`). `security/tests/test_sign_vectors.py` checks the Python side
and, with `ARGO_HOST_VECTORS=…/host_vectors`, the C side.

## 8. Tested how? What's left for you

`host_test/` builds this exact `.c` on a PC (zig cc + libsodium 1.0.20, or gcc 13 +
libsodium 1.0.18 in WSL Ubuntu; `-Wall -Wextra -Werror`). The Python verifier accepts every
envelope, including after a simulated reboot, and all 11 vectors match. It has **not** been compiled with the ESP-IDF toolchain
yet: please run `idf.py build` on a real project and report any errors. Optional
on-target check: call `argonauts_build_envelope()` with vector 1's test seed and compare
the output with `vectors.json` (proves the ESP32 build signs exactly like the PC one).
