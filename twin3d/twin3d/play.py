"""Interactive mode with an operator console. The stack runs live (in-process source in a background
thread, paced to a playback speed); the 3D window follows it; the console sends LIVE COMMANDS that go
through the stack's own mechanisms (the keeper's validation, PlantSim's knobs, the STM32's interlocks):

  Contrôle   lose the controller · cut site 2's network · operator setpoints (replace the MPC)
  Jumeau     slow drift (+1.2 degC, under the divergence threshold) · divergence (+4 degC)
  Sécurité   T_top probe missing · thermal safety test (CHP forced, software clamp lifted)
  Preuve     alter one signed packet (the verifier rejects it: bad_sig)
  Procédé    process cold load (the real plant changes, the twin is not told)
  Lecture    speed, pause · Démo guidée (the scenario's `playback.demo` script)

3D window: mouse orbit / zoom / pan; keys + / - speed, space pause, q quit, and k n d v s t (commands).
The engine still adds nothing: every value on screen is the stack's."""

from __future__ import annotations

import ctypes
import logging
import math
import threading
import time
import tkinter as tk
from pathlib import Path
from typing import Any

import numpy as np
import pybullet as p
from PIL import ImageTk

from .contract_map import ContractMap
from .render.hud import FONT_DIR, Hud
from .render.scene import RigScene
from .scenarios import Scenario
from .sources import timeline
from .sources.inprocess import InProcessRun
from .state import SceneState

log = logging.getLogger("twin3d")
HUD_W, HUD_H = 1120, 630
PANEL_W = 400


def _hex(rgb) -> str:
    r, g, b = (round(255 * c) for c in rgb)
    return f"#{r:02x}{g:02x}{b:02x}"


def _load_private_fonts() -> str:
    """Barlow for the console (the dashboard's font), loaded for this process only."""
    try:
        for f in Path(FONT_DIR).glob("barlow-*.ttf"):
            ctypes.windll.gdi32.AddFontResourceExW(str(f), 0x10, 0)     # FR_PRIVATE
        return "Barlow"
    except Exception:  # noqa: BLE001 - not Windows, or no font: Tk's default
        return "Segoe UI"


class Player:
    def __init__(self, cm: ContractMap, sc: Scenario, cfg: dict[str, Any], sizing: dict[str, Any] | None, lang: str,
                 speed: float):
        self.cm, self.sc, self.cfg, self.sizing = cm, sc, cfg, sizing
        self.speed, self.paused, self.quit = float(speed), False, False
        self.lock = threading.Lock()
        self.states: list[SceneState] = []
        self.sim_t = 0.0
        self.run = InProcessRun(cm, sc, sizing)
        self.scene = RigScene(cm, cfg, gui=True, window=(1280, 760))
        cam = cfg.get("camera", {"distance": 1.6, "yaw": 20, "pitch": -25, "target": [0.6, 0.1, 0.05]})
        p.resetDebugVisualizerCamera(cam["distance"], cam["yaw"], cam["pitch"], cam["target"])
        p.configureDebugVisualizer(p.COV_ENABLE_KEYBOARD_SHORTCUTS, 0)
        self.hud = Hud(cm, cfg, lang, plant=sizing)
        self.col = self.scene.col
        self.labels: dict[str, int] = {}
        self.dev = {e.site: e.device for e in cm.entities.values() if e.source != "simulated"}
        self.toggles: dict[str, bool] = {}
        self.demo: list[dict[str, Any]] | None = None
        self.demo_t0 = 0.0
        threading.Thread(target=self._produce, daemon=True).start()

    # ------------------------------------------------------------------ the stack, in a thread
    def _produce(self) -> None:
        for s in self.run.run():
            while not self.quit and s.t_rel > self.sim_t + 30.0:
                time.sleep(0.02)
            if self.quit:
                return
            with self.lock:
                self.states.append(s)
                del self.states[:-240]
            for a in s.alerts:
                var = f"{a.get('twin', '')}.{a.get('variable', '')}".strip(".")
                self.run.log_command(f"ALERTE {a['type']} {a['state']} {var}")
        self.run.log_command(f"fin du scénario ({self.sc.hours:g} h simulées)")

    def _current(self) -> SceneState | None:
        with self.lock:
            if not self.states:
                return None
            self.sim_t = min(self.sim_t, self.states[-1].t_rel)
            return timeline.sample(list(self.states), self.sim_t)

    # ------------------------------------------------------------------ commands
    def cmd(self, key: str, on: bool) -> None:
        """One console / keyboard command, through InProcessRun.command (the stack's own knobs)."""
        r = self.run
        self.toggles[key] = on
        if key == "keeper":
            fr = ("Contrôleur perdu : 60 s plus tard, chaque automate passe en secours local (thermostat)" if on
                  else "Contrôleur rétabli : les consignes du MPC reprennent")
            r.command("keeper_stop", on, {"fr": fr, "en": fr}, text=fr)
        elif key == "netcut":
            fr = ("Site 2 coupé du réseau : plus de consigne, plus de paquet ; secours local après 60 s" if on
                  else "Site 2 de retour sur le réseau")
            r.command("netcut", {self.dev["site2"]} if on else None, {"fr": fr, "en": fr}, text=fr)
        elif key in ("drift", "divergence"):
            self.toggles["divergence" if key == "drift" else "drift"] = False
            off = 1.2 if key == "drift" else 4.0
            if on:
                fr = f"Jumeau biaisé de +{off:g} °C : " + (
                    "sous le seuil de 2 °C, le CUSUM l'accumule et lève une dérive" if key == "drift"
                    else "au-dessus du seuil de 2 °C, divergence immédiate")
            else:
                fr = "Biais du jumeau retiré : les alertes retombent"
            r.command("twin_offset", off if on else None, {"fr": fr, "en": fr}, text=fr)
        elif key == "sensor":
            fr = ("Sonde T_top absente (panne injectée) : le verrou tient le chauffage à 0" if on
                  else "Sonde T_top rétablie : le verrou se relâche")
            r.command("sensor_dropout", {self.dev["site1"]} if on else None, {"fr": fr, "en": fr}, text=fr)
        elif key == "safety":
            fr = ("Test : chauffage forcé à 100 %, verrou logiciel levé ; seul le thermostat de sécurité (60 °C) protège"
                  if on else "Fin du test de sécurité : verrou logiciel rétabli")
            r.command("force_heater", 1.0 if on else None, {"fr": fr, "en": fr}, text=fr)
            r.command("clamp_off", 99 if on else None, text="verrou logiciel " + ("levé" if on else "rétabli"))
        elif key == "tamper":
            fr = "Un paquet signé est modifié après signature : le vérificateur le rejette (bad_sig)"
            r.command("tamper", True, {"fr": fr, "en": fr}, hold_s=600, text=fr)
            self.toggles[key] = False
        elif key == "operator":
            self._operator(on)
        self._refresh_buttons()

    def _operator(self, on: bool) -> None:
        if on:
            s = self._current()
            base = (s.plan.duties if s and s.plan else {}) or {}
            for m, var in self.sliders.items():
                var.set(round(base.get(m, s.duties.get(m, 0.0) if s else 0.0), 2))
            fr = "Mode opérateur : vos consignes passent par le keeper (validées) et remplacent le MPC"
        else:
            fr = "Fin du mode opérateur : le MPC reprend la main"
        self.run.command("manual", self._manual() if on else None, {"fr": fr, "en": fr}, text=fr)
        for w in self.slider_widgets:
            w.configure(state="normal" if on else "disabled")

    def _manual(self) -> dict[str, float]:
        return {m: float(v.get()) for m, v in self.sliders.items()}

    def _slider_moved(self, _=None) -> None:
        if self.toggles.get("operator"):
            self.run.command("manual", self._manual(), text="consignes opérateur "
                             + ", ".join(f"{m} {v:.2f}" for m, v in self._manual().items()))

    def _cold_load(self) -> None:
        self._load_pending = None
        f = float(self.load_var.get())
        fr = f"Charge froide du procédé ×{f:.1f} : le MPC s'adapte ; le jumeau, qui ne la connaît pas, signale l'écart"
        self.run.command("cold_load", f if abs(f - 1.0) > 1e-6 else None, {"fr": fr, "en": fr}, text=fr)

    def _cold_load_debounced(self) -> None:
        if self._load_pending is not None:
            self.root.after_cancel(self._load_pending)
        self._load_pending = self.root.after(400, self._cold_load)

    # ------------------------------------------------------------------ guided demo
    def start_demo(self) -> None:
        """The button toggles: a press during a demo stops it (it never restarts on a second press)."""
        if self.demo:
            self.demo = None
            self.run.log_command("DÉMO GUIDÉE : arrêtée")
            self.demo_btn.configure(text="★  Démo guidée")
            return
        steps = self.sc.playback.get("demo")
        if not steps:
            self.run.log_command("pas de démo guidée pour ce scénario")
            return
        self.demo, self.demo_t0 = [dict(x) for x in steps], self.sim_t
        self.demo_btn.configure(text="■  Arrêter la démo")
        self.run.log_command("DÉMO GUIDÉE : départ")

    def _demo_tick(self) -> None:
        if not self.demo:
            return
        while self.demo and self.sim_t >= self.demo_t0 + self.demo[0]["at_s"]:
            step = self.demo.pop(0)
            if "cmd" in step:
                key, on = step["cmd"], step.get("on", True)
                if key == "cold_load":
                    self.load_var.set(step.get("value", 1.0))
                    self._cold_load()
                else:
                    self.cmd(key, on)
            if "caption" in step:
                self.run.command("_caption", None, {"fr": step["caption"], "en": step.get("en", step["caption"])},
                                 hold_s=step.get("hold_s", 900), text=f"démo : {step['caption']}")
            if "speed" in step:
                self.speed = float(step["speed"])
                self.speed_var.set(math.log10(self.speed))
        if not self.demo:
            self.demo = None
            self.demo_btn.configure(text="★  Démo guidée")
            self.run.log_command("DÉMO GUIDÉE : fin")

    # ------------------------------------------------------------------ 3D window input + labels
    def _keys(self) -> None:
        keymap = {ord("k"): "keeper", ord("n"): "netcut", ord("d"): "drift", ord("v"): "divergence",
                  ord("s"): "sensor", ord("t"): "tamper"}
        for k, st in p.getKeyboardEvents().items():
            if not st & p.KEY_WAS_TRIGGERED:
                continue
            if k in (ord("+"), ord("=")):
                self.speed = min(2000.0, self.speed * 2)
                self.speed_var.set(math.log10(self.speed))
            elif k == ord("-"):
                self.speed = max(10.0, self.speed / 2)
                self.speed_var.set(math.log10(self.speed))
            elif k == ord(" "):
                self.toggle_pause()
            elif k == ord("q"):
                self.quit = True
            elif k in keymap:
                key = keymap[k]
                self.cmd(key, not self.toggles.get(key, False))

    def _prop_top(self, name: str) -> tuple[float, float, float]:
        pr = next((x for x in self.cfg.get("props", []) if x.get("name") == name), None)
        if pr is None:
            return self.scene.anchors()["ksd301"]
        x, y, z = pr["pos"]
        return (x, y, z + pr.get("half", [0, 0, 0.05])[2] + 0.04)

    def _labels(self, s: SceneState) -> None:
        spec, a = self.cm.spec, self.scene.anchors()
        top = (s.values.get(spec.tank_hot) or {}).get(spec.hot_layers[0])
        cold = (s.values.get(spec.tank_cold) or {}).get(spec.cold_var)
        flow = (s.values.get(spec.meter_out) or {}).get("flow")
        heat = (s.values.get(spec.heater) or {}).get("P_heater")
        items = {"tank": (a["probe3"], f"{spec.hot_layers[0]} {self.hud.num(top, 1, 'C')}", self.col.heat(top)),
                 "cold": (a["cold_tank"], f"{spec.cold_var} {self.hud.num(cold, 1, 'C')}", self.col.cold(cold)),
                 "flow": (a["meter_out_1"], f"{self.hud.num(flow, 0, 'L/min')}", (0.1, 0.1, 0.12)),
                 "heat": (self._prop_top("chp"), f"CHP {self.hud.num(heat, 0, 'W')}", self.col["heat"])}
        for key, (pos, text, rgb) in items.items():
            kw = {"replaceItemUniqueId": self.labels[key]} if key in self.labels else {}
            self.labels[key] = p.addUserDebugText(text.replace(" ", " "), list(pos), textColorRGB=list(rgb),
                                                  textSize=1.3, **kw)

    def toggle_pause(self) -> None:
        self.paused = not self.paused
        self.pause_btn.configure(text="▶  Reprendre" if self.paused else "⏸  Pause")

    # ------------------------------------------------------------------ the console
    def _build_console(self, root: tk.Tk) -> None:
        font = _load_private_fonts()
        col = self.col
        ink, ink2, bg = _hex(col["ink"]), _hex(col["ink2"]), "#ffffff"
        panel = tk.Frame(root, bg=bg, width=PANEL_W)
        panel.grid(row=0, column=1, rowspan=2, sticky="ns")
        tk.Label(panel, text="PUPITRE OPÉRATEUR", bg=ink, fg="white", font=(font, 15, "bold"),
                 anchor="w", padx=14, pady=8).pack(fill="x")
        tk.Label(panel, text="commandes en direct, appliquées par le code de la pile", bg=bg, fg=ink2,
                 font=(font, 10), anchor="w", padx=14).pack(fill="x", pady=(2, 6))
        self.buttons: dict[str, tuple[tk.Button, str]] = {}

        def section(title: str, accent) -> tk.Frame:
            f = tk.Frame(panel, bg=bg)
            f.pack(fill="x", padx=12, pady=(6, 0))
            tk.Frame(f, bg=_hex(accent), width=4, height=20).pack(side="left", padx=(0, 8))
            tk.Label(f, text=title, bg=bg, fg=ink, font=(font, 12, "bold")).pack(side="left")
            body = tk.Frame(panel, bg=bg)
            body.pack(fill="x", padx=12, pady=(2, 2))
            return body

        def button(parent, key: str, text: str, accent, toggle: bool = True):
            def press():
                self.cmd(key, not self.toggles.get(key, False) if toggle else True)
            b = tk.Button(parent, text=text, command=press, relief="flat", bd=0, bg="#eef1f4", fg=ink,
                          activebackground=_hex(accent), activeforeground="white", font=(font, 11), anchor="w",
                          padx=10, pady=5, cursor="hand2")
            b.pack(fill="x", pady=2)
            self.buttons[key] = (b, _hex(accent))

        def scale(parent, label: str, var: tk.DoubleVar, lo: float, hi: float, step: float, **kw) -> tk.Scale:
            row = tk.Frame(parent, bg=bg)
            row.pack(fill="x")
            tk.Label(row, text=label, bg=bg, fg=ink2, font=(font, 10), width=12, anchor="w").pack(side="left")
            w = tk.Scale(row, variable=var, from_=lo, to=hi, resolution=step, orient="horizontal", length=240,
                         bg=bg, highlightthickness=0, troughcolor="#e3e8ed", font=(font, 9), **kw)
            w.pack(side="left")
            return w

        body = section("Contrôle", col["ok"])
        button(body, "keeper", "Perdre le contrôleur (keeper)   [k]", col["caution"])
        button(body, "netcut", "Couper le réseau du site 2   [n]", col["caution"])
        button(body, "operator", "Mode opérateur : mes consignes remplacent le MPC", col["ai"])
        self.sliders: dict[str, tk.DoubleVar] = {}
        self.slider_widgets = []
        spec = self.cm.spec
        for m in (spec.heater, spec.chiller):
            v = tk.DoubleVar(value=0.5)
            self.sliders[m] = v
            self.slider_widgets.append(scale(body, m, v, 0.0, 1.0, 0.05, command=self._slider_moved, state="disabled"))

        body = section("Jumeau numérique (site 3)", col["sim"])
        button(body, "drift", "Dérive lente du jumeau (+1,2 °C)   [d]", col["sim"])
        button(body, "divergence", "Divergence du jumeau (+4 °C)   [v]", col["warning"])

        body = section("Sécurité", col["warning"])
        button(body, "sensor", "Sonde T_top absente   [s]", col["warning"])
        button(body, "safety", "Test sécurité thermique (forcer, lever le verrou)", col["warning"])

        body = section("Preuve", col["proof"])
        button(body, "tamper", "Altérer un paquet signé   [t]", col["proof"], toggle=False)

        body = section("Procédé", col["cold"])
        self.load_var = tk.DoubleVar(value=1.0)
        self._load_pending = None
        scale(body, "charge froide ×", self.load_var, 0.5, 2.0, 0.1,
              command=lambda _=None: self._cold_load_debounced())

        body = section("Lecture", col["ink2"])
        self.speed_var = tk.DoubleVar(value=math.log10(self.speed))
        scale(body, "vitesse (log)", self.speed_var, 1.0, 3.3, 0.05, showvalue=False,
              command=lambda _=None: setattr(self, "speed", 10 ** float(self.speed_var.get())))
        row = tk.Frame(body, bg=bg)
        row.pack(fill="x", pady=(4, 6))
        self.speed_lbl = tk.Label(row, text="", bg=bg, fg=ink, font=(font, 11, "bold"), width=7, anchor="w")
        self.speed_lbl.pack(side="left")
        self.pause_btn = tk.Button(row, text="⏸  Pause", command=self.toggle_pause, relief="flat", bg="#eef1f4", fg=ink,
                                   font=(font, 11), padx=10, pady=4, cursor="hand2")
        self.pause_btn.pack(side="left", padx=(0, 6))
        self.demo_btn = tk.Button(row, text="★  Démo guidée", command=self.start_demo, relief="flat", bg=_hex(col["ai"]),
                                  fg="white", activebackground=_hex(col["ok"]), activeforeground="white",
                                  font=(font, 11, "bold"), padx=12, pady=4, cursor="hand2")
        self.demo_btn.pack(side="left")

        logf = tk.Frame(root, bg=bg)
        logf.grid(row=1, column=0, sticky="nsew")
        tk.Label(logf, text="Journal : commandes et alertes (heure simulée)", bg=bg, fg=ink2, font=(font, 10),
                 anchor="w", padx=8).pack(fill="x")
        self.log_box = tk.Text(logf, height=7, bg="#f7f9fb", fg=ink, font=(font, 10), relief="flat", padx=8)
        self.log_box.pack(fill="both", expand=True)
        for tag, c in (("alert", col["warning"]), ("cmd", col["ai"]), ("demo", col["proof"])):
            self.log_box.tag_configure(tag, foreground=_hex(c))
        self.log_seen = 0

    def _refresh_buttons(self) -> None:
        for key, (b, accent) in self.buttons.items():
            on = self.toggles.get(key, False)
            b.configure(bg=accent if on else "#eef1f4", fg="white" if on else _hex(self.col["ink"]))

    def _refresh_log(self) -> None:
        with self.run.live_lock:
            new = self.run.command_log[self.log_seen:]
            self.log_seen = len(self.run.command_log)
        for t_rel, text in new:
            h, m = divmod(int(t_rel) // 60, 60)
            tag = "alert" if text.startswith("ALERTE") else "demo" if text.startswith(("démo", "DÉMO")) else "cmd"
            self.log_box.insert("end", f"{h:02d}:{m:02d}  {text}\n", tag)
            self.log_box.see("end")

    # ------------------------------------------------------------------ the loop (Tk drives it)
    def run_ui(self) -> None:
        root = self.root = tk.Tk()
        root.title(f"twin3d · {self.sc.id} · Pupitre opérateur · Prévoir · Planifier · Agir")
        root.configure(bg="#ffffff")
        hud_lbl = tk.Label(root, bg="#eef1f4")
        hud_lbl.grid(row=0, column=0)
        self._build_console(root)
        blank = np.full((1080, 1920, 3), (238, 241, 244), dtype=np.uint8)
        st = {"wall": time.perf_counter(), "hud": 0.0, "lab": 0.0, "img": None}

        def stop():
            self.quit = True
            root.destroy()

        def tick():
            if self.quit:
                stop()
                return
            try:
                self._keys()
            except p.error:
                stop()
                return
            now = time.perf_counter()
            dt, st["wall"] = now - st["wall"], now
            if not self.paused:
                self.sim_t += dt * self.speed
            self.speed_lbl.configure(text=f"×{self.speed:.0f}")
            self._demo_tick()
            s = self._current()
            if s is not None:
                try:
                    self.scene.update(s, dt)
                    if now - st["lab"] > 1.0:
                        self._labels(s)
                        st["lab"] = now
                except p.error:
                    stop()
                    return
                if now - st["hud"] > 0.5:
                    img = self.hud.draw(blank, s, {}, speed=0 if self.paused else self.speed)
                    st["img"] = ImageTk.PhotoImage(img.resize((HUD_W, HUD_H)))
                    hud_lbl.configure(image=st["img"])
                    st["hud"] = now
                    self._refresh_log()
            root.after(33, tick)

        root.protocol("WM_DELETE_WINDOW", stop)
        root.after(100, tick)
        root.mainloop()
        self.quit = True
        try:
            self.scene.close()
        except p.error:
            pass
