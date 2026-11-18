# twin3d plan (M0)

## Architecture

```mermaid
flowchart LR
  subgraph stack["Imported from the stack, never copied"]
    C["contract v4<br/>argosec.siteconfig · edge_ai RigSpec"]
    R["rig_model.Rig / Stm32<br/>sim_nodes.PlantSim"]
    P["edge_ai Planner<br/>harness.KeeperEmulation"]
    T["argogw.twin<br/>TwinMonitor · cusum_step"]
    S["argosec records · Merkle<br/>argogw gateway · verify.py"]
    F["firmware/tests/sil<br/>fwnode (optional)"]
  end
  subgraph src["twin3d/sources: each yields SceneState"]
    IP["InProcess"]
    LV["Live<br/>dashboard /ws, read-only"]
    RP["Replay<br/>timeline · results CSV"]
  end
  C --> IP
  R --> IP
  P --> IP
  T --> IP
  S --> IP
  F -.-> IP
  WS[("dashboard backend /ws")] --> LV
  IP --> BK["bake<br/>seeded timeline file"]
  BK --> RP
  IP --> SS
  RP --> SS
  LV --> SS
  SS["SceneState<br/>typed, per contract machine/variable,<br/>with its label"]
  SS --> RE["renderer adapter<br/>PyBullet GPU"]
  SS --> HUD["HUD compositor<br/>Pillow · dashboard palette · Barlow"]
  DIR["camera director"] --> RE
  RE --> REC["recorder<br/>MP4 · stills"]
  HUD --> REC
  SC["scenarios/*.yaml<br/>events · cues · captions · asserts"] --> IP
  SC --> DIR
  SC --> BENCH["twin3d bench<br/>asserts, headless"]
```

**The seam:** sources never touch the renderer, and the renderer only reads `SceneState`. Tests sit on that seam.

**Bake, then render:** MPC solves (~0.6 s) happen in the bake, never during rendering.

## Milestones

| | Dates (target) | Delivers | Done when |
|---|---|---|---|
| **M0** | 18 Nov | RECON, DECISION, this plan, engine spike | **⛔ CHECKPOINT 1**: your "go" |
| M1 | 19–21 Nov | package, `SceneState` + labels, contract map, in-process source, bake + replay | zero-physics test equals `edge_ai.harness` to the last digit (24 h, seed 7); energy balance ≤ 0.1 % over 1 h with plan changes; every contract machine/variable mapped; no `emulated` value can be drawn as `measured` |
| M2 | 22–25 Nov | rig scene: tank layers, probes, limit lines, heater glow, KSD301, `pipe_12` legs (model's leg law) + particles + meters, pumps, drive exchanger, Peltier, boards with mode LEDs, emulated thermal PiP | frames rendered headless and checked; interactive FPS and bake speed measured; the two export speed-ups tested |
| M3 | 25–27 Nov | HUD (FR / EN), Prévoir · Planifier · Agir, twin ghost, CUSUM bars | the HUD's values equal `SceneState`'s in a test; SOC equals `store.js` `soc()` (run with node) |
| M4 | 28–30 Nov | proof layer (packet tokens, gateway checks, Merkle, local anchor), scenario runner; `demo1_fixed_vs_mpc`, `netcut`, `tamper` | **⛔ CHECKPOINT 2 (30 Nov)**: a 60 s MP4 in `media/`, plus a 5-line status |
| M5 | 1–6 Dec | every scenario, the director, main video FR + EN, split screen, clips, GIF, 6–8 4K stills | `twin3d bench` green |
| M6 | 4–6 Dec (in parallel) | live mode on the dashboard `/ws` | checked against a running `demo.py` stack; a test shows it never publishes and leaks no secret |
| M7 | 7–8 Dec | `RESULTS.md` + `summary.json`, `LIMITS.md`, README (GIF, Mermaid, 3-command quick start) | all of §15 checked; PR open |
| M8 | if approved | factory scale | only after CHECKPOINT 2 and your OK |

## Brief items that need adjusting (details in `RECON.md`)

| Item | Adjustment | Your call |
|---|---|---|
| `fallback_twin_side_effect` | fixed on `main` (`bfe4b38`). The scenario asserts **no** divergence with both boards in fallback, captioned as fixed | OK? |
| Planned duty bars (Planifier) | needs `Plan.U_pred` in `edge_ai/rig_mpc.py`: one minimal, separate commit, flagged in the PR | OK to add it? |
| `fouling` | shows the Stage 2 `UA_drive` estimate only, while `edge_ai/health.py` is not on `main` | merge `mhamdi/edge-ai` first? |
| `sensor_dropout`, `last_line_of_defence` | injected inside twin3d without changing stack code: an instance-level wrapper feeds the board's STM32 a missing `T_top`; the clamp is lifted with `replace(rig.p, T_clamp=…)`. Both are labelled as injected faults | OK? |
| Engine | PyBullet, or a 2 h three.js spike first (`DECISION.md`) | which? |

## Rules I'll keep

- Branch `mhamdi/twin3d`, one commit per milestone, a PR at the end, nothing pushed to `main`.
- No edits in `contract/`, `security/`, `gateway/`, `firmware/`, `infra/`, `dashboard/` or `edge_ai/`, except the flagged commit above.
- `infra/.env` and `security/keys/` are never read; dev mode and ephemeral keys only.
- Every milestone in `PROGRESS.md` with its exact command and output.
