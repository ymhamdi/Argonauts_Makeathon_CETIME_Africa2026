import json

import numpy as np
import pytest

from conftest import tou_price
from edge_ai.config import Measurement
from edge_ai.mpc import HeatMPC
from edge_ai.sim import Command, SyntheticRig
from edge_ai.state import ThreeStageState


def test_checkpoint_roundtrip(site):
    rig = SyntheticRig(site, seed=3)
    st = ThreeStageState(site)
    for _ in range(int(2 * 3600 / 5)):
        st.update(rig.step(Command(150.0, 20.0, 0.5), 5.0), rig.t)
    ck = json.loads(json.dumps(st.checkpoint()))
    st2 = ThreeStageState(site)
    st2.restore(ck)
    assert np.allclose(st2.kf.x, st.kf.x) and st2.theta == st.theta
    assert len(st2.history) == len(st.history) > 0
    assert np.allclose(st2.forecast(), st.forecast())


@pytest.mark.slow
def test_closed_loop_mpc_on_synthetic_rig(site):
    rig = SyntheticRig(site, T0=[45.0, 45.0, 45.0, 12.0], seed=5)
    st = ThreeStageState(site)
    mpc = HeatMPC(site)
    cmd, dt, H = Command(), 5.0, 24
    log = []
    for k in range(int(8 * 3600 / dt)):
        tel = rig.step(cmd, dt)
        st.update(tel, rig.t)
        if k % int(mpc.cfg.dt / dt) == 0:
            hours = (rig.t / 3600 + np.arange(H) * 0.25) % 24
            price = np.where((hours >= 10) & (hours < 16), 0.5, 0.1)
            r = mpc.solve(st.mpc_inputs(price=price, prev_P_heater=cmd.P_heater, prev_Q_cold=cmd.Q_cold))
            assert r.ok, r.status
            cmd = Command(r.P_heater[0], r.Q_cold[0], r.flow_1_lpm[0])
            m = st.last_meas
            if r.chiller_on[0]:
                assert m.T_drive >= site.chiller.T_drive_min - 0.5
            if m.cutoff_tripped:
                assert r.P_heater[0] == 0.0
        if rig.t > 3 * 3600:
            log.append(rig.T.copy())
    log = np.array(log)
    assert log[:, :3].max() < 60.0  # hot tank stays below the hardware cutoff
    assert log[:, 3].max() < site.tank_cold.use.hi + 1.5  # cold tank kept usable after spin-up
    snap = st.snapshot()
    assert snap.forecast is not None and np.all(np.isfinite(snap.forecast))
