# Virtual boards: the firmware's own C on the live stack

`fwnode.c` is one ARGONAUTS board (STM32 + ESP32) as a PC process. It is built from the
firmware's portable C **unchanged**:
- **STM32:** `control.c` and `node_app.c`;
- **ESP32:** `uart_proto.c`, `window.c` and `node_logic.c`, plus the signing component `argonauts_sign`.

Every byte between the two MCUs goes through the real UART frame codec.

`virtual_board.py` plays what is around the boards:
- **The rig:** `security/tools/rig_model.py`, with its actuators driven by the duties the firmware applies.
- **The network:** one MQTT/TLS login per board, using its kid and password from `infra/.env`, which are never printed. It publishes what the firmware signed and hands the firmware the keeper's setpoint messages.

So everything the gateway, the planner and the dashboard see from site1 and site2 is decided and signed by the firmware code: modes, interlocks, the `local_fallback` thermostat, the 5 s window, Ed25519.

```powershell
wsl -e sh firmware/tests/sil/build.sh            # once: builds firmware/tests/sil/build/fwnode (WSL: apt install libsodium-dev)
python scripts\demo.py start --native-nats --planner edge_ai
$env:ARGONAUTS_DEV=1; python firmware\tests\sil\virtual_board.py --control gateway\data\demo\control.json
python scripts\demo.py sim --real site1,site2    # the twin (site3) only: site1 and site2 are "real" boards
```

`--control` is the demo's control file:
- `cut` takes a board off the network;
- `overclaim` inflates site1's outlet flow sensor;
- `stop` stops the boards.

Dev keys only. `fwnode` reads `security/keys/<kid>.key` itself, so the seed never goes through a pipe, and prints only the public key.

`test_fwnode.py` checks `fwnode` without a stack (pytest; it builds `fwnode` in WSL on Windows and is skipped without a C compiler + libsodium):
- every packet the firmware signs verifies with `argosec` (signature, body, kid, consecutive seq) and passes the contract's value checks;
- a setpoint is parsed, framed, applied and acked; a twin setpoint (`mirror_of`) is refused;
- node 2's `Q_drive` / `Q_cold` match the worked example of `docs/uart.md` §4.3;
- the `local_fallback` thermostat runs after 60 s without a setpoint.

Live run of 18 Nov 2026: `docs/runs/2026-11-18/README.md`.
