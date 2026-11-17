# REJECTED run (move-blocking 3): fixed plan vs MPC, PlantSim in-process

- Track: **PlantSim in-process**. Simulator: `PlantSim` from `origin/mayssam/multi-node` @ `b795ab6`, files identical to the stack: **True**. Branch head `478ca11`.
- Keeper: EMULATED outside PlantSim (edge_ai.harness.KeeperEmulation).
- 24 h simulated from 2026-11-16T00:00:00Z (t0 = 1794787200), seed 7, 1 s physics, 5 s windows, decisions (MPC and fixed plan alike) every 300 s of simulated time (contract control.decision_period_s).
- Tariff: **PLACEHOLDER - not a STEG tariff**. Flat reference: FLAT reference tariff (1 per kWh) - shows how much of a saving comes only from the tariff's shape.
- Bands (contract): hot T_top 40-58 degC, cold 6-12 degC.

| Run | Electricity Wh (total) | heater / pump_1 / chiller / pump_2 Wh | Cost, placeholder tariff | Cost, flat tariff | Time in band hot / cold | Largest violation hot / cold (K) | Emulated Q_cold Wh (KPI) |
|---|---|---|---|---|---|---|---|
| fixed | 5645 | 5184 / 86 / 288 / 86 | 1.129 | 5.645 | 100.0 % / 100.0 % | 0.00 / 0.00 | 3211 |
| mpc | 3838 | 3527 / 43 / 181 / 86 | 0.785 | 3.838 | 100.0 % / 56.0 % | 0.00 / 10.80 | 2209 |
| mpc (priors x1.3) | 3290 | 3068 / 43 / 92 / 86 | 0.735 | 3.290 | 100.0 % / 22.0 % | 0.00 / 10.80 | 1925 |
| mpc (priors x0.7) | 3785 | 3484 / 43 / 172 / 86 | 0.781 | 3.785 | 100.0 % / 52.4 % | 0.00 / 10.80 | 2182 |

Pump energies are P_nominal x duty (the contract's estimated `P_pump`); heater and Peltier energies are PlantSim's true integrals. The emulated Q_cold is COP_used x Q_drive as signed by node 2's ESP32: a KPI, not optimised, and not cooling.

## fixed (priors x1)

- Duty mean (min-max): heater_1 0.72 (0.72-0.72), pump_1 0.60 (0.60-0.60), chiller_1 0.20 (0.20-0.20), pump_2 0.60 (0.60-0.60)
- STM32 interlock windows (5 s): {'heater_inhibit': 0, 'chiller_inhibit': 0, 'ksd301_open': 0}
- STM32 modes (5 s windows): {'esp32-01': {'remote': 17280}, 'esp32-02': {'remote': 17280}, 'esp32-03': {'remote': 17280}}
- Decisions 288, failures 0, keeper rejections 0
- MPC solve time: n/a (fixed plan, no solver)
- Safety rules triggered (decisions): {'cutoff_forced_heater_off': 0, 'chiller_gated_step0': 0}
- Planned slack used, max K: {}
- Stage 2 final estimates: {'UA_hot': 0.4998958825089691, 'UA_leg': 0.18953573167927137, 'UA_drive': 6.500747015228133, 'K_mix': 2.0, 'heater_to_top': 0.7, 'eta0': 0.7002338318101609, 'eta_slope': 0.054484090581515154, 'UA_cold_eff': 0.125} (updates {'UA_hot': 1328, 'UA_drive': 1328, 'UA_leg': 1328, 'cold': 1328})

## mpc (priors x1)

- Duty mean (min-max): heater_1 0.49 (0.00-1.00), pump_1 0.30 (0.30-0.30), chiller_1 0.13 (0.00-1.00), pump_2 0.60 (0.60-0.60)
- STM32 interlock windows (5 s): {'heater_inhibit': 0, 'chiller_inhibit': 8284, 'ksd301_open': 0}
- STM32 modes (5 s windows): {'esp32-01': {'remote': 17280}, 'esp32-02': {'remote': 17280}, 'esp32-03': {'remote': 17280}}
- Decisions 288, failures 0, keeper rejections 0
- MPC solve time (all pump_1 candidates): median 1.14 s, p95 1.41 s, max 3.03 s over 288 decisions
- Safety rules triggered (decisions): {'cutoff_forced_heater_off': 0, 'chiller_gated_step0': 137}
- Planned slack used, max K: {'hot_hi': 0.0, 'hot_lo': 0.0, 'cold_hi': 11.177985552793473, 'cold_lo': 0.0}
- Stage 2 final estimates: {'UA_hot': 0.49958391370414335, 'UA_leg': 0.1896131421408802, 'UA_drive': 6.500612372898968, 'K_mix': 2.0, 'heater_to_top': 0.7, 'eta0': 0.685916270282974, 'eta_slope': 0.018483414354410848, 'UA_cold_eff': 0.5099584782851978} (updates {'UA_hot': 1297, 'UA_drive': 1297, 'UA_leg': 1297, 'cold': 1265})

## mpc (priors x1.3)

- Duty mean (min-max): heater_1 0.43 (0.00-1.00), pump_1 0.30 (0.30-0.30), chiller_1 0.06 (0.00-1.00), pump_2 0.60 (0.60-0.60)
- STM32 interlock windows (5 s): {'heater_inhibit': 0, 'chiller_inhibit': 13924, 'ksd301_open': 0}
- STM32 modes (5 s windows): {'esp32-01': {'remote': 17280}, 'esp32-02': {'remote': 17280}, 'esp32-03': {'remote': 17280}}
- Decisions 288, failures 0, keeper rejections 0
- MPC solve time (all pump_1 candidates): median 1.23 s, p95 1.57 s, max 2.35 s over 288 decisions
- Safety rules triggered (decisions): {'cutoff_forced_heater_off': 0, 'chiller_gated_step0': 231}
- Planned slack used, max K: {'hot_hi': 0.0, 'hot_lo': 0.0, 'cold_hi': 11.178329905185166, 'cold_lo': 0.0}
- Stage 2 final estimates: {'UA_hot': 0.4995435754409346, 'UA_leg': 0.18961228673250408, 'UA_drive': 6.50062841005575, 'K_mix': 2.0, 'heater_to_top': 0.7, 'eta0': 0.6953985773291311, 'eta_slope': 0.019156745091557768, 'UA_cold_eff': 0.5117519057041331} (updates {'UA_hot': 1306, 'UA_drive': 1306, 'UA_leg': 1306, 'cold': 1301})

## mpc (priors x0.7)

- Duty mean (min-max): heater_1 0.48 (0.00-1.00), pump_1 0.30 (0.30-0.30), chiller_1 0.12 (0.00-1.00), pump_2 0.60 (0.60-0.60)
- STM32 interlock windows (5 s): {'heater_inhibit': 0, 'chiller_inhibit': 8824, 'ksd301_open': 0}
- STM32 modes (5 s windows): {'esp32-01': {'remote': 17280}, 'esp32-02': {'remote': 17280}, 'esp32-03': {'remote': 17280}}
- Decisions 288, failures 0, keeper rejections 0
- MPC solve time (all pump_1 candidates): median 1.52 s, p95 2.47 s, max 4.15 s over 288 decisions
- Safety rules triggered (decisions): {'cutoff_forced_heater_off': 0, 'chiller_gated_step0': 147}
- Planned slack used, max K: {'hot_hi': 0.0, 'hot_lo': 0.0, 'cold_hi': 11.17810427656281, 'cold_lo': 0.0}
- Stage 2 final estimates: {'UA_hot': 0.49955375649690026, 'UA_leg': 0.18961102102475152, 'UA_drive': 6.500626891038265, 'K_mix': 2.0, 'heater_to_top': 0.7, 'eta0': 0.6905977161883683, 'eta_slope': 0.018785409186334142, 'UA_cold_eff': 0.5105843740892635} (updates {'UA_hot': 1304, 'UA_drive': 1304, 'UA_leg': 1304, 'cold': 1286})
