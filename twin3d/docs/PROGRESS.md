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
