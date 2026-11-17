# Fixed plan vs MPC: PlantSim in-process

- Track: **PlantSim in-process**. Simulator: `PlantSim` from `origin/mayssam/integration` @ `28183cc`, files identical to the stack: **False**. Branch head `94415ce`.
- Keeper: EMULATED outside PlantSim (edge_ai.harness.KeeperEmulation).
- 24 h simulated from 2026-11-16T00:00:00Z (t0 = 1794787200), seed 7, 1 s physics, 5 s windows, decisions (MPC and fixed plan alike) every 300 s of simulated time (contract control.decision_period_s).
- Tariff: **PLACEHOLDER - not a STEG tariff**. Flat reference: FLAT reference tariff (1 per kWh) - shows how much of a saving comes only from the tariff's shape.
- Bands: hot T_top 40 degC (soft) to 55 degC (T_max_mpc, HARD: the plan stays under 54.5), cold 6-12 degC (soft).

| Run | Electricity Wh (total) | heater / pump_1 / chiller / pump_2 Wh | Cost, placeholder tariff | Cost, flat tariff | Time in band hot / cold | Largest violation hot / cold (K) | Max T_top degC | Emulated Q_cold Wh (KPI) |
|---|---|---|---|---|---|---|---|---|
| mpc, H 3 h, seasonal_naive | 4463 | 3999 / 86 / 291 / 86 | 0.883 | 4.463 | 100.0 % / 100.0 % | 0.00 / 0.00 | 54.32 (0 s above) | 2491 |

Pump energies are P_nominal x duty (the contract's estimated `P_pump`); heater and Peltier energies are PlantSim's true integrals. The emulated Q_cold is COP_used x Q_drive as signed by node 2's ESP32: a KPI, not optimised, and not cooling.

## mpc, H 3 h, seasonal_naive

- Duty mean (min-max): heater_1 0.56 (0.02-0.98), pump_1 0.60 (0.60-0.60), chiller_1 0.20 (0.00-1.00), pump_2 0.60 (0.60-0.60)
- STM32 interlock windows (5 s): {'heater_inhibit': 0, 'chiller_inhibit': 0, 'ksd301_open': 0}
- STM32 modes (5 s windows): {'esp32-01': {'remote': 17280}, 'esp32-02': {'remote': 17280}, 'esp32-03': {'remote': 17280}}
- Decisions 288, failures 0, keeper rejections 0
- MPC solve time (all pump_1 candidates): median 0.61 s, p95 0.68 s, max 0.72 s over 288 decisions
- Safety rules triggered (decisions): {'cutoff_forced_heater_off': 0, 'chiller_gated_step0': 0, 'above_ceiling_heater_off': 0}
- Planned slack used, max K: {'hot_lo': 0.0, 'drive_lo': 0.0, 'cold_hi': 0.0, 'cold_lo': 0.0}
- Stage 2 final estimates: {'UA_hot': 0.49888914633907294, 'UA_leg': 0.18975046823863434, 'UA_drive': 6.257125463672089, 'eta0': 0.705315084783415, 'eta_slope': 0.02018094644987352, 'UA_cold_eff': 0.503192132860698} (updates {'UA_hot': 1318, 'UA_drive': 1318, 'UA_leg': 1318, 'cold': 1321})
- Descaling alerts (edge_ai.health): none
