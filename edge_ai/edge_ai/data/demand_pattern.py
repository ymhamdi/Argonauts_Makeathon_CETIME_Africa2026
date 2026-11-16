"""Scripted heat + cold demand: daily cycle x slow sine + Gaussian noise, with per-day jitter.

The SAME formula drives pump_2 on the rig (its fallback schedule), the twin here, and
Ons's simulator. docs/demand_pattern.md states it without code; keep the two in sync.

For time ``t`` (s, t >= 0, t = 0 is midnight of day 0), per channel (heat, cold):

    day   = floor(t / 86400),  h = (t mod 86400) / 3600                  [hours]
    u0,u1,u2 = U(seed, ch, day, 0..2)                                    [uniform 0..1]
    start = start_h    + jitter_start_h  * (2 u0 - 1)                    (if jitter)
    amp   = amplitude_w * (1 + jitter_amp_frac * (2 u1 - 1))
    dur   = duration_h + jitter_dur_h    * (2 u2 - 1)
    x     = clip(min(h - start, start + dur - h) / ramp_h, 0, 1)
    w     = x^2 (3 - 2 x)                                                (smoothstep window)
    slow  = 1 + slow_amp * sin(2 pi t / (slow_period_d * 86400) + slow_phase)
    k     = floor(t / noise_step_s)
    z     = sqrt(-2 ln(1 - U(seed, ch, k, 3))) * cos(2 pi U(seed, ch, k, 4))  [N(0,1)]
    P     = max(0, w * (amp * slow + noise_sd_w * z))                    [W]

U(a, b, c, d) is a splitmix64 hash (``_uniform``), so any language reproduces the exact
numbers. Channel ids: heat = 1, cold = 2.

pump_2 emulates the cold load: duty = clip(P_cold / cold_w_at_full_duty, 0, 1).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

M64 = (1 << 64) - 1
CH_HEAT, CH_COLD = 1, 2


def splitmix64(z: int) -> int:
    z = (z + 0x9E3779B97F4A7C15) & M64
    z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & M64
    z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & M64
    return z ^ (z >> 31)


def _uniform(seed: int, ch: int, idx: int, k: int) -> float:
    """Uniform [0, 1) from a fold of splitmix64 over (seed, ch, idx, k)."""
    x = 0
    for v in (seed, ch, idx, k):
        x = splitmix64((x + v) & M64)
    return (x >> 11) / float(1 << 53)


@dataclass(frozen=True)
class DemandChannel:
    amplitude_w: float
    start_h: float  # hour the load starts ramping up
    duration_h: float  # from start of ramp-up to end of ramp-down
    ramp_h: float = 0.5
    slow_amp: float = 0.15  # relative amplitude of the slow (multi-day) sine
    slow_period_d: float = 7.0
    slow_phase: float = 0.0  # rad
    noise_sd_w: float = 2.0
    jitter_start_h: float = 0.75  # +-45 min
    jitter_amp_frac: float = 0.20  # +-20 %
    jitter_dur_h: float = 1.0  # +-1 h

    def __post_init__(self) -> None:
        if self.start_h - self.jitter_start_h < 0 or self.start_h + self.jitter_start_h + self.duration_h + self.jitter_dur_h > 24:
            raise ValueError("a demand window must stay inside one day")


@dataclass(frozen=True)
class DemandConfig:
    heat: DemandChannel = field(default_factory=lambda: DemandChannel(
        amplitude_w=30.0, start_h=6.0, duration_h=3.0, slow_phase=0.0))  # morning peak ~07:30
    cold: DemandChannel = field(default_factory=lambda: DemandChannel(
        amplitude_w=40.0, start_h=12.5, duration_h=5.0, slow_phase=1.0))  # afternoon peak ~15:00
    jitter: bool = True
    noise_step_s: float = 60.0  # noise is held constant over each step
    cold_w_at_full_duty: float = 60.0  # pump_2 duty 1.0 draws this cold load (W)
    seed: int = 0


class DemandPattern:
    def __init__(self, cfg: DemandConfig = DemandConfig()):
        self.cfg = cfg
        self._day_cache: dict[tuple[int, int], tuple[float, float, float]] = {}

    def _day(self, ch: int, c: DemandChannel, day: int) -> tuple[float, float, float]:
        key = (ch, day)
        p = self._day_cache.get(key)
        if p is None:
            seed = self.cfg.seed
            if self.cfg.jitter:
                u = [_uniform(seed, ch, day, k) for k in range(3)]
                p = (c.start_h + c.jitter_start_h * (2 * u[0] - 1),
                     c.amplitude_w * (1 + c.jitter_amp_frac * (2 * u[1] - 1)),
                     c.duration_h + c.jitter_dur_h * (2 * u[2] - 1))
            else:
                p = (c.start_h, c.amplitude_w, c.duration_h)
            if len(self._day_cache) > 10000:
                self._day_cache.clear()
            self._day_cache[key] = p
        return p

    def _one(self, ch: int, c: DemandChannel, t: float) -> float:
        day = math.floor(t / 86400.0)
        h = (t - 86400.0 * day) / 3600.0
        start, amp, dur = self._day(ch, c, day)
        x = min(max(min(h - start, start + dur - h) / c.ramp_h, 0.0), 1.0)
        if x == 0.0:
            return 0.0
        w = x * x * (3.0 - 2.0 * x)
        slow = 1.0 + c.slow_amp * math.sin(2 * math.pi * t / (c.slow_period_d * 86400.0) + c.slow_phase)
        k = math.floor(t / self.cfg.noise_step_s)
        u1, u2 = _uniform(self.cfg.seed, ch, k, 3), _uniform(self.cfg.seed, ch, k, 4)
        z = math.sqrt(-2.0 * math.log(1.0 - u1)) * math.cos(2 * math.pi * u2)
        return max(0.0, w * (amp * slow + c.noise_sd_w * z))

    def _vec(self, ch: int, c: DemandChannel, t):
        if np.ndim(t) == 0:
            return self._one(ch, c, float(t))
        return np.array([self._one(ch, c, float(x)) for x in np.ravel(t)]).reshape(np.shape(t))

    def heat_w(self, t):
        """Heat demand (W) drawn from the hot tank."""
        return self._vec(CH_HEAT, self.cfg.heat, t)

    def cold_w(self, t):
        """Cold demand (W): the load pump_2 draws from the cold tank."""
        return self._vec(CH_COLD, self.cfg.cold, t)

    def pump2_duty(self, t):
        return np.clip(np.asarray(self.cold_w(t)) / self.cfg.cold_w_at_full_duty, 0.0, 1.0)

    def day_params(self, day: int) -> dict:
        """Jittered (start_h, amplitude_w, duration_h) of one day, per channel (for docs/tests)."""
        return {"heat": self._day(CH_HEAT, self.cfg.heat, day), "cold": self._day(CH_COLD, self.cfg.cold, day)}
