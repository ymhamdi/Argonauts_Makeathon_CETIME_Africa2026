# Fixed plan vs MPC: PlantSim in-process

- Track: **PlantSim in-process**. Simulator: `PlantSim` from `origin/mayssam/multi-node` @ `b795ab6`, files identical to the stack: **True**. Branch head `a779727`.
- Keeper: EMULATED outside PlantSim (edge_ai.harness.KeeperEmulation).
- 48 h simulated from 2026-11-16T00:00:00Z (t0 = 1794787200), seed 7, 1 s physics, 5 s windows, decisions (MPC and fixed plan alike) every 300 s of simulated time (contract control.decision_period_s).
- Tariff: **PLACEHOLDER - not a STEG tariff**. Flat reference: FLAT reference tariff (1 per kWh) - shows how much of a saving comes only from the tariff's shape.
- Bands (contract): hot T_top 40-55 degC, cold 6-12 degC.

| Run | Electricity Wh (total) | heater / pump_1 / chiller / pump_2 Wh | Cost, placeholder tariff | Cost, flat tariff | Time in band hot / cold | Largest violation hot / cold (K) | K·h outside band hot / cold | Heater Wh in peak | Emulated Q_cold Wh (KPI) |
|---|---|---|---|---|---|---|---|---|---|
| fixed | 11290 | 10368 / 173 / 576 / 173 | 2.258 | 11.290 | 100.0 % / 100.0 % | 0.00 / 0.00 | 0.000 / 0.000 | 2592 | 6421 |
| mpc | 7698 | 7026 / 86 / 413 / 173 | 1.542 | 7.698 | 100.0 % / 52.4 % | 0.00 / 11.08 | 0.000 / 223.366 | 1745 | 4369 |
| mpc:seasonal_naive | 7700 | 7031 / 86 / 410 / 173 | 1.542 | 7.700 | 100.0 % / 52.4 % | 0.00 / 11.08 | 0.000 / 223.366 | 1748 | 4372 |
| mpc:gru | 7661 | 7006 / 86 / 396 / 173 | 1.521 | 7.661 | 100.0 % / 51.2 % | 0.00 / 11.08 | 0.000 / 229.435 | 1716 | 4356 |

Pump energies are P_nominal x duty (the contract's estimated `P_pump`); heater and Peltier energies are PlantSim's true integrals. The emulated Q_cold is COP_used x Q_drive as signed by node 2's ESP32: a KPI, not optimised, and not cooling.

## fixed (priors x1)

- Duty mean (min-max): heater_1 0.72 (0.72-0.72), pump_1 0.60 (0.60-0.60), chiller_1 0.20 (0.20-0.20), pump_2 0.60 (0.60-0.60)
- STM32 interlock windows (5 s): {'heater_inhibit': 0, 'chiller_inhibit': 0, 'ksd301_open': 0}
- STM32 modes (5 s windows): {'esp32-01': {'remote': 34560}, 'esp32-02': {'remote': 34560}, 'esp32-03': {'remote': 34560}}
- Decisions 576, failures 0, keeper rejections 0
- MPC solve time: n/a (fixed plan, no solver)
- Safety rules triggered (decisions): {'cutoff_forced_heater_off': 0, 'chiller_gated_step0': 0}
- Planned slack used, max K: {}
- Stage 2 final estimates: {'UA_hot': 0.5000403693998765, 'UA_leg': 0.1910228845379351, 'UA_drive': 6.498762510080581, 'K_mix': 2.0, 'heater_to_top': 0.7, 'eta0': 0.7000320341164107, 'eta_slope': 0.08, 'UA_cold_eff': 0.125} (updates {'UA_hot': 2657, 'UA_drive': 2657, 'UA_leg': 2657, 'cold': 2657})

## mpc (priors x1)

- Duty mean (min-max): heater_1 0.49 (0.00-1.00), pump_1 0.30 (0.30-0.30), chiller_1 0.14 (0.00-1.00), pump_2 0.60 (0.60-0.60)
- STM32 interlock windows (5 s): {'heater_inhibit': 0, 'chiller_inhibit': 16680, 'ksd301_open': 0}
- STM32 modes (5 s windows): {'esp32-01': {'remote': 34560}, 'esp32-02': {'remote': 34560}, 'esp32-03': {'remote': 34560}}
- Decisions 576, failures 0, keeper rejections 0
- MPC solve time (all pump_1 candidates): median 1.35 s, p95 1.76 s, max 2.21 s over 576 decisions
- Safety rules triggered (decisions): {'cutoff_forced_heater_off': 0, 'chiller_gated_step0': 322}
- Planned slack used, max K: {'hot_hi': 0.0, 'hot_lo': 0.0, 'cold_hi': 12.612884043498568, 'cold_lo': 0.0}
- Stage 2 final estimates: {'UA_hot': 0.4985097941073264, 'UA_leg': 0.19058626572983456, 'UA_drive': 6.499705052197872, 'K_mix': 2.0, 'heater_to_top': 0.7, 'eta0': 0.7010458278822067, 'eta_slope': 0.019945086118712804, 'UA_cold_eff': 0.5037135078217456} (updates {'UA_hot': 2433, 'UA_drive': 2433, 'UA_leg': 2433, 'cold': 2394})

## mpc:seasonal_naive (priors x1)

- Duty mean (min-max): heater_1 0.49 (0.00-1.00), pump_1 0.30 (0.30-0.30), chiller_1 0.14 (0.00-1.00), pump_2 0.60 (0.60-0.60)
- STM32 interlock windows (5 s): {'heater_inhibit': 0, 'chiller_inhibit': 16681, 'ksd301_open': 0}
- STM32 modes (5 s windows): {'esp32-01': {'remote': 34560}, 'esp32-02': {'remote': 34560}, 'esp32-03': {'remote': 34560}}
- Decisions 576, failures 0, keeper rejections 0
- MPC solve time (all pump_1 candidates): median 1.19 s, p95 1.62 s, max 2.02 s over 576 decisions
- Safety rules triggered (decisions): {'cutoff_forced_heater_off': 0, 'chiller_gated_step0': 301}
- Planned slack used, max K: {'hot_hi': 0.0, 'hot_lo': 0.0, 'cold_hi': 12.58062392331177, 'cold_lo': 0.0}
- Stage 2 final estimates: {'UA_hot': 0.49958635486104347, 'UA_leg': 0.1905363639591295, 'UA_drive': 6.499765706804379, 'K_mix': 2.0, 'heater_to_top': 0.7, 'eta0': 0.7008464693299147, 'eta_slope': 0.02002587432972526, 'UA_cold_eff': 0.5011057755047963} (updates {'UA_hot': 2507, 'UA_drive': 2507, 'UA_leg': 2507, 'cold': 2478})

## mpc:gru (priors x1)

- Duty mean (min-max): heater_1 0.49 (0.00-1.00), pump_1 0.30 (0.30-0.30), chiller_1 0.14 (0.00-1.00), pump_2 0.60 (0.60-0.60)
- STM32 interlock windows (5 s): {'heater_inhibit': 0, 'chiller_inhibit': 17108, 'ksd301_open': 0}
- STM32 modes (5 s windows): {'esp32-01': {'remote': 34560}, 'esp32-02': {'remote': 34560}, 'esp32-03': {'remote': 34560}}
- Decisions 576, failures 0, keeper rejections 0
- MPC solve time (all pump_1 candidates): median 1.24 s, p95 1.70 s, max 1.93 s over 576 decisions
- Safety rules triggered (decisions): {'cutoff_forced_heater_off': 0, 'chiller_gated_step0': 299}
- Planned slack used, max K: {'hot_hi': 0.0, 'hot_lo': 0.0, 'cold_hi': 12.581738929122107, 'cold_lo': 0.0}
- Stage 2 final estimates: {'UA_hot': 0.4993782041607885, 'UA_leg': 0.19054147319528414, 'UA_drive': 6.499756629625249, 'K_mix': 2.0, 'heater_to_top': 0.7, 'eta0': 0.7011002918541063, 'eta_slope': 0.0200302653203726, 'UA_cold_eff': 0.5014228220649781} (updates {'UA_hot': 2540, 'UA_drive': 2540, 'UA_leg': 2540, 'cold': 2516})
