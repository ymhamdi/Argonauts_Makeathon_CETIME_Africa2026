"""Interactive mode: the stack runs live (in-process source, in a background thread, paced to a playback
speed) and the 3D window follows it. Mouse in the 3D window: PyBullet's own orbit / zoom / pan.
Keys in the 3D window: + / - speed x2 / /2, space pause, q quit. A second window shows the HUD.

The engine still adds nothing: the thread yields the stack's SceneStates; the window only draws them."""

from __future__ import annotations

import logging
import threading
import time
import tkinter as tk
from typing import Any

import numpy as np
import pybullet as p
from PIL import ImageTk

from .contract_map import ContractMap
from .render.hud import Hud
from .render.scene import RigScene
from .scenarios import Scenario
from .sources import timeline
from .sources.inprocess import InProcessRun
from .state import SceneState

log = logging.getLogger("twin3d")


class Player:
    def __init__(self, cm: ContractMap, sc: Scenario, cfg: dict[str, Any], sizing: dict[str, Any] | None, lang: str,
                 speed: float, hud_size: tuple[int, int] = (1280, 720)):
        self.cm, self.sc, self.cfg = cm, sc, cfg
        self.speed, self.paused, self.quit = float(speed), False, False
        self.lock = threading.Lock()
        self.states: list[SceneState] = []
        self.sim_t = 0.0                                  # playback position (simulated s since start)
        self.run = InProcessRun(cm, sc, sizing)
        self.scene = RigScene(cm, cfg, gui=True, window=(1280, 760))
        cam = cfg.get("camera", {"distance": 1.6, "yaw": 20, "pitch": -25, "target": [0.6, 0.1, 0.05]})
        p.resetDebugVisualizerCamera(cam["distance"], cam["yaw"], cam["pitch"], cam["target"])
        p.configureDebugVisualizer(p.COV_ENABLE_KEYBOARD_SHORTCUTS, 0)
        self.hud = Hud(cm, cfg, lang, plant=sizing)
        self.hud_size = hud_size
        self.labels: dict[str, int] = {}
        threading.Thread(target=self._produce, daemon=True).start()

    # ------------------------------------------------------------------ the stack, in a thread
    def _produce(self) -> None:
        for s in self.run.run():
            while not self.quit and s.t_rel > self.sim_t + 30.0:     # stay at most 30 simulated s ahead
                time.sleep(0.02)
            if self.quit:
                return
            with self.lock:
                self.states.append(s)
                del self.states[:-240]                               # the last 20 simulated minutes
        log.info("[SIM] scenario %s finished (%.1f h)", self.sc.id, self.sc.hours)

    def _current(self) -> SceneState | None:
        with self.lock:
            if not self.states:
                return None
            self.sim_t = min(self.sim_t, self.states[-1].t_rel)    # the simulation can't keep up: wait for it
            return timeline.sample(list(self.states), self.sim_t)

    # ------------------------------------------------------------------ input
    def _keys(self) -> None:
        for k, st in p.getKeyboardEvents().items():
            if not st & p.KEY_WAS_TRIGGERED:
                continue
            if k in (ord("+"), ord("=")):
                self.speed = min(3600.0, self.speed * 2)
            elif k == ord("-"):
                self.speed = max(1.0, self.speed / 2)
            elif k == ord(" "):
                self.paused = not self.paused
            elif k == ord("q"):
                self.quit = True
            else:
                continue                                 # not ours (PyBullet reports other keys too)
            log.info("[PLAY] speed x%g%s", self.speed, " (paused)" if self.paused else "")

    def _prop_top(self, name: str) -> tuple[float, float, float]:
        pr = next((x for x in self.cfg.get("props", []) if x.get("name") == name), None)
        if pr is None:                                   # the rig scene has no CHP: label the heater band instead
            return self.scene.anchors()["ksd301"]
        x, y, z = pr["pos"]
        return (x, y, z + pr.get("half", [0, 0, 0.05])[2] + 0.04)

    def _labels(self, s: SceneState) -> None:
        """A few 3D labels (PyBullet debug text) on the objects, with the values the panel also shows."""
        spec, a = self.cm.spec, self.scene.anchors()
        top = (s.values.get(spec.tank_hot) or {}).get(spec.hot_layers[0])
        cold = (s.values.get(spec.tank_cold) or {}).get(spec.cold_var)
        flow = (s.values.get(spec.meter_out) or {}).get("flow")
        heat = (s.values.get(spec.heater) or {}).get("P_heater")
        items = {"tank": (a["probe3"], f"{spec.hot_layers[0]} {self.hud.num(top, 1, 'C')}", self.scene.col.heat(top)),
                 "cold": (a["cold_tank"], f"{spec.cold_var} {self.hud.num(cold, 1, 'C')}", self.scene.col.cold(cold)),
                 "flow": (a["meter_out_1"], f"{self.hud.num(flow, 0, 'L/min')}", (0.1, 0.1, 0.12)),
                 "heat": (self._prop_top("chp"), f"CHP {self.hud.num(heat, 0, 'W')}", self.scene.col["heat"])}
        for key, (pos, text, rgb) in items.items():
            kw = {"replaceItemUniqueId": self.labels[key]} if key in self.labels else {}
            self.labels[key] = p.addUserDebugText(text.replace(" ", " "), list(pos), textColorRGB=list(rgb),
                                                  textSize=1.3, **kw)

    # ------------------------------------------------------------------ the loop (Tk drives it)
    def run_ui(self) -> None:
        root = tk.Tk()
        root.title(f"twin3d · {self.sc.id} · Prévoir · Planifier · Agir")
        panel = tk.Label(root)
        panel.pack()
        blank = np.full((1080, 1920, 3), (238, 241, 244), dtype=np.uint8)
        state = {"wall": time.perf_counter(), "hud": 0.0, "lab": 0.0, "img": None}

        def tick():
            if self.quit:
                root.destroy()
                return
            try:
                self._keys()
            except p.error:                                       # the 3D window was closed
                self.quit = True
                root.destroy()
                return
            now = time.perf_counter()
            dt, state["wall"] = now - state["wall"], now
            if not self.paused:
                self.sim_t += dt * self.speed
            s = self._current()
            if s is not None:
                try:
                    self.scene.update(s, dt)
                    if now - state["lab"] > 1.0:
                        self._labels(s)
                        state["lab"] = now
                except p.error:
                    self.quit = True
                    root.destroy()
                    return
                if now - state["hud"] > 0.5:
                    img = self.hud.draw(blank, s, {}, speed=0 if self.paused else self.speed)
                    state["img"] = ImageTk.PhotoImage(img.resize(self.hud_size))
                    panel.configure(image=state["img"])
                    state["hud"] = now
            root.after(33, tick)

        root.protocol("WM_DELETE_WINDOW", lambda: setattr(self, "quit", True))
        root.after(100, tick)
        root.mainloop()
        self.quit = True
        try:
            self.scene.close()
        except p.error:
            pass
