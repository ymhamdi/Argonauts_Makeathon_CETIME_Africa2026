"""Engine spike for twin3d/docs/DECISION.md (M0, 18 Nov 2026): can PyBullet draw what the rig scene
needs at 1080p? A transparent tank shell, 4 layer slices recoloured every frame, two pipe legs, 240 moving
particles, one board. Prints per-frame update + render time and saves one frame. Throwaway geometry:
not the twin's scene. Run: python twin3d/tools/engine_spike.py tiny|opengl out.png (opengl opens a window)."""
import math
import sys
import time

import numpy as np
import pybullet as p
from PIL import Image

MODE, OUT = sys.argv[1], sys.argv[2]          # "tiny" | "opengl", output png
W, H, FRAMES, N_PART = 1920, 1080, 30, 240


def build():
    vis = lambda **k: p.createVisualShape(**k)  # noqa: E731
    bodies = {}
    shell = vis(shapeType=p.GEOM_CYLINDER, radius=0.065, length=0.32, rgbaColor=[0.8, 0.9, 1.0, 0.22])
    bodies["shell"] = p.createMultiBody(baseVisualShapeIndex=shell, basePosition=[0, 0, 0.16])
    bodies["layers"] = []
    for i in range(4):
        v = vis(shapeType=p.GEOM_CYLINDER, radius=0.058, length=0.07, rgbaColor=[0.2, 0.4, 1.0, 1.0])
        bodies["layers"].append(p.createMultiBody(baseVisualShapeIndex=v, basePosition=[0, 0, 0.04 + i * 0.075]))
    for y, z in ((0.0, 0.30), (0.0, 0.03)):   # supply (top), return (bottom) legs to x = 1.2
        v = vis(shapeType=p.GEOM_CYLINDER, radius=0.008, length=1.1, rgbaColor=[0.6, 0.6, 0.65, 0.35])
        p.createMultiBody(baseVisualShapeIndex=v, basePosition=[0.62, y, z],
                          baseOrientation=p.getQuaternionFromEuler([0, math.pi / 2, 0]))
    board = vis(shapeType=p.GEOM_BOX, halfExtents=[0.05, 0.03, 0.004], rgbaColor=[0.1, 0.5, 0.25, 1])
    p.createMultiBody(baseVisualShapeIndex=board, basePosition=[0.25, -0.25, 0.01])
    pv = vis(shapeType=p.GEOM_SPHERE, radius=0.006, rgbaColor=[1.0, 0.5, 0.1, 1])
    bodies["parts"] = [p.createMultiBody(baseVisualShapeIndex=pv, basePosition=[0.1 + 1.1 * k / N_PART, 0, 0.30])
                       for k in range(N_PART)]
    return bodies


def colormap(x):                                 # placeholder blue -> red, the real one comes from config
    return [x, 0.25 + 0.3 * (1 - abs(2 * x - 1)), 1 - x, 1.0]


if MODE == "opengl":
    p.connect(p.GUI, options=f"--width={W} --height={H}")
    p.configureDebugVisualizer(p.COV_ENABLE_GUI, 0)
    renderer = p.ER_BULLET_HARDWARE_OPENGL
else:
    p.connect(p.DIRECT)
    renderer = p.ER_TINY_RENDERER
b = build()
view = p.computeViewMatrix([0.9, -0.9, 0.6], [0.45, 0, 0.12], [0, 0, 1])
proj = p.computeProjectionMatrixFOV(40, W / H, 0.01, 10)
t_upd, t_ren = [], []
for f in range(FRAMES):
    t0 = time.perf_counter()
    p.configureDebugVisualizer(p.COV_ENABLE_RENDERING, 0)
    for i, body in enumerate(b["layers"]):
        p.changeVisualShape(body, -1, rgbaColor=colormap((i / 3 + 0.3 * math.sin(f / 5)) % 1.0))
    for k, body in enumerate(b["parts"]):          # particles move along the supply leg
        x = 0.1 + ((k / N_PART + f * 0.01) % 1.0) * 1.1
        p.resetBasePositionAndOrientation(body, [x, 0, 0.30], [0, 0, 0, 1])
    p.configureDebugVisualizer(p.COV_ENABLE_RENDERING, 1)
    t1 = time.perf_counter()
    img = p.getCameraImage(W, H, view, proj, renderer=renderer, flags=p.ER_NO_SEGMENTATION_MASK)
    t2 = time.perf_counter()
    t_upd.append(t1 - t0)
    t_ren.append(t2 - t1)
rgba = np.reshape(np.asarray(img[2], dtype=np.uint8), (H, W, 4))
Image.fromarray(rgba[:, :, :3]).save(OUT)
u, r = np.median(t_upd[3:]) * 1000, np.median(t_ren[3:]) * 1000
print(f"{MODE}: {W}x{H}, {N_PART} particles + 4 layers recoloured per frame: update {u:.1f} ms, "
      f"render {r:.1f} ms -> {1000 / (u + r):.1f} FPS (median of {FRAMES - 3} frames)")
p.disconnect()
