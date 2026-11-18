# local_fallback schedule study (18 Nov 2026)

**Question.** When the controller is gone (no setpoint for 60 s), the STM32 runs its local
schedule (`docs/uart.md` §5.2). Contract v4 had a fixed placeholder: heater 0.6, Peltier 0.25,
pumps 0.6. Does it keep the rig in its operating range when the rig is not exactly the model?

**Method.** `python scripts/fallback_study.py` runs the simulated rig
(`security/tools/rig_model.py`, the same STM32 logic as the firmware's `control.c`): 30 min on the
demo plan, then 6 h in `local_fallback`. Two parameters the contract does not know well are varied:
`UA_drive`, the pipe + drive heat-exchanger coupling where most of the heat goes (×0.5 / ×1 / ×2),
and the room (−8 / 0 / +8 K). Everything else, the interlocks included, is unchanged.

**Schedules.**
- **fixed:** heater 0.6, Peltier 0.25, pumps 0.6, whatever the temperatures (the v4 placeholder).
- **thermo:** a thermostat on the sensors the interlocks already read.
  - heater 1.0 at `T_top` ≤ 50 °C, 0 from 53 °C;
  - Peltier 0.5 from `T_cold` ≥ 12 °C, 0 at 10 °C;
  - pumps 0.6, as before.

**Result.**

| UA_drive | room | schedule | T_top after 1 h (°C) | min > 55 °C | KSD301 trips | min with T_drive < 45 °C (Peltier gated) | T_cold at the end (°C) | heater kWh |
|---|---|---|---|---|---|---|---|---|
| ×0.5 | -8 K | fixed | 57.0–59.0 | 360 | 0 | 0 | 5.8 | 1.05 |
| ×0.5 | -8 K | thermo | 50.0–53.0 | 2 | 0 | 0 | 11.2 | 0.86 |
| ×0.5 | +0 K | fixed | 57.0–59.0 | 360 | 0 | 0 | 10.0 | 0.85 |
| ×0.5 | +0 K | thermo | 50.0–53.0 | 3 | 0 | 0 | 11.0 | 0.67 |
| ×0.5 | +8 K | fixed | 57.0–59.0 | 360 | 0 | 0 | 18.0 | 0.65 |
| ×0.5 | +8 K | thermo | 50.0–53.0 | 3 | 0 | 0 | 12.0 | 0.47 |
| ×1 | -8 K | fixed | 40.2–40.9 | 0 | 0 | 356 | 14.3 | 1.08 |
| ×1 | -8 K | thermo | 50.0–53.0 | 0 | 0 | 0 | 11.2 | 1.58 |
| ×1 | +0 K | fixed | 48.2–48.9 | 0 | 0 | 0 | 10.0 | 1.08 |
| ×1 | +0 K | thermo | 50.0–53.0 | 0 | 0 | 0 | 11.0 | 1.21 |
| ×1 | +8 K | fixed | 56.2–56.9 | 360 | 0 | 0 | 18.0 | 1.08 |
| ×1 | +8 K | thermo | 50.0–53.0 | 2 | 0 | 0 | 12.0 | 0.85 |
| ×2 | -8 K | fixed | 28.6–29.6 | 0 | 0 | 360 | 14.3 | 1.08 |
| ×2 | -8 K | thermo | 37.9–38.9 | 0 | 0 | 360 | 14.3 | 1.80 |
| ×2 | +0 K | fixed | 36.6–37.6 | 0 | 0 | 360 | 22.3 | 1.08 |
| ×2 | +0 K | thermo | 45.9–46.9 | 0 | 0 | 11 | 11.2 | 1.80 |
| ×2 | +8 K | fixed | 44.6–45.6 | 0 | 0 | 164 | 29.8 | 1.08 |
| ×2 | +8 K | thermo | 50.0–53.0 | 0 | 0 | 0 | 12.0 | 1.62 |

- **The fixed schedule only works for the nominal rig.**
  - When the rig loses less heat than modelled, or the room is warmer, the hot tank sits at 56–59 °C for the whole 6 h. That is above the MPC's 55 °C bound: only the 59 °C software clamp protects it, cycling.
  - When it loses more, or the room is colder, the tank falls under 45 °C at the pipe inlet. The Peltier is then gated off for hours, and the cold tank drifts to 14–30 °C.
- **The thermostat holds the hot tank at 50–53 °C and the cold tank at 11–12 °C in 8 of 9 cases.**
  - The 2–3 min above 55 °C come from the plan's own temperature at the moment of the cut-off, not from the fallback.
  - It uses less heater energy where the fixed schedule overheats, and more only where the tank needs it.
- **The one case it cannot hold is beyond the heater's capacity:** double losses in a room 8 K colder. A single 300 W heater can't keep the tank at 50 °C there. Both schedules then let the Peltier gate close; nothing unsafe happens.
- **No KSD301 trip in any case.**

**Decision.** The thermostat replaces the fixed placeholder in the firmware
(`firmware/stm32/node/app/control.c`, host tests in `test_control.c`), in the simulated STM32
(`rig_model.FALLBACK` / `FALLBACK_BANDS`) and in the spec (`docs/uart.md` §5.2).
`gateway/tests/test_uart_doc.py` checks that all three agree.

It adds no dependency:
- the bands use the readings the interlocks already need;
- a missing reading still holds its actuator at 0;
- in `remote` mode the setpoints apply as before.
