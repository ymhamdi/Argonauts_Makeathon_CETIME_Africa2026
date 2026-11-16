import json

import numpy as np
import pytest

from edge_ai.mpc import HeatMPC
from edge_ai.sim import Duties, Twin, TwinConfig
from edge_ai.state import ThreeStageState


def test_checkpoint_roundtrip(site):
    tw = Twin(site, TwinConfig(seed=3))
    st = ThreeStageState(site)
    for _ in range(int(2 * 3600 / 5)):
        st.update(tw.step(Duties(heater=0.5, pump_1=0.5, chiller=site.chiller.on_duty), 5.0), tw.t)
    ck = json.loads(json.dumps(st.checkpoint()))
    st2 = ThreeStageState(site)
    st2.restore(ck)
    assert np.allclose(st2.kf.x, st.kf.x) and st2.theta == st.theta
    assert len(st2.history) == len(st.history) > 0
    assert np.allclose(st2.forecast(), st.forecast())


def _duties(site, r) -> Duties:
    d = r.duties
    return Duties(heater=d[site.heater.machine_id], pump_1=d[site.pump_1.machine_id],
                  chiller=d[site.chiller.machine_id])


@pytest.mark.slow
def test_closed_loop_mpc_on_twin(site):
    tw = Twin(site, TwinConfig(seed=5), T0=[45.0] * site.n_hot + [12.0])
    st = ThreeStageState(site)
    mpc = HeatMPC(site)
    duties, dt, H = Duties(), 5.0, mpc.cfg.horizon
    prev_P = prev_Q = 0.0
    log = []
    for k in range(int(8 * 3600 / dt)):
        tel = tw.step(duties, dt)
        st.update(tel, tw.t)
        if k % int(mpc.cfg.dt / dt) == 0:
            hours = (tw.t / 3600 + np.arange(H) * mpc.cfg.dt / 3600) % 24
            price = np.where((hours >= 10) & (hours < 16), 0.5, 0.1)
            r = mpc.solve(st.mpc_inputs(price=price, prev_P_heater=prev_P, prev_Q_drive=prev_Q))
            assert r.ok, r.status
            duties, prev_P, prev_Q = _duties(site, r), r.P_heater[0], r.Q_drive[0]
            if r.chiller_on[0]:
                assert st.kf.temps[0] + site.chiller.T_drive_offset >= site.chiller.T_drive_min - 0.5
            if st.last_meas.cutoff_tripped:
                assert r.duties[site.heater.machine_id] == 0.0
        if tw.t > 3 * 3600:
            log.append(tw.T.copy())
    log = np.array(log)
    assert log[:, : site.n_hot].max() < site.hot_plan_max_C + 0.5  # never near the 59/60 degC cutoffs
    assert log[:, -1].max() < site.tank_cold.use.hi + 1.0  # cold tank kept usable after spin-up
    snap = st.snapshot()
    assert snap.forecast is not None and np.all(np.isfinite(snap.forecast))
