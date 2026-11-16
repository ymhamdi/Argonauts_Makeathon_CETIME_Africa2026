from dataclasses import replace

import numpy as np
import pytest

from edge_ai.config import DEFAULT_SITE, Measurement
from edge_ai.sim import TWIN_TRUTH, RuleController, Twin, TwinConfig
from edge_ai.thermal import Theta

TRUE_THETA = Theta(TWIN_TRUTH["UA_hot"], TWIN_TRUTH["UA_cold"], TWIN_TRUTH["COP"])


@pytest.fixture
def site():
    return DEFAULT_SITE


def run_open_loop(site, estimator_step, hours, dt=5.0, cfg=TwinConfig(), seed=1, T0=None):
    """Rule-controlled twin; calls estimator_step(twin, measurement, dt) after every step."""
    tw = Twin(site, replace(cfg, seed=seed), T0=T0)
    ctl = RuleController(seed=seed)
    for _ in range(int(hours * 3600 / dt)):
        tel = tw.step(ctl(site, tw.T, tw.t), dt)
        estimator_step(tw, Measurement.from_telemetry(site, tel), dt)
    return tw


def tou_price(H, peak=(8, 16), lo=0.1, hi=0.5):
    k = np.arange(H)
    return np.where((k >= peak[0]) & (k < peak[1]), hi, lo)
