# Progress

## M0: recon + engine decision (18 Nov 2026)

**Base:** `main` @ `6ea14bc`, branch `mhamdi/twin3d`, worktree `..\argonauts-twin3d`.

**Read:** every §1 source of the brief. Summary in `RECON.md`; the five findings that change the brief are at its end.

### Engine spike (PowerShell, a throwaway venv outside the repo)

```powershell
$env:UV_LINK_MODE = "copy"
uv venv --python 3.12 pyb_spike
uv pip install --python pyb_spike\Scripts\python.exe pybullet numpy pillow      # 32 s
pyb_spike\Scripts\python.exe twin3d\tools\engine_spike.py tiny   spike_tiny.png
pyb_spike\Scripts\python.exe twin3d\tools\engine_spike.py opengl spike_opengl.png   # opens a window ~15 s
```

Output (1920 × 1080, median of 27 frames):

```
tiny:   1920x1080, 240 particles + 4 layers recoloured per frame: update 0.5 ms, render 336.6 ms -> 3.0 FPS
opengl: 1920x1080, 240 particles + 4 layers recoloured per frame: update 7.1 ms, render 255.5 ms -> 3.8 FPS
        (Version = 4.6.0 NVIDIA 592.15, Renderer = NVIDIA GeForce RTX 5050 Laptop GPU)
numpy enabled: 0
```

**Frames:**
- `img/spike_pybullet_opengl.png`: transparent shell, 4 coloured layers, particles visible.
- `img/spike_pybullet_tiny.png`: no alpha; the shell hides the layers.

**Decision:** `DECISION.md` (PyBullet, GPU renderer, bake then render).

**Status:** ⛔ CHECKPOINT 1. Waiting for "go".

## 18 Nov evening: M1 to M4 compressed into one evening (you asked for it tonight)

The five CHECKPOINT 1 decisions were taken on the safe defaults:
- **Engine:** PyBullet.
- **Fallback scenario:** shows the fix, not the old alert.
- **`edge_ai`:** no change; the plan panel shows `T_pred` and the step-0 duties.
- **Fouling:** skipped.
- **Faults:** injected only inside twin3d.

### M1: skeleton, sources, seam tests

```powershell
$env:UV_LINK_MODE="copy"; uv venv --python 3.12 twin3d\.venv
uv pip install --python twin3d\.venv\Scripts\python.exe -e ".\security[tools]" -e .\gateway -e .\edge_ai -e ".\twin3d[test]"
twin3d\.venv\Scripts\twin3d.exe bake --scenario main
```

Output:

```
[CONTRACT] site.example.json: 17 machines, 49 variables  (table printed at startup)
[TWIN] twin_drift raised twin_tank_hot_1.T_top diff 1.718
[TWIN] twin_drift cleared twin_tank_hot_1.T_top diff 0.495
[SIM] baked 2592 windows (3.6 simulated h) in 36 s
```

**Zero-physics:** 540 / 540 values equal `edge_ai.harness`, max |diff| 0.0. Energy balance 1.2e-14 (`RESULTS.md`).

### M2 + M3: rig scene, HUD, Prévoir · Planifier · Agir, twin ghost, CUSUM bars

**Command:** `twin3d stills --scenario main --at 3,10,17,26,36,47 --still-scale 1`. The frames were checked by eye.

**Fixed after looking at them:**
- missing glyphs: Barlow has no U+202F / U+2192, so U+00A0 and › are used instead;
- framing: the HUD covers the right 22 % and the bottom 27 % of the frame, so the shots were reworked;
- aliasing: frames are now supersampled 1.5×;
- the heater was invisible: it's now a band around the tank.

### M4 (partial): proof layer + scenario runner

- **Proof layer:** real `argosec` signing and verification, and Merkle roots, all local.
- **Scenarios:** `main`, `netcut`, `sensor_dropout`, `last_line_of_defence`.

**Command:** `twin3d bench`. **Result:** every assertion passes.

**Two expectations of mine were wrong, the code was right:**
- netcut: the last keep-alive was at 290 s, so the fallback at 350 s is correct.
- KSD301: the re-close must be checked after the first opening (bimetal cycle).

**Tests:** `pytest -q`: 11 passed in 90 s. `ruff check`: clean.

### Render

**Command:** `twin3d render --scenario main`. 1080p30, 75 s, 0.8 FPS (≈ 47 min).

**First attempt:** it stopped at frame ~650 when the PyBullet window went away. Renders are now resumable (`--from-frame N`, then `twin3d join`), and a stop keeps the frames already written.
