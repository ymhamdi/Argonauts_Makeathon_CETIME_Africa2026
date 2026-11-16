"""Electricity price schedules from edge_ai/settings/tariff.*.json (labelled; see the files)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

import numpy as np

from .rig import CONFIG_DIR, load_json


@dataclass(frozen=True)
class Tariff:
    label: str
    periods: tuple[tuple[float, float, float], ...]  # (from_h, to_h, price), simulation clock (UTC)
    default_price: float

    @classmethod
    def load(cls, path: Path | str | None = None) -> "Tariff":
        d = load_json(path or CONFIG_DIR / "tariff.placeholder.json")
        return cls(d["label"], tuple((float(p["from_h"]), float(p["to_h"]), float(p["price"])) for p in d["periods"]),
                   float(d["default_price"]))

    def price(self, t: float | Sequence[float]) -> np.ndarray:
        """Price per kWh at unix time(s) t (seconds)."""
        h = (np.asarray(t, float) % 86400.0) / 3600.0
        out = np.full(h.shape, self.default_price)
        for a, b, p in self.periods:
            out = np.where((h >= a) & (h < b), p, out)
        return out
