import calendar

import pytest

from twin3d import contract_map
from twin3d.scenarios import Scenario
from twin3d.sources.inprocess import InProcessRun

T0 = calendar.timegm((2026, 11, 16, 0, 0, 0))


@pytest.fixture(scope="session")
def cm():
    return contract_map.load()


@pytest.fixture(scope="session")
def mpc_hour(cm):
    """1 h of the in-process source, MPC policy, harness settings (seed 7, t0 16 Nov 00:00 UTC)."""
    run = InProcessRun(cm, Scenario(id="zero_physics", hours=1.0, seed=7, t0=T0, policy="mpc"))
    states = list(run.run())
    return run, states
