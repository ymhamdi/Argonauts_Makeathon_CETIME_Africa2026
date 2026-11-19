"""The rig in 3D (PyBullet, GPU renderer). It only READS SceneState: geometry is procedural and
approximate (configs/scene.yaml, docs/LIMITS.md); every colour that encodes physics comes from the
stack's values, and the water temperature along each pipe leg from rig_model.Rig.loop itself (the
leg's UA scaled to the fraction travelled), never from an invented gradient."""

from __future__ import annotations

import logging
import math
import time
from dataclasses import replace
from typing import Any

import numpy as np
import pybullet as p
from edge_ai.rig import rig_module

from ..contract_map import ContractMap
from ..state import SceneState
from .colors import Colors

log = logging.getLogger("twin3d")
Q_X = p.getQuaternionFromEuler([0, math.pi / 2, 0])      # a cylinder along +x
SEGMENTS = 16
BLACK_RETRIES = 60      # x 0.5 s: wait up to 30 s for the window to be restored


def leg_profile(rig_params: Any, flow: float, T_start: float, T_amb: float, n: int = SEGMENTS) -> list[float]:
    """Water temperature at n points along one leg of pipe_12, from rig_model.Rig.loop: the supply-leg
    law T = T_amb + (T_start - T_amb) exp(-UA_leg s / G) evaluated by the model's own function with
    the leg's UA_leg scaled to the fraction s travelled (the return leg follows the same law)."""
    Rig = rig_module().Rig
    out = []
    for k in range(n):
        s = (k + 0.5) / n
        lp = Rig(replace(rig_params, UA_leg=rig_params.UA_leg * s)).loop(flow, T_start, T_amb, T_amb)
        out.append(lp["T_s2"] if lp["G"] > 0 else T_amb)
    return out


class RigScene:
    def __init__(self, cm: ContractMap, cfg: dict[str, Any], gui: bool = True, window: tuple[int, int] = (960, 540)):
        self.cm, self.cfg, self.col = cm, cfg, Colors(cfg)
        self.g = cfg["geometry"]
        self.rp = cm.spec.rig_params
        if gui:
            p.connect(p.GUI, options=f"--width={window[0]} --height={window[1]} --background_color_red=0.93 "
                                     f"--background_color_green=0.945 --background_color_blue=0.957")
            for flag in (p.COV_ENABLE_GUI, p.COV_ENABLE_SEGMENTATION_MARK_PREVIEW, p.COV_ENABLE_DEPTH_BUFFER_PREVIEW,
                         p.COV_ENABLE_RGB_BUFFER_PREVIEW):
                p.configureDebugVisualizer(flag, 0)
            self.renderer = p.ER_BULLET_HARDWARE_OPENGL
        else:
            p.connect(p.DIRECT)
            self.renderer = p.ER_TINY_RENDERER
        p.configureDebugVisualizer(p.COV_ENABLE_RENDERING, 0)
        self.b: dict[str, Any] = {}
        self.part_s = {"supply": np.linspace(0, 1, cfg["particles"]["per_leg"], endpoint=False),
                       "return": np.linspace(0, 1, cfg["particles"]["per_leg"], endpoint=False)}
        self.angle = {"pump_1": 0.0, "pump_2": 0.0, "fan": 0.0}
        self._build()
        p.configureDebugVisualizer(p.COV_ENABLE_RENDERING, 1)

    # ------------------------------------------------------------------ geometry helpers
    def _body(self, shape: int, pos, rgba, orn=(0, 0, 0, 1), **k) -> int:
        v = p.createVisualShape(shapeType=shape, rgbaColor=list(rgba), specularColor=[0.3, 0.3, 0.3], **k)
        return p.createMultiBody(baseVisualShapeIndex=v, basePosition=list(pos), baseOrientation=list(orn))

    def cyl(self, pos, r, h, rgba, orn=(0, 0, 0, 1)) -> int:
        return self._body(p.GEOM_CYLINDER, pos, rgba, orn, radius=r, length=h)

    def box(self, pos, half, rgba, orn=(0, 0, 0, 1)) -> int:
        return self._body(p.GEOM_BOX, pos, rgba, orn, halfExtents=list(half))

    def sphere(self, pos, r, rgba) -> int:
        return self._body(p.GEOM_SPHERE, pos, rgba, radius=r)

    @staticmethod
    def color(body: int, rgb, a: float = 1.0) -> None:
        p.changeVisualShape(body, -1, rgbaColor=[*rgb, a])

    # ------------------------------------------------------------------ build
    def _tank(self, key: str, x: float, y: float, r: float, h: float, n_layers: int, tint=None) -> dict[str, Any]:
        z0 = 0.02
        glass = (0.85, 0.9, 0.95, 0.22) if tint is None else (*tint, 0.18)
        t = {"shell": self.cyl((x, y, z0 + h / 2), r, h, glass), "layers": [], "z0": z0, "h": h, "x": x, "y": y, "r": r}
        lh = h / n_layers
        for i in range(n_layers):                          # bottom -> top, as rig_model.Rig.T
            t["layers"].append(self.cyl((x, y, z0 + lh * (i + 0.5)), r * 0.9, lh * 0.94, (0.6, 0.6, 0.6, 1)))
        self.cyl((x, y, z0 / 2), r * 1.15, z0, (0.55, 0.58, 0.62, 1) if tint is None else (*tint, 0.35))
        return t

    def _build(self) -> None:
        g, col = self.g, self.col
        fs = g["floor"]["size"]
        self.box((0.6, 0.1, -0.005), (fs / 2, fs / 2, 0.005), (0.97, 0.975, 0.98, 1))
        ht, ct = g["hot_tank"], g["cold_tank"]
        n = len(self.cm.spec.hot_layers)
        self.b["hot"] = self._tank("hot", ht["x"], ht["y"], ht["radius"], ht["height"], n)
        self.b["cold"] = self._tank("cold", ct["x"], ct["y"], ct["radius"], ct["height"], 1)
        hz0, hh = self.b["hot"]["z0"], ht["height"]
        # heater element and the KSD301 (on the tank wall, near the top)
        # heater: drawn as a band around the lower half of the tank (glows with P_heater), visible through the glass
        self.b["heater"] = self.cyl((ht["x"], ht["y"], hz0 + hh * 0.42), ht["radius"] * 1.08, hh * 0.1, (0.3, 0.3, 0.3, 1))
        self.b["ksd301"] = self.box((ht["x"] + ht["radius"] + 0.006, ht["y"], hz0 + hh * 0.92), (0.006, 0.01, 0.008),
                                    (*col["ok"], 1))
        self.b["probes"] = [self.sphere((ht["x"] - ht["radius"] - 0.004, ht["y"] - 0.02, hz0 + hh * (i + 0.5) / n),
                                        0.006, (0.15, 0.15, 0.15, 1)) for i in range(n)]
        # pipe_12: supply (from the top layer) and return (into the bottom layer), segmented
        pg = g["pipe"]
        L = pg["x1"] - pg["x0"]
        self.b["legs"] = {}
        for leg, z in (("supply", pg["supply_z"]), ("return", pg["return_z"])):
            segs = []
            for k in range(SEGMENTS):
                xc = pg["x0"] + L * (k + 0.5) / SEGMENTS
                segs.append(self.cyl((xc, pg["y"], z), pg["radius"], L / SEGMENTS * 1.01, (0.7, 0.7, 0.72, 0.55), Q_X))
            self.b["legs"][leg] = {"segs": segs, "z": z,
                                   "parts": [self.sphere((pg["x0"], pg["y"], z), self.cfg["particles"]["radius"],
                                                         (1, 0.5, 0.1, 1))
                                             for _ in range(self.cfg["particles"]["per_leg"])]}
        # pumps (impeller = two crossed blades), meters (YF-S201), drive exchanger
        for key, gk, z in (("pump_1", "pump_1", pg["supply_z"]), ("pump_2", "pump_1", pg["return_z"])):
            x = g[gk]["x"] if key == "pump_1" else pg["x1"] - (g["pump_1"]["x"] - pg["x0"])
            self.cyl((x, pg["y"], z), 0.022, 0.03, (0.25, 0.3, 0.36, 0.45), Q_X)
            self.b[key] = {"x": x, "z": z, "blades": [self.box((x, pg["y"], z), (0.002, 0.018, 0.004), (0.9, 0.9, 0.92, 1))
                                                      for _ in range(2)]}
        self.b["meters"] = {}
        for key in ("meter_out_1", "meter_in_2"):
            x = g[key]["x"]
            self.b["meters"][key] = self.box((x, pg["y"], pg["supply_z"]), (0.016, 0.014, 0.014), (0.1, 0.1, 0.12, 1))
        de = g["drive_exchanger"]
        self.b["drive"] = self.box((de["x"], de["y"], de["z"]), (0.03, 0.045, 0.07), (0.6, 0.6, 0.62, 1))
        self.b["fins"] = [self.box((de["x"] + 0.034, de["y"] - 0.04 + 0.02 * i, de["z"]), (0.004, 0.002, 0.065),
                                   (0.7, 0.7, 0.72, 1)) for i in range(5)]
        # Peltier on the cold tank: cold plate, module, heatsink, fan
        pe = g["peltier"]
        top = self.b["cold"]["z0"] + ct["height"]
        self.b["pelt_cold"] = self.box((pe["x"], pe["y"], top + 0.004), (0.022, 0.022, 0.003), (0.8, 0.85, 0.9, 1))
        self.box((pe["x"], pe["y"], top + 0.011), (0.02, 0.02, 0.003), (0.92, 0.92, 0.9, 1))
        self.box((pe["x"], pe["y"], top + 0.03), (0.03, 0.03, 0.015), (0.55, 0.57, 0.6, 1))
        self.b["fan"] = [self.box((pe["x"], pe["y"], top + 0.05), (0.026, 0.004, 0.002), (0.2, 0.2, 0.22, 1))
                         for _ in range(2)]
        # boards: STM32 + ESP32 per measured site, mode LED
        self.b["boards"] = {}
        for site, gk in (("site1", "board_site1"), ("site2", "board_site2")):
            x, y = g[gk]["x"], g[gk]["y"]
            self.box((x, y, 0.004), (0.045, 0.03, 0.003), (0.1, 0.42, 0.24, 1))            # STM32 (Nucleo)
            self.box((x + 0.07, y, 0.004), (0.025, 0.014, 0.003), (0.12, 0.12, 0.14, 1))   # ESP32
            led = self.sphere((x + 0.03, y + 0.02, 0.012), 0.007, (*col["muted"], 1))
            self.b["boards"][site] = {"led": led, "pos": (x, y, 0.02)}
        # the twin (site3): a violet ghost of both tanks
        to = g["twin_offset"]
        tint = col["sim"]
        self.b["twin_hot"] = self._tank("twin_hot", ht["x"] + to["x"], ht["y"] + to["y"], ht["radius"], ht["height"], n,
                                        tint)
        self.b["twin_cold"] = self._tank("twin_cold", ct["x"] + to["x"], ct["y"] + to["y"], ct["radius"], ct["height"], 1,
                                         tint)
        self._props()

    def _props(self) -> None:
        """Static decor from the config (the industrial scene); a prop with `glow: heater` lights with the duty."""
        self.glow: list[tuple[int, tuple]] = []
        for pr in self.cfg.get("props", []):
            rgba, kind = tuple(pr["rgba"]), pr["shape"]
            bodies = []
            if kind == "box":
                bodies.append(self.box(pr["pos"], pr["half"], rgba))
            elif kind == "cyl":
                bodies.append(self.cyl(pr["pos"], pr["r"], pr["h"], rgba))
            elif kind == "cyl_x":
                bodies.append(self.cyl(pr["pos"], pr["r"], pr["h"], rgba, Q_X))
            elif kind == "rack":
                x = pr["x0"]
                while x <= pr["x1"] + 1e-9:
                    bodies.append(self.box((x, pr["y"], pr["h"] / 2), pr["half"], rgba))
                    x += pr["step"]
            elif kind == "hall":
                b, h = pr["beam"], pr["h"]
                xs = [pr["x0"] + (pr["x1"] - pr["x0"]) * k / 4 for k in range(5)]
                rows = (pr["y1"],) if pr.get("open_front") else (pr["y0"], pr["y1"])   # open front: the camera side
                for x in xs:
                    for y in rows:
                        bodies.append(self.box((x, y, h / 2), (b, b, h / 2), rgba))
                    bodies.append(self.box((x, (pr["y0"] + pr["y1"]) / 2, h), (b, (pr["y1"] - pr["y0"]) / 2, b), rgba))
                for y in rows:
                    bodies.append(self.box(((pr["x0"] + pr["x1"]) / 2, y, h), ((pr["x1"] - pr["x0"]) / 2, b, b), rgba))
            else:
                raise ValueError(f"[RENDER] prop {pr.get('name')}: unknown shape {kind!r}")
            if pr.get("glow") == "heater":
                self.glow += [(bd, rgba) for bd in bodies]

    # ------------------------------------------------------------------ per frame
    def update(self, s: SceneState, dt_video: float) -> None:
        p.configureDebugVisualizer(p.COV_ENABLE_RENDERING, 0)
        col, tr = self.col, s.truth
        layers = tr["T_layers"]
        for body, T in zip(self.b["hot"]["layers"], layers):
            self.color(body, col.heat(T))
        self.color(self.b["cold"]["layers"][0], col.cold(tr["T_cold"]))
        heater = s.duties.get(self.cm.spec.heater, 0.0) * (0.0 if tr["ksd301_open"] else 1.0)
        self.color(self.b["heater"], tuple(0.3 + (c - 0.3) * heater for c in col["heat"]))
        self.color(self.b["ksd301"], col["warning"] if tr["ksd301_open"] else col["ok"])
        flow = tr.get("flow", 0.0)
        in_range = flow >= self.cm.spec.flow_range_min
        for leg, (T_start, T_amb) in (("supply", (layers[-1], tr["T_amb1"])), ("return", (tr.get("T_r2", tr["T_amb2"]),
                                                                                         tr["T_amb1"]))):
            prof = leg_profile(self.rp, flow, T_start, T_amb)
            segs = self.b["legs"][leg]["segs"]
            order = prof if leg == "supply" else prof[::-1]     # return water flows back towards the tank
            for body, T in zip(segs, order):
                self.color(body, col.water(T), 0.55)
            self._particles(leg, flow, prof, dt_video)
        for key in ("meter_out_1", "meter_in_2"):
            self.color(self.b["meters"][key], (0.1, 0.1, 0.12) if in_range else col["muted"])
        for key, mach in (("pump_1", self.cm.spec.pump_hot), ("pump_2", self.cm.spec.pump_cold)):
            self.angle[key] += s.duties.get(mach, 0.0) * 18.0 * dt_video
            pb = self.b[key]
            for i, bl in enumerate(pb["blades"]):
                q = p.getQuaternionFromEuler([self.angle[key] + i * math.pi / 2, 0, 0])
                p.resetBasePositionAndOrientation(bl, [pb["x"], self.g["pipe"]["y"], pb["z"]], q)
        qd = tr.get("Q_drive", 0.0)
        self.color(self.b["drive"], col.water(tr.get("T_drive", tr["T_amb2"])))
        for f in self.b["fins"]:
            self.color(f, tuple(0.7 + (c - 0.7) * min(1.0, qd / 250.0) for c in col["heat"]))
        chiller = s.duties.get(self.cm.spec.chiller, 0.0)
        cool = max(0.0, tr.get("Q_pelt_cooling", 0.0))
        self.color(self.b["pelt_cold"], tuple(0.85 + (c - 0.85) * min(1.0, cool / 8.0) for c in col["cold"]))
        self.angle["fan"] += chiller * 25.0 * dt_video
        pe, top = self.g["peltier"], self.b["cold"]["z0"] + self.g["cold_tank"]["height"]
        for i, bl in enumerate(self.b["fan"]):
            q = p.getQuaternionFromEuler([0, 0, self.angle["fan"] + i * math.pi / 2])
            p.resetBasePositionAndOrientation(bl, [pe["x"], pe["y"], top + 0.05], q)
        dev = {e.site: e.device for e in self.cm.entities.values() if e.source != "simulated"}
        for site, bd in self.b["boards"].items():
            self.color(bd["led"], col.mode(s.modes.get(dev[site])))
        for body, rgba in getattr(self, "glow", []):           # e.g. the CHP: its heat into the tank, via the duty
            self.color(body, tuple(c + (h - c) * heater for c, h in zip(rgba[:3], col["heat"])), rgba[3])
        tw = s.twin_truth
        sim = col["sim"]
        for body, T in zip(self.b["twin_hot"]["layers"], tw["T_layers"]):
            self.color(body, tuple(0.55 * a + 0.45 * b for a, b in zip(col.heat(T), sim)), 0.75)
        self.color(self.b["twin_cold"]["layers"][0], tuple(0.55 * a + 0.45 * b for a, b in zip(col.cold(tw["T_cold"]), sim)),
                   0.75)
        p.configureDebugVisualizer(p.COV_ENABLE_RENDERING, 1)

    def _particles(self, leg: str, flow: float, prof: list[float], dt: float) -> None:
        pg = self.g["pipe"]
        L = pg["x1"] - pg["x0"]
        speed = flow * self.cfg["particles"]["speed_scale"] / L          # fraction of the leg per video second
        self.part_s[leg] = (self.part_s[leg] + speed * dt) % 1.0
        z = self.b["legs"][leg]["z"]
        for body, s in zip(self.b["legs"][leg]["parts"], self.part_s[leg]):
            k = min(int(s * SEGMENTS), SEGMENTS - 1)
            x = pg["x0"] + L * (s if leg == "supply" else 1 - s)
            p.resetBasePositionAndOrientation(body, [x, pg["y"], z], [0, 0, 0, 1])
            self.color(body, self.col.water(prof[k]) if flow > 0 else self.col["muted"], 1.0 if flow > 0 else 0.0)

    # ------------------------------------------------------------------ anchors for the HUD
    def anchors(self) -> dict[str, tuple[float, float, float]]:
        g, ht = self.g, self.g["hot_tank"]
        hz0, n = self.b["hot"]["z0"], len(self.cm.spec.hot_layers)
        a = {f"probe{i}": (ht["x"] - ht["radius"] - 0.01, ht["y"] - 0.02, hz0 + ht["height"] * (i + 0.5) / n)
             for i in range(n)}
        a.update({"meter_out_1": (g["meter_out_1"]["x"], 0, g["pipe"]["supply_z"] + 0.03),
                  "meter_in_2": (g["meter_in_2"]["x"], 0, g["pipe"]["supply_z"] + 0.03),
                  "cold_tank": (g["cold_tank"]["x"], g["cold_tank"]["y"], g["cold_tank"]["height"] + 0.1),
                  "drive": (g["drive_exchanger"]["x"], 0, g["drive_exchanger"]["z"] + 0.09),
                  "board_site1": self.b["boards"]["site1"]["pos"], "board_site2": self.b["boards"]["site2"]["pos"],
                  "twin": (ht["x"] + g["twin_offset"]["x"], ht["y"] + g["twin_offset"]["y"], ht["height"] + 0.08),
                  "ksd301": (ht["x"] + ht["radius"] + 0.02, ht["y"], hz0 + ht["height"] * 0.95)})
        return a

    # ------------------------------------------------------------------ camera + capture
    def render(self, eye, target, w: int, h: int, fov: float, supersample: float = 1.0
               ) -> tuple[np.ndarray, list[float], list[float]]:
        """The frame at w x h. PyBullet's GL renderer has no anti-aliasing: render supersample x larger and
        downscale (Lanczos)."""
        from PIL import Image
        view = p.computeViewMatrix(list(eye), list(target), [0, 0, 1])
        proj = p.computeProjectionMatrixFOV(fov, w / h, 0.01, 20)
        rw, rh = round(w * supersample), round(h * supersample)
        for attempt in range(BLACK_RETRIES):
            img = p.getCameraImage(rw, rh, view, proj, renderer=self.renderer, flags=p.ER_NO_SEGMENTATION_MASK,
                                   shadow=1, lightDirection=[0.4, -0.6, 1.0])
            rgb = np.reshape(np.asarray(img[2], dtype=np.uint8), (rh, rw, 4))[:, :, :3]
            if rgb.max() >= 12:          # the scene always has a light floor: an all-black image is a failed GL frame
                break
            if attempt == 0:
                log.warning("[RENDER] black GPU frame (PyBullet window minimised?): retrying")
            time.sleep(0.5)
        else:
            raise RuntimeError("the GPU render stays black: keep the PyBullet window visible (not minimised)")
        if (rw, rh) != (w, h):
            rgb = np.asarray(Image.fromarray(rgb).resize((w, h), Image.LANCZOS))
        return rgb, list(view), list(proj)

    @staticmethod
    def project(pt, view: list[float], proj: list[float], w: int, h: int) -> tuple[float, float] | None:
        V = np.asarray(view).reshape(4, 4).T
        P = np.asarray(proj).reshape(4, 4).T
        c = P @ V @ np.array([*pt, 1.0])
        if c[3] <= 0:
            return None
        nd = c[:3] / c[3]
        return (nd[0] + 1) / 2 * w, (1 - nd[1]) / 2 * h

    def close(self) -> None:
        p.disconnect()
