"""HUD compositor: draws on a rendered frame what SceneState says, with the dashboard's palette, its
French labels and Barlow (converted once from the dashboard's vendored .woff2, OFL). Values carry
their label (mesuré / estimé / émulé (loi COP) / SIMULÉ / modèle); a missing value says so."""

from __future__ import annotations

import logging
import math
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from ..contract_map import LABEL_FR, ContractMap
from ..state import SceneState
from .colors import Colors

log = logging.getLogger("twin3d")
REPO = Path(__file__).resolve().parents[3]
FONT_SRC = REPO / "dashboard" / "web" / "fonts"
FONT_DIR = Path(__file__).resolve().parents[2] / "build" / "fonts"
NB = " "            # Barlow has no U+202F / U+2009: plain no-break space
MODE_FR = {"boot_safe": "démarrage sûr", "remote": "consignes MPC", "local_fallback": "secours local", None: "hors ligne"}
TXT = {
    "fr": {"title": "ARGONAUTS · jumeau numérique du banc", "sim": "SIMULATION",
           "sub": "rig_model (PlantSim) · planificateur edge_ai · jumeau argogw — le code de la démo, rejoué",
           "site1": "Site 1 · chaleur", "site2": "Site 2 · froid", "pipe": "pipe_12", "twin": "Jumeau (site 3)",
           "prevoir": "Prévoir", "planifier": "Planifier", "agir": "Agir",
           "prev_cap": "températures ambiantes prévues", "plan_cap": "trajectoires prévues (horizon 3 h)",
           "agir_cap": "consigne › keeper › carte (appliqué)", "ttl": "repli local dans", "keeper_stop": "keeper arrêté",
           "proof": "Preuve", "local": "locale, non ancrée", "verified": "paquets signés vérifiés", "rejected": "rejet",
           "out_range": "hors plage", "waiting": "en attente de données", "soc": "SOC indicatif",
           "solved": "MILP HiGHS, résolu en", "fixed": "plan fixe (démo)", "operator": "CONSIGNE OPÉRATEUR · MPC suspendu", "tampered": "ALTÉRÉ", "day": "J"},
    "en": {"title": "ARGONAUTS · digital twin of the rig", "sim": "SIMULATION",
           "sub": "rig_model (PlantSim) · edge_ai planner · argogw twin: the demo's code, replayed",
           "site1": "Site 1 · heat", "site2": "Site 2 · cold", "pipe": "pipe_12", "twin": "Twin (site 3)",
           "prevoir": "Forecast", "planifier": "Plan", "agir": "Act",
           "prev_cap": "forecast room temperatures", "plan_cap": "predicted trajectories (3 h horizon)",
           "agir_cap": "setpoint › keeper › board (applied)", "ttl": "local fallback in", "keeper_stop": "keeper stopped",
           "proof": "Proof", "local": "local, not anchored", "verified": "signed packets verified", "rejected": "rejected",
           "out_range": "out of range", "waiting": "waiting for data", "soc": "indicative SOC",
           "solved": "MILP HiGHS, solved in", "fixed": "fixed plan (demo)", "operator": "OPERATOR SETPOINT · MPC suspended", "tampered": "TAMPERED", "day": "D"},
}


def _fonts() -> dict[str, Path]:
    """Barlow .ttf from the dashboard's vendored .woff2 (fontTools; OFL allows it)."""
    from fontTools.ttLib import TTFont
    FONT_DIR.mkdir(parents=True, exist_ok=True)
    out = {}
    for w in (400, 500, 600):
        dst = FONT_DIR / f"barlow-{w}.ttf"
        if not dst.exists():
            f = TTFont(str(FONT_SRC / f"barlow-{w}.woff2"))
            f.flavor = None
            f.save(str(dst))
        out[str(w)] = dst
    return out


class Hud:
    def __init__(self, cm: ContractMap, cfg: dict[str, Any], lang: str = "fr", plant: dict[str, Any] | None = None):
        self.cm, self.col, self.t = cm, Colors(cfg), dict(TXT[lang])
        self.names = cfg.get("labels", {"meter": "YF-S201", "cutoff": "KSD301 (60 °C)", "board": "STM32 + ESP32"})
        if plant:                                   # factory scale: the sizing file's labels (assumptions, said so)
            self.t["title"] = plant[f"plant_{lang}"]
            self.t["sub"] = plant[f"cold_side_note_{lang}"]
            self.t["sim"] = plant[f"label_{lang}"].split(" · ")[0]
        self.lang = lang
        self.paths = _fonts()
        self._cache: dict[tuple[str, int], ImageFont.FreeTypeFont] = {}
        self.dev = {e.site: e.device for e in cm.entities.values() if e.source != "simulated"}
        self.spec = cm.spec

    def font(self, w: str, size: int) -> ImageFont.FreeTypeFont:
        k = (w, size)
        if k not in self._cache:
            self._cache[k] = ImageFont.truetype(str(self.paths[w]), size)
        return self._cache[k]

    # ------------------------------------------------------------------ formatting
    def num(self, v: Any, nd: int = 1, unit: str = "") -> str:
        if v is None or (isinstance(v, float) and not math.isfinite(v)):
            return self.t["waiting"]
        if unit == "W" and abs(v) >= 10000:          # factory scale: kW
            v, nd, unit = v / 1000.0, 1 if abs(v) < 100000 else 0, "kW"
        s = f"{v:.{nd}f}"
        if self.lang == "fr":
            s = s.replace(".", ",")
        return s + (NB + unit if unit else "")

    def val(self, s: SceneState, m: str, v: str) -> Any:
        return (s.values.get(m) or {}).get(v)

    # ------------------------------------------------------------------ primitives
    def card(self, d: ImageDraw.ImageDraw, box, title: str, accent, dashed: bool = False, sc: float = 1.0):
        x0, y0, x1, _ = box
        d.rounded_rectangle(box, radius=int(12 * sc), fill=(255, 255, 255, 228), outline=self.col.u8(accent, 255) if dashed
                            else (205, 212, 219, 255), width=max(1, int(2 * sc)))
        if dashed:                                         # site3 is always badged SIMULÉ, violet, dashed
            for x in range(int(x0) + 8, int(x1) - 8, int(18 * sc)):
                d.line([(x, y0), (x + 9 * sc, y0)], fill=(255, 255, 255, 255), width=max(1, int(2 * sc)))
        d.rectangle([x0 + 1, y0 + int(10 * sc), x0 + int(5 * sc), y0 + int(34 * sc)], fill=self.col.u8(accent))
        d.text((x0 + 16 * sc, y0 + 9 * sc), title, font=self.font("600", int(21 * sc)), fill=self.col.u8(self.col["ink"]))

    def badge(self, d, xy, text: str, color, sc: float, align_right: bool = False):
        f = self.font("600", int(15 * sc))
        w = d.textlength(text, font=f) + 18 * sc
        x, y = xy
        if align_right:
            x -= w
        d.rounded_rectangle([x, y, x + w, y + 24 * sc], radius=int(12 * sc), fill=self.col.u8(color))
        d.text((x + 9 * sc, y + 3 * sc), text, font=f, fill=(255, 255, 255, 255))
        return w

    def tag(self, d, text: str, color, sc: float) -> str:
        return text

    def row(self, d, x, y, label: str, value: str, kind: str, sc: float, chip=None, w: float = 380):
        f, fs = self.font("500", int(18 * sc)), self.font("400", int(13 * sc))
        if chip is not None:
            d.rounded_rectangle([x, y + 4 * sc, x + 14 * sc, y + 18 * sc], radius=int(3 * sc), fill=self.col.u8(chip))
            x2 = x + 22 * sc
        else:
            x2 = x
        d.text((x2, y), label, font=f, fill=self.col.u8(self.col["ink2"]))
        vf = self.font("600", int(19 * sc))
        vw = d.textlength(value, font=vf)
        d.text((x + w * sc - vw - 92 * sc, y - 1 * sc), value, font=vf, fill=self.col.u8(self.col["ink"]))
        kc = {"simulated": self.col["sim"], "emulated": self.col["caution"], "estimated": self.col["ai"],
              "model": self.col["muted"]}.get(kind, self.col["ink2"])
        d.text((x + w * sc - 86 * sc, y + 3 * sc), LABEL_FR.get(kind, kind) if self.lang == "fr" else kind,
               font=fs, fill=self.col.u8(kc))

    def bar(self, d, box, frac: float, color, back=(225, 230, 235, 255)):
        x0, y0, x1, y1 = box
        d.rounded_rectangle(box, radius=int((y1 - y0) / 2), fill=back)
        if frac > 0:
            d.rounded_rectangle([x0, y0, x0 + max(y1 - y0, (x1 - x0) * min(1.0, frac)), y1], radius=int((y1 - y0) / 2),
                                fill=self.col.u8(color))

    def chart(self, d, box, series: list[tuple[list[float], Any, str]], lo: float, hi: float, sc: float,
              hlines=(), x_label: str = ""):
        x0, y0, x1, y1 = box
        d.rectangle(box, fill=(247, 249, 251, 255))
        fy = lambda v: y1 - (v - lo) / (hi - lo) * (y1 - y0)
        f = self.font("400", int(12 * sc))
        for v in range(int(math.ceil(lo / 5) * 5), int(hi) + 1, 5):
            d.line([(x0, fy(v)), (x1, fy(v))], fill=(228, 232, 236, 255), width=1)
            d.text((x0 - 26 * sc, fy(v) - 7 * sc), f"{v}", font=f, fill=self.col.u8(self.col["ink2"]))
        for v, color, text in hlines:
            d.line([(x0, fy(v)), (x1, fy(v))], fill=self.col.u8(color), width=max(1, int(2 * sc)))
            d.text((x1 - d.textlength(text, font=f) - 4, fy(v) - 15 * sc), text, font=f, fill=self.col.u8(color))
        for ys, color, _ in series:
            if not ys:
                continue
            n = len(ys)
            pts = [(x0 + (x1 - x0) * k / max(1, n - 1), fy(max(lo, min(hi, v)))) for k, v in enumerate(ys)]
            d.line(pts, fill=self.col.u8(color), width=max(2, int(3 * sc)), joint="curve")
        if x_label:
            d.text((x0, y1 + 3 * sc), x_label, font=f, fill=self.col.u8(self.col["ink2"]))

    # ------------------------------------------------------------------ the HUD
    def draw(self, frame: np.ndarray, s: SceneState, anchors_px: dict[str, tuple[float, float] | None],
             speed: float | None = None, show_panels: bool = True) -> Image.Image:
        H, W = frame.shape[:2]
        sc = W / 1920
        img = Image.fromarray(frame).convert("RGBA")
        ov = Image.new("RGBA", img.size, (0, 0, 0, 0))
        d = ImageDraw.Draw(ov)
        t, col = self.t, self.col
        # title + clock
        d.text((28 * sc, 20 * sc), t["title"], font=self.font("600", int(34 * sc)), fill=col.u8(col["ink"]))
        d.text((30 * sc, 62 * sc), t["sub"], font=self.font("400", int(17 * sc)), fill=col.u8(col["ink2"]))
        day, rem = divmod(int(s.t_rel), 86400)
        clock = f"{t['day']}{day + 1} · {rem // 3600:02d}:{rem % 3600 // 60:02d}"
        fx = W - 28 * sc
        bw = self.badge(d, (fx, 22 * sc), t["sim"], col["sim"], sc, align_right=True)
        cf = self.font("600", int(30 * sc))
        cw = d.textlength(clock, font=cf)
        d.text((fx - bw - cw - 16 * sc, 16 * sc), clock, font=cf, fill=col.u8(col["ink"]))
        if speed:
            sp = f"×{speed:,.0f}".replace(",", NB)
            d.text((fx - bw - 16 * sc - d.textlength(sp, font=self.font("500", int(18 * sc))), 54 * sc), sp,
                   font=self.font("500", int(18 * sc)), fill=col.u8(col["ink2"]))
        self._anchored(d, s, anchors_px, sc)
        if show_panels:
            self._sites(d, s, W, sc)
            self._ppa(d, s, W, H, sc)
            self._twin(d, s, sc)
            self._proof(d, s, W, sc)
        if s.caption:
            text = s.caption.get(self.lang, s.caption.get("fr", ""))
            f = self.font("600", int(26 * sc))
            tw = d.textlength(text, font=f)
            cx, cy = W / 2, (H - 330 * sc) if show_panels else (H - 90 * sc)
            d.rounded_rectangle([cx - tw / 2 - 22 * sc, cy - 10 * sc, cx + tw / 2 + 22 * sc, cy + 34 * sc], radius=int(10 * sc),
                                fill=(24, 34, 44, 215))
            d.text((cx - tw / 2, cy - 4 * sc), text, font=f, fill=(255, 255, 255, 255))
        return Image.alpha_composite(img, ov).convert("RGB")

    def _anchored(self, d, s, apx, sc):
        f = self.font("600", int(15 * sc))
        hot = self.spec.tank_hot
        for i, var in enumerate(reversed(self.spec.hot_layers)):        # probes bottom -> top
            pt = apx.get(f"probe{i}")
            v = self.val(s, hot, var)
            if pt:
                text = f"{var} {self.num(v, 1, '°C')}"
                w = d.textlength(text, font=f)
                d.rounded_rectangle([pt[0] - w - 18 * sc, pt[1] - 11 * sc, pt[0] - 6 * sc, pt[1] + 11 * sc], radius=int(6 * sc),
                                    fill=(255, 255, 255, 220))
                d.text((pt[0] - w - 12 * sc, pt[1] - 9 * sc), text, font=f, fill=self.col.u8(self.col.heat(v)))
        for key, meter in (("meter_out_1", self.spec.meter_out), ("meter_in_2", self.spec.meter_in)):
            pt = apx.get(key)
            flow = self.val(s, meter, "flow")
            if pt:
                ok = flow is not None and flow >= self.spec.flow_range_min
                text = f"{self.names['meter']} {self.num(flow, 0 if (flow or 0) >= 100 else 2, 'L/min')}" + ("" if ok else f" · {self.t['out_range']}")
                w = d.textlength(text, font=f)
                d.rounded_rectangle([pt[0] - w / 2 - 8 * sc, pt[1] - 26 * sc, pt[0] + w / 2 + 8 * sc, pt[1] - 4 * sc],
                                    radius=int(6 * sc), fill=(255, 255, 255, 220))
                d.text((pt[0] - w / 2, pt[1] - 24 * sc), text, font=f,
                       fill=self.col.u8(self.col["ink"] if ok else self.col["muted"]))
        for site in ("site1", "site2"):
            pt = apx.get(f"board_{site}")
            mode = s.modes.get(self.dev[site])
            if pt:
                text = f"{self.names['board']} · {MODE_FR.get(mode, mode) if self.lang == 'fr' else (mode or 'offline')}"
                w = d.textlength(text, font=f)
                d.rounded_rectangle([pt[0] - w / 2 - 10 * sc, pt[1] + 8 * sc, pt[0] + w / 2 + 10 * sc, pt[1] + 32 * sc],
                                    radius=int(12 * sc), fill=self.col.u8(self.col.mode(mode), 235))
                d.text((pt[0] - w / 2, pt[1] + 10 * sc), text, font=f, fill=(255, 255, 255, 255))
        pt = apx.get("twin")
        if pt:
            self.badge(d, (pt[0] + 34 * sc, pt[1] - 6 * sc), "SIMULÉ · site3" if self.lang == "fr" else "SIMULATED · site3",
                       self.col["sim"], sc)

    def _sites(self, d, s, W, sc):
        col, t, spec = self.col, self.t, self.spec
        x, w = W - 430 * sc, 404
        # site 1
        y = 100 * sc
        self.card(d, [x, y, x + w * sc, y + 300 * sc], t["site1"], col["heat"], sc=sc)
        mode = s.modes.get(self.dev["site1"])
        self.badge(d, (x + w * sc - 14 * sc, y + 10 * sc), MODE_FR.get(mode, mode) if self.lang == "fr" else str(mode),
                   col.mode(mode), sc, align_right=True)
        yy = y + 48 * sc
        for var in spec.hot_layers:
            v = self.val(s, spec.tank_hot, var)
            self.row(d, x + 16 * sc, yy, var, self.num(v, 1, "°C"), self.cm.label(spec.tank_hot, var), sc, col.heat(v), w=w - 30)
            yy += 27 * sc
        ph = self.val(s, spec.heater, "P_heater")
        self.row(d, x + 16 * sc, yy, "P_heater", self.num(ph, 0, "W"), self.cm.label(spec.heater, "P_heater"), sc, w=w - 30)
        yy += 27 * sc
        trip = self.val(s, spec.heater, "cutoff_tripped")
        self.row(d, x + 16 * sc, yy, self.names["cutoff"], ("OUVERT" if trip else "fermé") if self.lang == "fr" else
                 ("OPEN" if trip else "closed"), self.cm.label(spec.heater, "cutoff_tripped"), sc, w=w - 30)
        yy += 34 * sc
        layers = [self.val(s, spec.tank_hot, v) for v in spec.hot_layers]
        if all(isinstance(v, (int, float)) for v in layers):           # dashboard store.js soc(): mean of the layers
            soc = (sum(layers) / len(layers) - spec.T_in_min) / (spec.T_max_mpc - spec.T_in_min)
            self.bar(d, [x + 16 * sc, yy, x + (w - 110) * sc, yy + 14 * sc], max(0.0, min(1.0, soc)), col["heat"])
            d.text((x + (w - 100) * sc, yy - 3 * sc), f"{t['soc']} {self.num(100 * max(0, min(1, soc)), 0, '%')}",
                   font=self.font("400", int(13 * sc)), fill=col.u8(col["ink2"]))
        # site 2
        y = 414 * sc
        self.card(d, [x, y, x + w * sc, y + 248 * sc], t["site2"], col["cold"], sc=sc)
        mode = s.modes.get(self.dev["site2"])
        self.badge(d, (x + w * sc - 14 * sc, y + 10 * sc), MODE_FR.get(mode, mode) if self.lang == "fr" else str(mode),
                   col.mode(mode), sc, align_right=True)
        yy = y + 48 * sc
        tc = self.val(s, spec.tank_cold, spec.cold_var)
        self.row(d, x + 16 * sc, yy, spec.cold_var, self.num(tc, 1, "°C"), self.cm.label(spec.tank_cold, spec.cold_var), sc,
                 col.cold(tc), w=w - 30)
        yy += 27 * sc
        td = self.val(s, spec.meter_in, "T_supply")
        self.row(d, x + 16 * sc, yy, f"T_drive (porte {spec.T_drive_min:.0f}/{spec.T_drive_min + 1:.0f})",
                 self.num(td, 1, "°C"), self.cm.label(spec.meter_in, "T_supply"), sc, col.heat(td), w=w - 30)
        yy += 27 * sc
        for var, nd, unit in (("duty", 2, ""), ("Q_drive", 0, "W"), ("Q_cold", 0, "W")):
            v = self.val(s, spec.chiller, var)
            self.row(d, x + 16 * sc, yy, f"Peltier {var}" if var == "duty" else var, self.num(v, nd, unit),
                     self.cm.label(spec.chiller, var), sc, w=w - 30)
            yy += 27 * sc
        inter = s.interlocks.get(self.dev["site2"], {})
        if inter.get("chiller_inhibit"):
            self.badge(d, (x + 16 * sc, yy + 2 * sc), "verrou Peltier engagé" if self.lang == "fr" else "Peltier interlock",
                       col["caution"], sc)

    def _ppa(self, d, s, W, H, sc):
        col, t, spec = self.col, self.t, self.spec
        y0, y1 = H - 292 * sc, H - 18 * sc
        x0, x1 = 18 * sc, W - 446 * sc
        d.rounded_rectangle([x0, y0, x1, y1], radius=int(14 * sc), fill=(255, 255, 255, 232), outline=(205, 212, 219, 255),
                            width=max(1, int(2 * sc)))
        cols = [(x0, x0 + 330 * sc, t["prevoir"], t["prev_cap"]), (x0 + 330 * sc, x0 + 930 * sc, t["planifier"], t["plan_cap"]),
                (x0 + 930 * sc, x1, t["agir"], t["agir_cap"])]
        for cx0, cx1, title, cap in cols:
            d.text((cx0 + 18 * sc, y0 + 12 * sc), title, font=self.font("600", int(24 * sc)), fill=col.u8(col["ai"]))
            d.text((cx0 + 18 * sc, y0 + 42 * sc), cap, font=self.font("400", int(14 * sc)), fill=col.u8(col["ink2"]))
            if cx0 > x0:
                d.line([(cx0, y0 + 14 * sc), (cx0, y1 - 14 * sc)], fill=(225, 230, 235, 255), width=1)
        plan = s.plan
        H_steps = len(plan.T_pred[0]) if plan and plan.T_pred else 37
        # Prévoir: the planner's own forecaster (persistence today: label it)
        fc = plan.forecaster if plan else "-"
        bx = [x0 + 44 * sc, y0 + 70 * sc, x0 + 312 * sc, y1 - 46 * sc]
        amb1, amb2 = self.val(s, spec.ambient_hot, "T_amb"), self.val(s, spec.ambient_cold, "T_amb")
        self.chart(d, bx, [([amb1] * H_steps if amb1 is not None else [], col["heat"], ""),
                           ([amb2] * H_steps if amb2 is not None else [], col["cold"], "")], 15, 35, sc,
                   x_label=f"modèle : {fc}" if self.lang == "fr" else f"model: {fc}")
        d.text((x0 + 18 * sc, y1 - 26 * sc), ("persistance : la valeur actuelle tenue sur l'horizon (GRU : à entraîner)"
                                              if self.lang == "fr" else "persistence: current value held (GRU: to train)"),
               font=self.font("400", int(12 * sc)), fill=col.u8(col["ink2"]))
        # Planifier: T_pred from Decision.plan
        px0 = x0 + 330 * sc
        bx = [px0 + 50 * sc, y0 + 70 * sc, px0 + 420 * sc, y1 - 46 * sc]
        if plan and plan.T_pred:
            top, cold = plan.T_pred[0], plan.T_pred[spec.ix_cold]
            series = [(top, col["heat"], "T_top"), (plan.T_drive_pred or [], col["caution"], "T_drive"), (cold, col["cold"], "T_cold")]
        else:
            series = []
        self.chart(d, bx, series, 0, 60, sc,
                   hlines=[(spec.T_max_mpc, col["warning"], f"T_max_mpc {spec.T_max_mpc:.0f} °C (dur)"),
                           (spec.T_drive_min, col["caution"], f"porte Peltier {spec.T_drive_min:.0f}/{spec.T_drive_min + 1:.0f} °C")],
                   x_label="0 › 3 h (pas de 5 min)" if self.lang == "fr" else "0 › 3 h (5 min steps)")
        lx = px0 + 440 * sc
        f13 = self.font("400", int(14 * sc))
        if plan:
            d.text((lx, y0 + 72 * sc), plan.plan_id, font=self.font("600", int(15 * sc)), fill=col.u8(col["ink"]))
            msg = {"fixed": t["fixed"], "operator": t["operator"]}.get(
                plan.policy, f"{t['solved']} {self.num(plan.solve_time_s, 2, 's')}")
            d.text((lx, y0 + 94 * sc), msg, font=f13, fill=col.u8(col["ink2"]))
            yy = y0 + 124 * sc
            for m in (spec.heater, spec.pump_hot, spec.chiller, spec.pump_cold):
                v = plan.duties.get(m, 0.0)
                d.text((lx, yy - 2 * sc), m, font=f13, fill=col.u8(col["ink2"]))
                self.bar(d, [lx + 72 * sc, yy + 2 * sc, lx + 140 * sc, yy + 14 * sc], v, col["ai"])
                yy += 22 * sc
        # Agir: requested (keeper) vs applied (board), TTL before fallback
        ax0 = x0 + 930 * sc
        yy = y0 + 72 * sc
        req = s.keeper.get("requests", {})
        for m in (spec.heater, spec.pump_hot, spec.chiller, spec.pump_cold):
            r = (req.get(m) or {}).get("value")
            a = s.duties.get(m)
            d.text((ax0 + 18 * sc, yy - 2 * sc), m, font=f13, fill=col.u8(col["ink2"]))
            self.bar(d, [ax0 + 96 * sc, yy, ax0 + 196 * sc, yy + 8 * sc], r or 0.0, col["ai"])
            self.bar(d, [ax0 + 96 * sc, yy + 10 * sc, ax0 + 196 * sc, yy + 18 * sc], a or 0.0, col["ok"])
            d.text((ax0 + 204 * sc, yy - 1 * sc), f"{self.num(r, 2)} › {self.num(a, 2)}", font=f13, fill=col.u8(col["ink"]))
            yy += 26 * sc
        yy += 6 * sc
        for site in ("site1", "site2"):
            dev = self.dev[site]
            ttl = s.keeper.get("ttl_left", {}).get(dev)
            mode = s.modes.get(dev)
            if mode == "remote" and ttl is not None:
                d.text((ax0 + 18 * sc, yy), f"{site} · {t['ttl']} {ttl:.0f}{NB}s", font=f13, fill=col.u8(col["ink2"]))
                self.bar(d, [ax0 + 190 * sc, yy + 4 * sc, ax0 + 300 * sc, yy + 14 * sc], ttl / 60.0, col["ok"])
            else:
                self.badge(d, (ax0 + 18 * sc, yy - 2 * sc), f"{site} · {MODE_FR.get(mode, mode)}" if self.lang == "fr" else
                           f"{site} · {mode}", col.mode(mode), sc)
            yy += 26 * sc
        if s.keeper.get("stopped"):
            self.badge(d, (ax0 + 18 * sc, yy), t["keeper_stop"], col["warning"], sc)

    def _twin(self, d, s, sc):
        col, t = self.col, self.t
        x, y, w = 24 * sc, 110 * sc, 380
        rows = sorted(s.cusum.items(), key=lambda kv: -kv[1]["S"] / kv[1]["h"])[:5]
        hgt = 70 + 30 * max(1, len(rows)) + (24 if s.active_alerts else 0)
        self.card(d, [x, y, x + w * sc, y + hgt * sc], f"{t['twin']} · SIMULÉ" if self.lang == "fr" else f"{t['twin']} · SIMULATED",
                  col["sim"], dashed=True, sc=sc)
        d.text((x + 16 * sc, y + 40 * sc), "CUSUM S / h (argogw.twin.cusum_step)", font=self.font("400", int(13 * sc)),
               fill=col.u8(col["ink2"]))
        yy = y + 64 * sc
        f = self.font("500", int(14 * sc))
        for key, c in rows:
            twin, var = key.split("|")
            frac = c["S"] / c["h"] if c["h"] else 0
            d.text((x + 16 * sc, yy - 2 * sc), f"{twin.replace('twin_', '')}.{var}", font=f, fill=col.u8(col["ink2"]))
            self.bar(d, [x + 200 * sc, yy + 2 * sc, x + (w - 70) * sc, yy + 14 * sc], frac,
                     col["warning"] if frac >= 1 else col["sim"])
            d.text((x + (w - 62) * sc, yy - 2 * sc), self.num(c["residual"], 2), font=f, fill=col.u8(col["ink"]))
            yy += 30 * sc
        if s.active_alerts:
            self.badge(d, (x + 16 * sc, yy), ", ".join(a.split(":")[0] for a in s.active_alerts)[:40], col["warning"], sc)

    def _proof(self, d, s, W, sc):
        col, t, pr = self.col, self.t, s.proof
        x, y = W - 430 * sc, 676 * sc
        h = 70
        self.card(d, [x, y, x + 404 * sc, y + h * sc], t["proof"], col["proof"], sc=sc)
        f = self.font("500", int(14 * sc))
        root = (pr.last_root or "")[:12]
        line = f"{pr.packets_ok:,} {t['verified']} · {pr.packets_rejected} {t['rejected']}".replace(",", NB)
        d.text((x + 90 * sc, y + 12 * sc), line, font=f, fill=col.u8(col["warning"] if pr.packets_rejected else col["ink"]))
        d.text((x + 16 * sc, y + 40 * sc), f"Merkle {root}… ({t['local'] if not pr.anchored else 'Hedera'})",
               font=f, fill=col.u8(col["proof"]))
        if pr.tampered:
            self.badge(d, (x + 404 * sc - 14 * sc, y + 38 * sc), f"{t['tampered']} : {(pr.last_reject or {}).get('reason')}",
                       col["warning"], sc, align_right=True)
