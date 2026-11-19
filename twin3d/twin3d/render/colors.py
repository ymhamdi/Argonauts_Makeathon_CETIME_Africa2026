"""Colours: the dashboard's palette and its heat / cold colormaps (dashboard/web/store.js heatColor and
coldColor, HSL), with the JS rounding, so tests/test_colors.py can compare with the JS itself."""

from __future__ import annotations

import colorsys
import math
from typing import Any

RGB = tuple[float, float, float]


def js_round(x: float) -> int:
    """Math.round (half up), not Python's banker's rounding."""
    return math.floor(x + 0.5)


def hex_rgb(h: str) -> RGB:
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))  # type: ignore[return-value]


def hsl_params(t: float, cm: dict[str, Any]) -> tuple[int, int, int]:
    x = max(0.0, min(1.0, (t - cm["t_lo"]) / (cm["t_hi"] - cm["t_lo"])))
    return tuple(js_round(a + b * x) for a, b in (cm["h"], cm["s"], cm["l"]))  # type: ignore[return-value]


def hsl_rgb(h: int, s: int, l: int) -> RGB:
    return colorsys.hls_to_rgb(h / 360.0, l / 100.0, s / 100.0)


class Colors:
    def __init__(self, cfg: dict[str, Any]):
        self.cfg = cfg
        self.pal = {k: hex_rgb(v) for k, v in cfg["palette"].items()}

    def __getitem__(self, name: str) -> RGB:
        return self.pal[name]

    def heat(self, t: float | None) -> RGB:
        if t is None or not math.isfinite(t):
            return self.pal["muted"]
        return hsl_rgb(*hsl_params(t, self.cfg["colormaps"]["heat"]))

    def cold(self, t: float | None) -> RGB:
        if t is None or not math.isfinite(t):
            return self.pal["muted"]
        return hsl_rgb(*hsl_params(t, self.cfg["colormaps"]["cold"]))

    def water(self, t: float | None) -> RGB:
        """Water in pipe_12 and the drive exchanger: the heat scale above 30, the cold scale below."""
        if t is None or not math.isfinite(t):
            return self.pal["muted"]
        return self.heat(t) if t >= self.cfg["colormaps"]["heat"]["t_lo"] else self.cold(t)

    def mode(self, mode: str | None) -> RGB:
        return self.pal[self.cfg["mode_colors"].get(mode or "offline", "warning")]

    @staticmethod
    def u8(c: RGB, a: int = 255) -> tuple[int, int, int, int]:
        return (*(round(255 * v) for v in c), a)  # type: ignore[return-value]
