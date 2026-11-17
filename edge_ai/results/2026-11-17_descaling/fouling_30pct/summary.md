# Fixed plan vs MPC: PlantSim in-process

- Track: **PlantSim in-process**. Simulator: `PlantSim` from `origin/mayssam/integration` @ `28183cc`, files identical to the stack: **False**. Branch head `94415ce`.
- Keeper: EMULATED outside PlantSim (edge_ai.harness.KeeperEmulation).
- 36 h simulated from 2026-11-16T00:00:00Z (t0 = 1794787200), seed 7, 1 s physics, 5 s windows, decisions (MPC and fixed plan alike) every 300 s of simulated time (contract control.decision_period_s).
- Tariff: **PLACEHOLDER - not a STEG tariff**. Flat reference: FLAT reference tariff (1 per kWh) - shows how much of a saving comes only from the tariff's shape.
- Bands: hot T_top 40 degC (soft) to 55 degC (T_max_mpc, HARD: the plan stays under 54.5), cold 6-12 degC (soft).

| Run | Electricity Wh (total) | heater / pump_1 / chiller / pump_2 Wh | Cost, placeholder tariff | Cost, flat tariff | Time in band hot / cold | Largest violation hot / cold (K) | Max T_top degC | Emulated Q_cold Wh (KPI) |
|---|---|---|---|---|---|---|---|---|
| fixed | 8176 | 7485 / 130 / 432 / 130 | 1.546 | 8.176 | 34.2 % / 100.0 % | 4.00 / 0.00 | 59.00 (85225 s above) | 4543 |
| mpc, H 3 h | 6055 | 5357 / 130 / 438 / 130 | 1.129 | 6.055 | 100.0 % / 100.0 % | 0.00 / 0.00 | 54.56 (0 s above) | 3274 |

Pump energies are P_nominal x duty (the contract's estimated `P_pump`); heater and Peltier energies are PlantSim's true integrals. The emulated Q_cold is COP_used x Q_drive as signed by node 2's ESP32: a KPI, not optimised, and not cooling.

## fixed

- Duty mean (min-max): heater_1 0.69 (0.00-0.72), pump_1 0.60 (0.60-0.60), chiller_1 0.20 (0.20-0.20), pump_2 0.60 (0.60-0.60)
- STM32 interlock windows (5 s): {'heater_inhibit': 974, 'chiller_inhibit': 0, 'ksd301_open': 0}
- STM32 modes (5 s windows): {'esp32-01': {'remote': 25920}, 'esp32-02': {'remote': 25920}, 'esp32-03': {'remote': 25920}}
- Decisions 432, failures 0, keeper rejections 0
- MPC solve time: n/a (fixed plan, no solver)
- Safety rules triggered (decisions): {'cutoff_forced_heater_off': 0, 'chiller_gated_step0': 0, 'above_ceiling_heater_off': 0}
- Planned slack used, max K: {}
- Stage 2 final estimates: {'UA_hot': 0.5130132818688, 'UA_leg': 0.1895144579470314, 'UA_drive': 4.642163250778457, 'eta0': 0.7022038753368766, 'eta_slope': 0.020195576476893243, 'UA_cold_eff': 0.5000753484604905} (updates {'UA_hot': 1741, 'UA_drive': 1741, 'UA_leg': 1741, 'cold': 1992})
- Descaling alerts (edge_ai.health): [{'h': 22.5, 'state': 'raised', 'drop_pct': 15.7, 'true_drop_pct': 18.1, 'slope_ci95': [-1.833, -1.8185]}]

## mpc, H 3 h

- Duty mean (min-max): heater_1 0.50 (0.00-1.00), pump_1 0.60 (0.60-0.60), chiller_1 0.20 (0.00-1.00), pump_2 0.60 (0.60-0.60)
- STM32 interlock windows (5 s): {'heater_inhibit': 0, 'chiller_inhibit': 0, 'ksd301_open': 0}
- STM32 modes (5 s windows): {'esp32-01': {'remote': 25920}, 'esp32-02': {'remote': 25920}, 'esp32-03': {'remote': 25920}}
- Decisions 432, failures 0, keeper rejections 0
- MPC solve time (all pump_1 candidates): median 0.59 s, p95 0.66 s, max 0.73 s over 432 decisions
- Safety rules triggered (decisions): {'cutoff_forced_heater_off': 0, 'chiller_gated_step0': 0, 'above_ceiling_heater_off': 0}
- Planned slack used, max K: {'hot_lo': 0.0, 'drive_lo': 0.0, 'cold_hi': 0.0, 'cold_lo': 0.0}
- Stage 2 final estimates: {'UA_hot': 0.5008162940512485, 'UA_leg': 0.18820403082155038, 'UA_drive': 4.525321438242763, 'eta0': 0.7002156053639078, 'eta_slope': 0.02007379400527673, 'UA_cold_eff': 0.499707574023764} (updates {'UA_hot': 1972, 'UA_drive': 1972, 'UA_leg': 1972, 'cold': 1977})
- Descaling alerts (edge_ai.health): [{'h': 22.5, 'state': 'raised', 'drop_pct': 15.7, 'true_drop_pct': 18.1, 'slope_ci95': [-1.8363, -1.8161]}]
