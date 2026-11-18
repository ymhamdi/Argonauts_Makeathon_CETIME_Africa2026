# Limits (honest list, 18 Nov 2026 evening version)

The twin is built in one evening on the brief's design. **What it shows is the stack's own code
running, nothing invented.** What follows is what it does not do yet, or does only approximately.

## What it shows, and how far to trust it

| Shown | Comes from | Trust |
|---|---|---|
| Tank layers, cold tank, pipe flow, duties, modes, interlocks | `PlantSim` (`rig_model.Rig` / `Stm32`) via the in-process source | **Exact:** identical to `edge_ai.harness`, 60 rows of 1 h compared to the last digit (`tests/test_zero_physics.py`) |
| Values in the cards, probe and meter labels | the signed 5 s window (`PlantSim.window`), labelled by the contract (measured / estimated / émulé (loi COP) / SIMULÉ) | as signed; between two windows, the 3D temperatures are interpolated linearly for display only |
| Water colour along `pipe_12` | `rig_model.Rig.loop` with the leg's `UA_leg` scaled to the fraction travelled | the model's own law |
| Planifier (T_top / T_drive / T_cold over 3 h) | `Decision.plan.T_pred`; T_drive through `edge_ai.rig.loop_coeffs` | the MPC's own prediction, not a measurement |
| Twin, CUSUM bars, alerts | `argogw.twin.TwinMonitor` on every window | the gateway's own code |
| Proof card | envelopes signed and verified with `argosec` (Ed25519), Merkle roots with `argosec.merkle` | see "Proof layer" below |
| Colours, SOC | the dashboard's `store.js` formulas | equal to the JS (`tests/test_seam.py`, run with node) |

## Not built tonight

- **Live mode** (the dashboard `/ws` source): everything runs in-process or from a baked timeline.
- **English video:** the HUD and captions support `--lang en`, but only the French video is rendered (≈ 47 min per render).
- **Interactive mode:** no free camera, pause, speed control or click-to-inspect. Videos and stills only.
- **Scenarios** missing from the brief:
  - `demo1_fixed_vs_mpc` (split screen);
  - `keeper_stop` on its own (covered by `main`);
  - `fallback_twin_side_effect`: fixed on `main` (`bfe4b38`), so it can't be reproduced without patching stack code;
  - `tamper` and `overclaim` as their own clips (tamper is in `main`, overclaim is not);
  - `divergence` (`drift` is in `main`);
  - `fouling` (`edge_ai/health.py` is not on `main`).
- **Visual items** missing from the brief: the emulated thermal camera (PiP), residual colouring on the twin's parts, the exchanger shimmer and Peltier frost, the limit lines on the tank (the 55 °C ceiling is on the Planifier chart, the 59 / 60 °C limits in the cards), the pipe_12 settlement display (E_sent vs E_received, ok / mismatch / unmetered).
- **Planned duty bars over the horizon:** `Plan` exposes the step-0 duties only. The Planifier panel shows those, plus the predicted temperatures.
- **Firmware-in-the-loop:** the boards are `rig_model.Stm32`, the firmware's simulated twin. They are proven identical to `control.c` by `firmware/tests/sil/test_fwnode.py`, but the SIL binary isn't used here.
- **Factory scale (M8).**

## Proof layer: what it is and is not

- **What it is:**
  - every machine's window is signed with an **ephemeral dev key** (seeded, never a real device key) and verified with `argosec.envelope.verify_envelope`;
  - the Merkle root of each 60 s period is computed over the envelopes with `argosec.merkle`;
  - the tamper event alters a signed envelope, and the stack's verifier rejects it (`bad_sig`).
- **What it is not:**
  - not the gateway's record / batch format;
  - **nothing is anchored on Hedera** (labelled "locale, non ancrée");
  - no HashScan link;
  - the kid ↔ device, replay and clock checks are not shown;
  - not `security/verify.py` recomputing a database.

## Approximations

- **Geometry:** procedural and approximate. Only the volumes (hot 2 L, cold 1 L) come from the contract; every other dimension is a guess (`configs/scene.yaml`).
- **Particles:** their speed ∝ the flow in L/min (`particles.speed_scale`). It's a visual cue, not the water's real velocity.
- **Heater glow, fins, Peltier plate:** brightness ∝ duty, Q_drive and the Peltier's real cooling. Qualitative.
- **Forecaster:** persistence, as in the planner (labelled; the GRU is not trained on this input).
- **Rendering:** PyBullet's GL renderer has no anti-aliasing, so frames are rendered 1.5× larger and downscaled. The software renderer (`--software`) has no transparency.
- **Speed:** 0.8 FPS at 1080p, because this PyBullet wheel returns images as Python tuples (numpy disabled).
