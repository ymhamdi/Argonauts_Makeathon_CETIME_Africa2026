# Fixed plan vs MPC: PlantSim in-process

- Track: **PlantSim in-process**. Simulator: `PlantSim` from `origin/mayssam/integration` @ `2a1988e`, files identical to the stack: **True**. Branch head `8c1ee92`. (Provenance recomputed after the run: the harness first compared with `origin/main`, which still has the v3 simulator; the run used the v4 files, identical to the ref above.)
- Keeper: EMULATED outside PlantSim (edge_ai.harness.KeeperEmulation).
- 24 h simulated from 2026-11-16T00:00:00Z (t0 = 1794787200), seed 7, 1 s physics, 5 s windows, decisions (MPC and fixed plan alike) every 300 s of simulated time (contract control.decision_period_s).
- Tariff: **PLACEHOLDER - not a STEG tariff**. Flat reference: FLAT reference tariff (1 per kWh) - shows how much of a saving comes only from the tariff's shape.
- Bands: hot T_top 40 degC (soft) to 55 degC (T_max_mpc, HARD: the plan stays under 54.5), cold 6-12 degC (soft).

| Run | Electricity Wh (total) | heater / pump_1 / chiller / pump_2 Wh | Cost, placeholder tariff | Cost, flat tariff | Time in band hot / cold | Largest violation hot / cold (K) | Max T_top degC | Emulated Q_cold Wh (KPI) |
|---|---|---|---|---|---|---|---|---|
| fixed | 5645 | 5184 / 86 / 288 / 86 | 1.129 | 5.645 | 100.0 % / 100.0 % | 0.00 / 0.00 | 54.00 (0 s above) | 3212 |
| mpc | 4463 | 3999 / 86 / 291 / 86 | 0.883 | 4.463 | 100.0 % / 100.0 % | 0.00 / 0.00 | 54.33 (0 s above) | 2491 |
| mpc (priors x1.3) | 4464 | 4001 / 86 / 291 / 86 | 0.884 | 4.464 | 100.0 % / 100.0 % | 0.00 / 0.00 | 54.33 (0 s above) | 2492 |

Pump energies are P_nominal x duty (the contract's estimated `P_pump`); heater and Peltier energies are PlantSim's true integrals. The emulated Q_cold is COP_used x Q_drive as signed by node 2's ESP32: a KPI, not optimised, and not cooling.

## fixed (priors x1)

- Duty mean (min-max): heater_1 0.72 (0.72-0.72), pump_1 0.60 (0.60-0.60), chiller_1 0.20 (0.20-0.20), pump_2 0.60 (0.60-0.60)
- STM32 interlock windows (5 s): {'heater_inhibit': 0, 'chiller_inhibit': 0, 'ksd301_open': 0}
- STM32 modes (5 s windows): {'esp32-01': {'remote': 17280}, 'esp32-02': {'remote': 17280}, 'esp32-03': {'remote': 17280}}
- Decisions 288, failures 0, keeper rejections 0
- MPC solve time: n/a (fixed plan, no solver)
- Safety rules triggered (decisions): {'cutoff_forced_heater_off': 0, 'chiller_gated_step0': 0, 'above_ceiling_heater_off': 0}
- Planned slack used, max K: {}
- Stage 2 final estimates: {'UA_hot': 0.4990024662784656, 'UA_leg': 0.18981018908216446, 'UA_drive': 6.257233823132705, 'eta0': 0.6928545838874721, 'eta_slope': 0.019997341080435126, 'UA_cold_eff': 0.49225529773548443} (updates {'UA_hot': 1328, 'UA_drive': 1328, 'UA_leg': 1328, 'cold': 1328})

## mpc (priors x1)

- Duty mean (min-max): heater_1 0.56 (0.02-0.98), pump_1 0.60 (0.60-0.60), chiller_1 0.20 (0.00-1.00), pump_2 0.60 (0.60-0.60)
- STM32 interlock windows (5 s): {'heater_inhibit': 0, 'chiller_inhibit': 0, 'ksd301_open': 0}
- STM32 modes (5 s windows): {'esp32-01': {'remote': 17280}, 'esp32-02': {'remote': 17280}, 'esp32-03': {'remote': 17280}}
- Decisions 288, failures 0, keeper rejections 0
- MPC solve time (all pump_1 candidates): median 0.55 s, p95 0.80 s, max 0.87 s over 288 decisions
- Safety rules triggered (decisions): {'cutoff_forced_heater_off': 0, 'chiller_gated_step0': 0, 'above_ceiling_heater_off': 0}
- Planned slack used, max K: {'hot_lo': 0.0, 'drive_lo': 0.0, 'cold_hi': 0.0, 'cold_lo': 0.0}
- Stage 2 final estimates: {'UA_hot': 0.4988325845506689, 'UA_leg': 0.1898060260518764, 'UA_drive': 6.257133162524723, 'eta0': 0.7058776565127898, 'eta_slope': 0.02021643434796551, 'UA_cold_eff': 0.5033593914523171} (updates {'UA_hot': 1318, 'UA_drive': 1318, 'UA_leg': 1318, 'cold': 1321})

## mpc (priors x1.3)

- Duty mean (min-max): heater_1 0.56 (0.02-0.98), pump_1 0.60 (0.60-0.60), chiller_1 0.20 (0.00-1.00), pump_2 0.60 (0.60-0.60)
- STM32 interlock windows (5 s): {'heater_inhibit': 0, 'chiller_inhibit': 0, 'ksd301_open': 0}
- STM32 modes (5 s windows): {'esp32-01': {'remote': 17280}, 'esp32-02': {'remote': 17280}, 'esp32-03': {'remote': 17280}}
- Decisions 288, failures 0, keeper rejections 0
- MPC solve time (all pump_1 candidates): median 0.56 s, p95 0.72 s, max 0.83 s over 288 decisions
- Safety rules triggered (decisions): {'cutoff_forced_heater_off': 0, 'chiller_gated_step0': 0, 'above_ceiling_heater_off': 0}
- Planned slack used, max K: {'hot_lo': 0.0, 'drive_lo': 0.0, 'cold_hi': 0.0, 'cold_lo': 0.0}
- Stage 2 final estimates: {'UA_hot': 0.4988321337750302, 'UA_leg': 0.18978692185551999, 'UA_drive': 6.257134774552406, 'eta0': 0.7058558922672895, 'eta_slope': 0.02021599142117645, 'UA_cold_eff': 0.5033417843403789} (updates {'UA_hot': 1317, 'UA_drive': 1317, 'UA_leg': 1317, 'cold': 1321})
