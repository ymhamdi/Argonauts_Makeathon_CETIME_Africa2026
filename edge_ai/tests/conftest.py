import numpy as np
import pytest

from edge_ai.config import DEFAULT_SITE, Measurement
from edge_ai.sim import SyntheticRig, ThermostatPolicy, TruthParams


@pytest.fixture
def site():
    return DEFAULT_SITE


def run_open_loop(site, estimator_step, hours, dt=5.0, truth=TruthParams(), seed=1, T0=None):
    """Thermostat-driven rig; calls estimator_step(rig, measurement, dt) after every step."""
    rig = SyntheticRig(site, truth, T0=T0, seed=seed)
    pol = ThermostatPolicy()
    for _ in range(int(hours * 3600 / dt)):
        tel = rig.step(pol(site, rig.T), dt)
        estimator_step(rig, Measurement.from_telemetry(site, tel), dt)
    return rig


def tou_price(H, peak=(8, 16), lo=0.1, hi=0.5):
    k = np.arange(H)
    return np.where((k >= peak[0]) & (k < peak[1]), hi, lo)
