# 18 Nov 2026: firmware on the live stack (virtual boards), local_fallback thermostat

Stack: native NATS, gateway, keeper, edge_ai MPC planner, OPC UA, the dashboard, Hedera testnet.

**site1 and site2 are the firmware's own C code** (`firmware/tests/sil`, virtual boards); site3 (the twin)
runs on the simulator (`demo.py sim --real site1,site2`). Log: `vboard.log` (no secret: checked against
`infra/.env` and the key files).

| Time | What happened |
|---|---|
| 08:48:30 | Both boards up. The firmware signs 12 packets (site1) and 10 (site2) every 5 s, in `boot_safe` (heater 0, Peltier 0, pumps 0.3). The gateway accepts every packet: 0 rejects. |
| 08:53:01 | The edge_ai MPC's first plan reaches the boards: heater 0.475, Peltier 0.357, pumps 0.6. Each keeper message is parsed by the ESP32 code (`node_logic.c`), framed, applied by the STM32 code (`control.c`) and acked: status 0, applied duty = planned duty. Both boards switch to `remote`. |
| 08:53–09:03 | Every period of site1 and site2 is anchored on Hedera from firmware-signed packets. Once the pumps run at 0.6, the `pipe_12` settlements are `ok` (6.0 % loss). |
| 08:53:38 | Keeper stopped (the controller is gone). |
| 08:54:35 | 60 s after the last keep-alive, both firmwares switch to `local_fallback`, the new thermostat: T_top 47.2 °C gives heater 1.0, T_cold 11.9 °C gives Peltier 0.5. On the dashboard, both boards turn amber ("secours local": `vboard-fallback-vue.png`). |
| 09:01:10 | The top layer reaches 53 °C and the firmware cuts the heater. The tank never went above 53 °C. |
| 09:03:10 | Keeper back: both boards return to `remote` with the next setpoint. |

**Side effect found (open).** While both boards were in `local_fallback`, the twin (site3) ran its own
copy of the thermostat on its own predicted temperatures. It switched at slightly different moments,
so the twin raised `twin_divergence` alerts on the heater duty (100 %) and up to about 2 °C on the
temperatures. The old fixed schedule applied the same duties on both sides, so it could not show this.
It only happens when the controller is gone.

Fix to choose:
- **(a)** In `local_fallback`, the twin takes the real board's signed `duty` as its input instead of its own band. The twin's job is to predict the plant for the same inputs.
- **(b)** The gateway compares `duty` only in `remote`.

(a) keeps the twin honest. It needs the twin node to read the real boards' verified duties.

`fallback-study.md`: why the thermostat replaced the fixed placeholder (simulated, 18 runs of 6 h).

## Planner health alert wired (09:15–09:17)

`infra/gen_auth.py` now lets the planner publish its health alert on the measured sites that have a
chiller (`argonauts.site2.alert`). `auth.conf` was regenerated (hashes only) and NATS restarted;
every client reconnected by itself (gateway, keeper, planner, dashboard, both virtual boards).

Live test, as the `planner` user, with a payload labelled TEST:
- **`site2`:** the descaling alert reaches the dashboard, active, in French in the timeline
  ("Encrassement de l'échangeur du groupe froid : à détartrer (efficacité 82 %)"), with an outline
  on site2 and the Alertes badge (`descaling-test-alert-vue.png`). The layout check still passes.
  The test alert was then cleared.
- **`site1`:** refused by NATS (`permissions violation for publish to "argonauts.site1.alert"`).

The real alert needs about 7 h of data for its baseline, and the planner on `main` does not have
`--publish-alerts` yet (it is on `mhamdi/edge-ai`). `demo.py` passes the flag as soon as the
planner has it.
