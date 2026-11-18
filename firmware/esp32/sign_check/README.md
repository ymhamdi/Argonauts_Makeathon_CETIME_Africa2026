# sign_check: `sign_packet` on a real ESP32

First thing to run on an ESP32, before any real telemetry (Mayssam's request): build the signing
component `../sign_packet/components/argonauts_sign` (used **unchanged**) with the ESP-IDF
toolchain, then check on the chip that it signs **byte for byte** like the Python reference.
If one byte differs, the gateway rejects every packet (`bad_sig`).

`main/sign_check.c` runs every vector of `../sign_packet/test_vectors/vectors.h` (generated from
`security/argosec/envelope.py`, **test-only seeds**, never provisioned): key pair from the seed,
`argonauts_build_envelope()`, compare with the Python envelope, print `PASS`/`FAIL` and the
signing time. No NVS, no WiFi, no real key.

## Build, flash, read the result (ESP-IDF v5.5.6, PowerShell)

```powershell
C:\Users\<you>\esp\esp-idf-v5.5.6\export.ps1        # once per shell
cd firmware\esp32\sign_check
idf.py set-target esp32                              # node boards; esp32s3 for the twin
idf.py build                                         # pulls espressif/libsodium (dependencies.lock pins it)
idf.py -p COM5 flash monitor                         # Ctrl+] to quit
```

Expected end of the serial output:

```
PASS telemetry_heater_bool (… us)
…
SIGN_CHECK RESULT: 11/11 vectors match the Python reference (slowest signature … us)
```

Send that output (or a `FAIL` with its expected / got lines) to Mayssam.

## Status

- **Build: OK** (17 Nov 2026, ESP-IDF v5.5.6, target esp32, Windows): `idf.py build` with the
  component unchanged, **0 warnings**. App 0x4f5e0 bytes (325 KB, 69 % of the 1 MB partition
  free). libsodium from the registry: `espressif/libsodium` 1.0.22~1 (pinned in
  `dependencies.lock`; the host tests used 1.0.20: the on-board vectors are what proves the
  signatures are byte-identical).
- **On a board: PASS** (18 Nov 2026). ESP32-D0WD-V3 rev 3.1, 2 MB flash, USB bridge CP2102,
  app `e0881fe` built with ESP-IDF v5.5.6, CPU at the default 160 MHz:

  ```
  PASS telemetry_heater_bool (30157 us)   ... 11 vectors, 30137-30165 us each
  SIGN_CHECK RESULT: 11/11 vectors match the Python reference (slowest signature 30165 us)
  ```

  The chip signs byte for byte like `security/argosec/envelope.py`. About 30 ms per signature:
  a node signs at most 12 objects per 5 s window (node 1: 6 machines + heartbeats), so
  under 0.4 s of CPU per window.
