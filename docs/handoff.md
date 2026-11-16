# Handoff (16 Nov): who does what next

Branch `mayssam/integration` = contract v4 + Mhamdi's planner (`edge_ai/`) + Ons's AAS / OPC
UA (`aas/`), proven live on the simulated rig. Details stay in the linked docs; this page is
what each of you needs first. Passwords (`infra/.env`) are given **in person only**, never in
git, chat or email.

## Mhamdi: planner + firmware

- **UART spec, final v4: [`docs/uart.md`](uart.md), commit `65ce346`.** Telemetry frame
  types **`0x12` (node 1)** and **`0x13` (node 2)**; the v3 types `0x10`/`0x11` are rejected.
  `gateway/tests/test_uart_doc.py` is a reference codec: it decodes and re-encodes the 4
  example frames (2 per node, CRC16) and is the check for your encoder.
- **Node 2 has no `T_drive` field**: it is the pipe inlet probe, sent once as
  `meter_in_2.T_supply` (shared sensor). The STM32 reads that probe for the Peltier gate.
- **Node 1 `present` bitmask**: bit0 `pump_1.vib_rms` (ADXL345), bit1 `teg_1.V_teg`. Bit clear =
  sensor not fitted (field ignored), bit set + `0xFFFF`/`0x8000` = no valid sample.
- **Firmware rules** (all in `uart.md` §5): `local_fallback` heater **0.6** / pumps **0.6** /
  Peltier **0.25**; `boot_safe` **0 / 0.3 / 0**; heater cut **59 °C**, release **57 °C**
  (KSD301 opens at 60 by itself); Peltier gates `T_drive` **45 / 46 °C** and `T_cold` **5 / 6 °C**.
  Pumps at 0.6 keep pipe_12 at 1.2 L/min, inside the YF-S201 range (metered settlements).
- **Signing component**: build `firmware/esp32/sign_packet` with **`idf.py build` (ESP-IDF
  v5.4+)**; it has only been compiled on a PC so far (11/11 C vectors match Python, in WSL:
  `firmware/esp32/sign_packet/README.md` §7). **First check the vectors on a real board**
  (call `argonauts_build_envelope()` with vector 1's test seed, compare with `vectors.json`)
  before signing real telemetry.
- **Your planner on the stack**: `python scripts\demo.py start --native-nats --planner edge_ai`
  (forecaster: `edge_ai/settings/planner.json` `"forecaster"` or `--forecaster gru`). With the
  real boards: `--real site1,site2`, then `demo.py sim` simulates only the twin.
  `demo.py status` shows your last plan. Your own process instead: `--planner none`
  (`docs/models.md` §1, NATS user `planner`).

## Ons: AAS / OPC UA

- **Your code now lives in [`aas/`](../aas/README.md)** (copied from `nouvelle-version` @
  `d845e05`, you are credited as co-author; that branch is no longer used). Work on
  `mayssam/integration` (or a branch from it).
- **Changed and why** (full list in `aas/README.md`):
  - one package, `python -m aas`; reads `contract/site.example.json` directly (no copy, so the
    hash always equals the gateway's);
  - v1 tooling removed;
  - validation = the gateway's own check (`argosec.siteconfig`), so the AAS never accepts a
    contract the gateway refuses (demo 5 still works);
  - contract v4 fields: 4 layers, `teg_1`, `vib_rms`, shared `T_drive`, `T_clamp`, `to_measure`,
    `below_range`, settlements `unmetered` / `warming_up`, P_pump estimated in records;
  - OPC UA DateTime nodes no longer give `BadInternalError`; site3 Proof says `n/a (simulated)`;
  - the AAS JSON is deterministic and the dependencies are pinned.
- **Run**: `pip install -r aas\requirements.txt`, then `python -m aas demo5 | build | serve |
  status`. On the demo laptop `demo.py start` starts the server and `demo.py opcua` checks it.
  UAExpert: `opc.tcp://<laptop>:4840/argonauts`.

## Anyone running the demo

1. **Start the stack 3 minutes before presenting** (the planner needs ≈ 1 min of telemetry
   for its first plan; the first periods are `warming_up` while the boards are in `boot_safe`).
2. Venue WiFi: `python scripts\venue_wifi.py` (new IP into the certificate, NATS restarted; it
   prints what to set on each ESP32). Admin PowerShell, once (venue WiFi = *Public* profile):
   `New-NetFirewallRule -DisplayName "ARGONAUTS NATS 4222" -Direction Inbound -Protocol TCP -LocalPort 4222 -Action Allow -Profile Any`
   and the same for **8883** (MQTT, the ESP32s; `venue_wifi.py` prints it, plus NTP if there is
   no internet). Client isolation: phone hotspot.
3. `python scripts\demo.py start --native-nats --planner edge_ai` (add `--real site1,site2`
   with the real boards), then `python scripts\demo.py sim`. Wait for **`READY in N s`**.
4. `demo.py aas`, `demo.py opcua`, then the demos in order: `tamper`, `overclaim`, `netcut`,
   `divergence`, `badconfig` ([`docs/demo-checklist.md`](demo-checklist.md)). `demo.py status`
   any time.
5. Anything weird: `demo.py stop`, `start`, `sim` (≈ 1–2 min). After: `demo.py stop --stack`.
