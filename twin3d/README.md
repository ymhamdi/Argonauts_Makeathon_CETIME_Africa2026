# twin3d: a 3D digital twin of the ARGONAUTS rig

A 3D view of the rig that **runs the stack's own code**:
- the plant model (`rig_model` through `PlantSim`);
- the MPC planner (`edge_ai`);
- the STM32 modes and interlocks;
- the twin monitor (`argogw.twin`);
- the signing and Merkle code (`argosec`).

The 3D engine (PyBullet) adds **zero physics**: it only draws what `SceneState` says. The
test that keeps this true: the in-process source gives **exactly** the numbers of
`edge_ai.harness`.

![main video still](docs/img/main_still.png)

## Quick start (Windows, PowerShell, from the repo root)

```powershell
$env:UV_LINK_MODE="copy"; uv venv --python 3.12 twin3d\.venv; uv pip install --python twin3d\.venv\Scripts\python.exe -e ".\security[tools]" -e .\gateway -e .\edge_ai -e ".\twin3d[test]"
twin3d\.venv\Scripts\twin3d.exe run --scenario main     # bake (~40 s) + render (GPU window, ~47 min) -> twin3d\media\main_fr.mp4
twin3d\.venv\Scripts\twin3d.exe bench                    # every scenario's assertions, headless (~3 min)
```

**While a render runs, keep the PyBullet window visible (not minimised).** A minimised window makes the GPU return black frames; the renderer now waits up to 30 s, then stops with a resumable message (`--from-frame N`, then `twin3d join --parts a.mp4,b.mp4 --out full.mp4`).

## Industrial-scale plant, interactive

```powershell
twin3d\.venv\Scripts\twin3d.exe play --scenario factory     # 3D window (mouse: orbit / zoom / pan; keys + / - speed, space pause, q quit) + HUD window
twin3d\.venv\Scripts\twin3d.exe play --scenario main        # the rig itself, interactively
```

**What it is.** A dairy plant: CHP heat → a 20 m³ buffer → an absorption chiller's generator → a 10 m³
chilled-water store carrying the process load. It runs on **the same stack code as the rig**:
- the contract's capacities are scaled from `configs/factory/sizing.yaml` and checked by the stack's own validator;
- the same `PlantSim`, MPC, STM32 logic and twin monitor run on it.

**What to tell the jury.**
- Every number is labelled **SIMULATION DE DIMENSIONNEMENT**: sizing assumptions, not measurements.
- The temperature levels stay the rig's (the control logic is built on them).
- The cold side is the rig's Peltier law scaled, not an absorption-chiller model; the chiller's cold is émulé (loi COP).

Other commands:
- `twin3d bake --scenario X`: simulate only.
- `twin3d render --scenario X --lang en`: render an already baked timeline, in English.
- `twin3d stills --scenario main --at 3,26,47`: 4K stills.
- `cd twin3d; .venv\Scripts\python.exe -m pytest -q`: the tests (~80 s).

## How it works

```mermaid
flowchart LR
  STACK["stack code (imported):<br/>contract · PlantSim · edge_ai Planner + KeeperEmulation ·<br/>argogw.twin · argosec"] --> IP["InProcess source<br/>(harness loop, same order)"]
  IP --> BK["bake: build/&lt;id&gt;.timeline.json.gz"]
  BK --> SS["SceneState per 5 s window<br/>(values + labels, modes, plan, CUSUM, proof)"]
  SS --> RE["PyBullet GPU scene"]
  SS --> HUD["HUD: Prévoir · Planifier · Agir,<br/>site cards, twin, proof"]
  RE --> MP4["media/*.mp4 · stills"]
  HUD --> MP4
  SC["configs/scenarios/*.yaml<br/>events · captions · shots · asserts"] --> IP
  SC --> BENCH["twin3d bench"]
```

- **Sources and renderer:** sources never touch the renderer, and the renderer reads only `SceneState`.
- **Labels:** every value carries its label as the dashboard shows it (mesuré, estimé, émulé (loi COP), SIMULÉ).
- **Colours and SOC:** the dashboard's own formulas, checked against its JavaScript.
- **Scenarios:** YAML timelines with events, French and English captions, camera shots, and assertions checked headless.

| Scenario | Shows | Asserted |
|---|---|---|
| `main` (3.6 h) | MPC in operation, controller lost 25 min, slow twin drift, forged packet | both boards in `local_fallback` 60 s after the keeper stops; T_top ≤ 55 °C (MPC) and ≤ 53.5 °C (fallback thermostat); `twin_drift` raised and no divergence; altered packet rejected (`bad_sig`) |
| `netcut` | site2 off the network 4 min | fallback 60 s after the last keep-alive (290 + 60 s), site1 unaffected, back to `remote` |
| `divergence` | twin biased +4 °C for 5 min | no alert before; `twin_divergence` raised within 40 s; cleared after |
| `factory` (12 h, industrial scale) | sized dairy plant: cold store pulled from 18 °C into its band, controller lost 30 min | T_top ≤ 55 °C (held at 46.9); T_cold ≤ 12.5 °C once in band (max 11.7); both controllers fall back 60 s after the last keep-alive and return; no false twin alert |
| `sensor_dropout` | site1's T_top probe missing 5 min (injected) | heater duty 0 the whole time |
| `last_line_of_defence` | heater forced to 100 %, software clamp lifted (injected) | the KSD301 opens at 60 °C (max 60.01) and re-closes at 50 °C |

Results: [`docs/RESULTS.md`](docs/RESULTS.md). What it does not do yet: [`docs/LIMITS.md`](docs/LIMITS.md).
Design: [`docs/RECON.md`](docs/RECON.md), [`docs/DECISION.md`](docs/DECISION.md), [`docs/PLAN.md`](docs/PLAN.md).
