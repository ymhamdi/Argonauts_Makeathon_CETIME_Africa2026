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

## Before a board: the same program on a PC

`host/build.sh` builds `main/sign_check.c` and the `argonauts_sign` component, both unchanged, with
the host C compiler and libsodium (stubs for `esp_timer` and the FreeRTOS delay in `host/stubs/`),
runs it and fails unless every vector matches:

```sh
sh firmware/esp32/sign_check/host/build.sh        # Linux / WSL, apt install libsodium-dev
```

17 Nov 2026, WSL Ubuntu 24.04, gcc 13.3, libsodium 1.0.18: `SIGN_CHECK RESULT: 11/11 vectors match
the Python reference`. This proves the program and the component; it does not replace the run on
the chip (Xtensa compiler, ESP-IDF's libsodium port, the chip's printf), which is still the one
that decides.

## Status

- **Build: OK** (17 Nov 2026, ESP-IDF v5.5.6, target esp32, Windows): `idf.py build` with the
  component unchanged, **0 warnings**. App 0x4f5e0 bytes (325 KB, 69 % of the 1 MB partition
  free). libsodium from the registry: `espressif/libsodium` 1.0.22~1 (pinned in
  `dependencies.lock`; the host tests used 1.0.20: the on-board vectors are what proves the
  signatures are byte-identical).
- **On a board:** waiting for an ESP32 on USB.
