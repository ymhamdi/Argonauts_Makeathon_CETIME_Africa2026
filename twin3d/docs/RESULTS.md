# Results (18 Nov 2026)

**Stack:** `main` @ `6ea14bc`. **twin3d:** branch `mhamdi/twin3d` @ `e4449c9`. Windows 11, Python 3.12, RTX 5050.
Exact commands and figures: `summary.json`.

## The twin adds zero physics

`tests/test_zero_physics.py` runs the in-process source and `edge_ai.harness.run("mpc", 1 h, seed 7)` on the
same commit:

| Check | Result |
|---|---|
| 60 rows × 9 values (4 hot layers, cold tank, 4 applied duties), every 60 s | **540 / 540 identical, max \|diff\| = 0.0** |
| Heater energy over the hour | twin3d 152.73293616928046 Wh, harness 152.73293616928012 Wh (summation order only) |
| Energy balance, \|in − (stored + lost + sent)\| / in, 1 h with 12 plan changes | **1.2 × 10⁻¹⁴** (bar: 10⁻³) |
| Decisions | 12, 0 failures |

## Scenarios (`twin3d bench`, headless)

| Scenario | Assertion | Result |
|---|---|---|
| `main` | both boards in `local_fallback` during the keeper outage (7300–8650 s) | PASS |
| | T_top ≤ 55 °C under the MPC (0–7200 s) | PASS, max 53.55 °C |
| | T_top ≤ 53.5 °C on the fallback thermostat | PASS, max 53.01 °C (cuts at 53) |
| | back to `remote` after the outage | PASS |
| | `twin_drift` raised for a 1.2 °C twin bias, no `twin_divergence` | PASS: raised on T_top / T_upper (residual ≈ 1.7 °C), 0 divergence |
| | a signed packet edited after signing is rejected | PASS, `bad_sig` |
| `netcut` | site2 `remote` until 345 s; `local_fallback` from 355 s (last keep-alive at 290 s + 60 s) | PASS |
| | site1 unaffected; site2 back to `remote` | PASS |
| `divergence` | twin biased +4 °C: no alert before, `twin_divergence` raised within 40 s, cleared after the bias | PASS |
| `sensor_dropout` | heater duty 0 while the T_top probe reads missing | PASS |
| `last_line_of_defence` | heater forced to 100 %, software clamp lifted: the KSD301 opens at 60 °C and re-closes | PASS: opens at 785 s, max T_top 60.01 °C, re-closes at 3740 s |

## Industrial-scale plant (`factory`, sizing assumptions)

The scaled contract passes the stack's validator (13 machines overridden). Over 12 h (seed 7, MPC), all 6 assertions pass:

| Measured | Value |
|---|---|
| Buffer T_top under the MPC | held at 46.9 °C (ceiling 55; the MPC rides the Peltier gate's floor, 46.8) |
| Cold store | pulled from 18.0 °C into its band in ~4 h, then ≤ 11.7 °C |
| Typical operation | CHP ~143 kW (duty 0.57), loop 240 L/min, chiller generator ~140 kW, émulé Q_cold ~100 kW |
| Controller lost 30 min at 6 h | both controllers in `local_fallback` from 21 650 s (last keep-alive 21 590 s + 60 s), back to `remote` |
| Twin | no false divergence; CUSUM S/h 0.0 |
| Energy balance over 8 h | 5.9 × 10⁻¹⁴ |
| MPC solve per decision | 0.4–0.8 s |
| Bake speed | 12 simulated h in 108 s |

## Tests

`cd twin3d; .venv\Scripts\python.exe -m pytest -q`: 12 tests (11 passed in 90 s before `divergence` was added; `divergence` passes in `bench`) (with the scenario runs; measured while a render was running).
They cover the zero-physics and energy-balance checks, contract coverage, labels, the bake / load round
trip, and colours + SOC equal to the dashboard's `store.js` (run with node). `ruff check`: clean.

## Performance

| | Measured |
|---|---|
| Bake (in-process, MPC every 300 s) | 3.6 simulated h in 36–40 s: **≈ 6 sim-h per wall-minute** |
| twin3d's observers (twin monitor, signing, Merkle) | +18 % over the bare harness (13.8 s vs 11.7 s per simulated hour) |
| Render, 1080p, GPU, supersampling 1.5× | **0.8 FPS** (bottleneck: PyBullet's non-numpy image readback) |
| 75 s main video (2250 frames) | ≈ 47 min |

## Media (`twin3d/media/`, not in git)

- `main_fr.mp4`: 1080p30, 75 s, French captions.
- `stills/`: 4K stills (3840 × 2160).
