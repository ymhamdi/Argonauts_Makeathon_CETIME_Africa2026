# Engine decision (M0)

**Choice: PyBullet**, as the brief's default, confirmed by a spike on the demo laptop (Windows 11,
RTX 5050, Python 3.12). Gazebo was scored, not installed: the brief says to ask before a ROS 2 install.

## Justification (5 lines)

1. The engine adds **no physics** here (§2); what decides is integration. PyBullet runs in the same
   Python process as `rig_model`, `PlantSim`, `planner_core` and `argosec`; Gazebo needs a ROS 2 bridge,
   a second middleware next to NATS and OPC UA.
2. It installs here in **32 s** (`uv pip install pybullet`, Python 3.12 wheel). Its GPU renderer draws
   what the rig scene needs: a transparent tank shell, 4 layers recoloured every frame, 240 moving
   particles (measured below, frame in `img/`).
3. Videos are **baked then rendered** offline: at the measured 3.8 FPS (1080p, GPU readback), a 3-min
   video takes about 24 min to render. Acceptable, and two speed-ups are known (below).
4. Gazebo's visible gain (PBR, better shading) doesn't outweigh WSL + ROS 2 + the bridge, nor the jury
   question "why ROS 2 inside a NATS / OPC UA plant?".
5. **Its weak spots, stated:** plain shading, and no native 2D overlay. The HUD is composited in Python
   onto video frames; the interactive mode needs a companion HUD window. See "Option not in the
   brief" below.

## Scores against this project

| Criterion | PyBullet | ROS 2 + Gazebo |
|---|---|---|
| Physics needed from the engine | none (§2) | none (§2) |
| Integration with the stack | **in-process**: imports `rig_model`, `PlantSim`, `planner_core`, `argosec`, `argogw.twin` directly; one seam (`SceneState`) | bridge NATS or `/ws` ↔ ROS 2 topics; a second middleware to explain and run |
| Install on the demo laptop | **measured: 32 s**, wheel for Python 3.12; this wheel has numpy disabled | WSL2 + WSLg GPU + ROS 2 + Gazebo; not tested (needs your OK) |
| Visual ceiling | **measured:** transparency, per-frame colour, shadows in the GPU renderer; Phong shading, flat background; the software renderer ignores alpha | PBR, shadows, transparency, particles; per-frame layer colour needs a gz-sim plugin or the visual-config interface (unproven) |
| Headless rendering | software renderer: no window, no alpha; GPU renderer: needs a (hidden or visible) window | headless server rendering is supported |
| Time to a first demo video | days | longer (install + bridge + plugin) |
| Jury question | "a visual twin of our Python stack": the same code that runs the demo | "why ROS 2?" needs an answer we don't have |

## Spike (`twin3d/tools/engine_spike.py`, 18 Nov 2026)

Scene: a transparent tank shell, 4 layer slices recoloured every frame, 2 translucent pipe legs, 240
particles moved every frame, one board. 1920 × 1080, median of 27 frames.

| Renderer | Update | Render + readback | FPS | Transparency | Frame |
|---|---|---|---|---|---|
| Software (`DIRECT`, TinyRenderer) | 0.5 ms | 337 ms | 3.0 | **no**: the shell hides the layers and the pipes hide the particles | `img/spike_pybullet_tiny.png` |
| GPU (`GUI`, OpenGL 4.6, RTX 5050, driver 592.15) | 7.1 ms (rendering paused during updates) | 256 ms | 3.8 | **yes** | `img/spike_pybullet_opengl.png` |

- **Bottleneck:** most of the 256 ms is the readback. This wheel has numpy disabled
  (`p.isNumpyEnabled() == 0`), so each frame comes back as a Python tuple of 8.3 M values.
- **Speed-ups to test in M2:**
  - a numpy-enabled build (conda-forge);
  - PyBullet's own MP4 logger, with the ffmpeg binary shipped by the `imageio-ffmpeg` wheel (no system install).
- **Interactive mode:** not measured yet; there is no readback in that path.

## Consequences for the design

- **Render path:** the GPU renderer for every video and still. The software renderer only for CI
  smoke tests, where alpha doesn't matter.
- **HUD:** drawn with Pillow onto the rendered frame, using the dashboard's palette, and Barlow converted
  from the dashboard's vendored `.woff2` with fontTools (OFL, no new download).
- **Interactive mode:** the PyBullet window plus a companion HUD window.
- **Swappable renderer:** the renderer is an adapter behind `SceneState`, so sources, bake, scenarios and
  tests never depend on PyBullet.

## Option not in the brief: a web renderer (three.js)

The same baked `SceneState` timeline could drive a three.js page:
- **What it would add:** a far higher visual ceiling (PBR, glass transmission, bloom); a HUD in HTML that
  reuses the dashboard's own `style.css` and Barlow as they are; frame-exact headless capture with
  Playwright, which the dashboard's layout checks already use; no native install.
- **What it would cost:** the renderer in JavaScript. Sources, bake, scenarios and tests would stay Python.

Your call at CHECKPOINT 1. If the PyBullet frame in `img/` is below what you want for the video, I
propose a 2 h web-renderer spike before M2. Otherwise PyBullet as planned.
