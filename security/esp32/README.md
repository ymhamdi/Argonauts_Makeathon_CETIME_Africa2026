# argonauts_sign — ESP-IDF component (for Haffouz)

Signs every MQTT payload with the board's Ed25519 key, so the laptop can prove each
reading came from *this* ESP32 and was not changed or replayed. You call one function,
`sign_packet()`, and publish the string it gives you. Format: `contract/README.md` §3.

## 1. Add it to your firmware project

Copy (or symlink) `components/argonauts_sign/` into your project's `components/` folder.
`idf_component.yml` pulls in `espressif/libsodium` automatically on the next
`idf.py build` (ESP-IDF ≥ 5.0). In your main component's `CMakeLists.txt`:

```cmake
idf_component_register(SRCS "main.c" INCLUDE_DIRS "." REQUIRES argonauts_sign nvs_flash mqtt)
```

## 2. Use it

```c
#include "argonauts_sign.h"

void app_main(void) {
    ESP_ERROR_CHECK(nvs_flash_init());      // (or nvs_flash_secure_init, see §4)
    ESP_ERROR_CHECK(argonauts_sign_init()); // loads kid + key, restores seq; logs the pubkey
    // ... WiFi, SNTP (ts must be real Unix time!), MQTT over TLS ...
}

// every 5 s, per machine this board handles (esp32-01: heater_1, tank_hot_1, pump_1)
static void publish_heater(esp_mqtt_client_handle_t mqtt, float t_out, float p_el) {
    static char env[ARGONAUTS_ENVELOPE_MAX];
    char values[96];
    snprintf(values, sizeof values, "{\"T_out\":%.2f,\"P_el\":%.1f}", t_out, p_el);

    struct timeval tv; gettimeofday(&tv, NULL);
    int64_t ts_ms = (int64_t)tv.tv_sec * 1000 + tv.tv_usec / 1000;

    if (sign_packet("heater_1", ts_ms, values, env, sizeof env, NULL) == ESP_OK)
        esp_mqtt_client_publish(mqtt, "argonauts/site1/heater_1/telemetry", env, 0, 1, 0);

    // heartbeat: same call, empty values
    if (sign_packet("heater_1", ts_ms, "{}", env, sizeof env, NULL) == ESP_OK)
        esp_mqtt_client_publish(mqtt, "argonauts/site1/heater_1/heartbeat", env, 0, 0, 0);
}
```

Rules the gateway enforces (it **drops** the message otherwise):

| Rule | Why |
|---|---|
| Variable names exactly as in `contract/site.example.json` (`T_out`, `P_el`, …) | records/kWh are computed per name; `W` variables become kWh |
| Only machines whose `device` is your kid | `esp32-01` → `heater_1`, `tank_hot_1`, `pump_1`; `esp32-02` → `chiller_1`, `tank_cold_1` |
| `ts` within ±5 min of the laptop clock | start SNTP before publishing; don't publish while `tv_sec < 1700000000` |
| Never re-send an old envelope | the gateway remembers the last seq per kid; duplicates are rejected as `replay` |
| Numbers only (or `null`) in `values` | no NaN/inf: format a missing sensor as `null` |

Float formatting doesn't matter (`54.2`, `54.20`, `5.42e1` all fine): the signature
covers the exact bytes you sent, and the gateway never re-formats them.

`sign_packet()` is thread-safe. If it ever returns an error, skip that sample — never
try to "fix up" an envelope after it is signed.

## 3. Provisioning (once per board, on the laptop)

```sh
cd security
python keytool.py gen esp32-01      # done already for esp32-01 / esp32-02 on Mayssam's laptop
python keytool.py nvs esp32-01      # -> keys/esp32-01.nvs.csv  (contains the secret seed!)

# build an NVS image and flash it to the 'nvs' partition (offset/size from your partitions.csv)
python $IDF_PATH/components/nvs_flash/nvs_partition_generator/nvs_partition_gen.py \
       generate keys/esp32-01.nvs.csv keys/esp32-01-nvs.bin 0x6000
esptool.py --port COM5 write_flash 0x9000 keys/esp32-01-nvs.bin
rm keys/esp32-01.nvs.csv keys/esp32-01-nvs.bin
```

Flashing the NVS image erases the old `seq_resv`. That's only safe for a **new** key.
For an existing key that has already sent data, also run
`python keytool.py gen esp32-01 --rotate`, otherwise the gateway will reject the
restarted sequence as replays.

On boot the log shows `kid=esp32-01 pubkey=...`. Check that it matches
`python keytool.py list`.

## 4. Protect the key (recommended before the demo)

* Enable **NVS encryption** (`CONFIG_NVS_ENCRYPTION`, with flash encryption or the
  HMAC-based scheme) so the seed can't be read with `esptool read_flash`.
* The seed is wiped from RAM after the key pair is derived. The 64-byte secret key
  stays in RAM (needed to sign).

## 5. Sequence counter

`seq` is one counter per board, shared by all its machines and by heartbeats. It's
persisted in NVS key `seq_resv` in blocks of `ARGONAUTS_SEQ_BLOCK` (100). After a
reboot it jumps to the next block, so numbers are skipped but never reused. That's about
one flash write every ~80 s at our rates, well within NVS wear levelling. If the
reservation can't be written, `sign_packet()` fails and signs nothing.

## 6. Tested how?

`host_test/` builds this exact `.c` on a PC with stubbed NVS/FreeRTOS and real
libsodium (`./build.sh`). `security/tests/test_esp32_host.py` then checks every
envelope with the gateway's Python verifier, including a simulated reboot. It has
**not** been compiled with the ESP-IDF toolchain yet: please run `idf.py build` and
report any errors.
