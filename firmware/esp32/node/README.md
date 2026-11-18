# ESP32 node application (esp32-01 / esp32-02)

One code base for both real nodes. The node (site1 or site2, its machines and actuators, the
telemetry frame type) is chosen from the **kid in NVS**. A kid that is not a real node, or a
source other than `measured`, stops the board.

```
STM32 --UART2 115200 8N1 (GPIO16 RX, GPIO17 TX)--> uart_task: uart_proto decoder -> 5 s window
window_task, every 5 s on the SNTP clock: publish gate -> values per machine (window.c)
        -> sign_packet() -> argonauts/<site>/<machine>/telemetry (QoS 1) + heartbeat {"mode"} (QoS 0)
MQTT argonauts/<site>/<actuator>/setpoint (keeper) -> node_logic.c checks -> frame 0x20 -> STM32
```

## Rules

- **Never publish before SNTP:** the clock must be past 1 700 000 000 s.
- **The STM32 is silent for 3 s → publish nothing,** neither telemetry nor heartbeats. The gateway then shows the node offline after 15 s, instead of stale values.
- **The ESP32 forwards setpoints, it never interprets plans.** A setpoint is refused when:
  - it isn't for this node's actuators;
  - `var` isn't `duty`;
  - the value is outside 0..1;
  - it is a twin's mirror;
  - its `valid_until` has passed.
  
  Every forwarded frame carries `ttl_s` 60. The STM32 still clips and keeps its interlocks.
- **No offline buffer:** a window that cannot be published is dropped. Its seq numbers simply jump; nothing is ever re-signed.
- **The logic is in the host-tested portable files:** `uart_proto.c`, `window.c`, `node_logic.c` (`firmware/tests/host`). This folder only adds ESP-IDF glue: WiFi, SNTP, MQTT/TLS, the UART driver, NVS.

## Provisioning (once per board, on the laptop that runs the stack)

Secrets never go in git: `security/keys/` and `*.nvs.csv` are gitignored. No ESP-IDF is needed for this part,
only `pip install esptool esp-idf-nvs-partition-gen` in the stack's venv.

```powershell
python security\keytool.py gen esp32-01 --rotate   # ONLY if this kid's key already signed data (e.g. the simulator):
                                                    # a fresh NVS restarts seq at 1 -> replays otherwise.
                                                    # The gateway reads security/devices.json at start: rotate BEFORE demo.py start
python security\keytool.py nvs esp32-01             # signing identity: kid, source, seed (namespace "argonauts")
python firmware\esp32\node\tools\make_net_nvs_csv.py esp32-01 --ssid "<WiFi>" --broker <laptop IP>
    # WiFi password asked (no echo); MQTT password = NATS_PASS_ESP32_01 of infra/.env;
    # CA = infra/nats/certs/ca.pem; writes security/keys/esp32-01-all.nvs.csv (both namespaces)
python -m esp_idf_nvs_partition_gen generate security\keys\esp32-01-all.nvs.csv security\keys\esp32-01-nvs.bin 0x6000
python -m esptool --chip esp32 --port COMx write_flash 0x9000 security\keys\esp32-01-nvs.bin   # NVS only: the app stays
del security\keys\esp32-01.nvs.csv, security\keys\esp32-01-all.nvs.csv, security\keys\esp32-01-nvs.bin
```

On boot the board logs `kid=esp32-01 source=measured pubkey=... next seq=1`: the pubkey must equal
`python security\keytool.py list`. At the venue, `scripts/venue_wifi.py` puts the laptop IP in the server
certificate and gives the NTP advice. The board's USB bridge is a CP2102: if Windows shows "CP2102 USB to UART
Bridge Controller" with error 28, install the Silicon Labs driver offered by Windows Update (Device Manager ->
Update driver -> Search automatically).

## Build and flash (ESP-IDF v5.5.6, PowerShell)

```powershell
C:\Users\<you>\esp\esp-idf-v5.5.6\export.ps1
cd firmware\esp32\node
idf.py set-target esp32
idf.py build
idf.py -p COM5 flash monitor
```

## Bring-up without the STM32

`firmware/tools/fake_stm32.py` plays the STM32 from the PC through a 3.3 V USB-serial adapter (adapter TX → GPIO16, adapter RX ← GPIO17, common ground). It sends v4 frames driven by the stack's simulator and answers setpoints with acks. With it, the real ESP32 signs and publishes to the stack before the STM32 firmware exists.

```powershell
python scripts/demo.py start --native-nats --real site1   # NATS reachable from the WiFi; site1 not simulated
python firmware/tools/fake_stm32.py --site site1 --port COM7
python scripts/watch_devices.py
```

Without `--demo-plan`, the simulated STM32 stays in `boot_safe` until the ESP32 forwards the keeper's setpoints. `firmware/tests/host/check_fake_stm32.py` checks it: doc frames, the gateway's value checks, and the C window vs the simulator.

## Status

- Builds with ESP-IDF v5.5.6, target `esp32`, 0 warnings (17 Nov 2026). The binary is 0x1031C0 bytes (1.01 MB), in the 1.5 MB factory partition (`CONFIG_PARTITION_TABLE_SINGLE_APP_LARGE`: the default 1 MB is too small for TLS + WiFi + libsodium). NVS stays at 0x9000, size 0x6000, as the provisioning steps above assume.
- **On a board (18 Nov 2026, ESP32-D0WD-V3 rev 3.1, CP2102, 4 MB Boya flash used as 2 MB):**
  1. `sign_check`: **11/11 vectors** byte-identical to the Python reference, ~30 ms per signature.
  2. This app without NVS: boots, stops with `NVS namespace 'argonauts' missing - device not provisioned`.
  3. The provisioning chain above with a **throwaway** identity (scratch `devices.json`, dummy CA, password and SSID): the board loads `kid=esp32-01 source=measured`, the pubkey equals the registry's, `next seq=1`; the net settings are read (passwords and CA not logged); without its WiFi it retries every ~2.4 s and publishes nothing.
- Next: provision with the stack laptop's key, CA and passwords, then the fake STM32 over a 3.3 V USB-serial adapter (TX -> GPIO16, RX <- GPIO17, GND), then the real STM32.
