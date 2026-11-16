import math

import numpy as np
import pytest

from edge_ai.config import Bounds, Measurement, SiteConfig, make_site
from edge_ai.data.demand_pattern import DemandConfig, DemandPattern, _uniform

# Reference values, also quoted in docs/demand_pattern.md
REF_U = 0.46591184786074635  # U(seed=0, ch=2, idx=0, k=0)
REF_COLD_15H = 40.09067781765967  # cold_w(t=15 h), seed 0
REF_HEAT_0730 = 40.22740336231843  # heat_w(t=7.5 h), seed 0


def test_hot_layers_configurable():
    assert make_site(3).n_hot == 3 and make_site(4).n_hot == 4
    assert SiteConfig().n_hot == 3  # contract v3 default (team decision)
    with pytest.raises(ValueError):
        make_site(5)


def test_hot_bound_above_55_rejected():
    s = SiteConfig()
    from dataclasses import replace
    with pytest.raises(ValueError):
        replace(s, tank_hot=replace(s.tank_hot, safety=Bounds(5.0, 58.0)))


def test_flow_below_yf_s201_range_uses_duty_estimate(site):
    m = Measurement(T_hot=[50.0] * site.n_hot, T_cold=[10.0], flow_1=0.4, pump_1_duty=0.1, site=site)
    assert m.flow_1_source == "duty_estimate"
    assert m.flow_1_eff == pytest.approx(site.pump_1.flow_from_duty(0.1))
    m2 = Measurement(T_hot=[50.0] * site.n_hot, T_cold=[10.0], flow_1=1.3, pump_1_duty=0.1, site=site)
    assert m2.flow_1_source == "measured" and m2.flow_1_eff == 1.3
    m3 = Measurement(T_hot=[50.0] * site.n_hot, T_cold=[10.0], site=site)
    assert m3.flow_1_source == "missing" and math.isnan(m3.flow_1_eff)


def test_q_drive_recomputed_below_range(site):
    kw = dict(T_hot=[50.0] * site.n_hot, T_cold=[10.0], pump_1_duty=0.1, T_supply_2=46.0, T_return_2=44.0, site=site)
    low = Measurement(**kw, flow_2=0.3, Q_drive_signed=999.0)  # ESP32 multiplied a garbage flow
    assert low.Q_drive_source == "duty_estimate"
    assert low.Q_drive == pytest.approx(0.2 / 60 * 4186 * 2.0)
    ok = Measurement(**kw, flow_2=1.5, Q_drive_signed=200.0)
    assert ok.Q_drive_source == "esp32" and ok.Q_drive == 200.0


def test_probe_offsets_are_subtracted():
    s = SiteConfig(probe_offsets={"tank_hot_1.T_top": 0.3})
    tel = {"tank_hot_1": {v: 50.0 for v in s.tank_hot.node_vars}, "tank_cold_1": {"T_cold": 10.0}}
    m = Measurement.from_telemetry(s, tel)
    assert m.T_hot[0] == pytest.approx(49.7) and m.T_hot[1] == 50.0


def test_demand_pattern_reference_values():
    """Pinned numbers so docs/demand_pattern.md and Ons's simulator can be checked against them."""
    assert _uniform(0, 2, 0, 0) == pytest.approx(REF_U, abs=1e-15)
    p = DemandPattern(DemandConfig(seed=0))
    assert p.cold_w(15 * 3600.0) == pytest.approx(REF_COLD_15H, abs=1e-9)
    assert p.heat_w(7.5 * 3600.0) == pytest.approx(REF_HEAT_0730, abs=1e-9)


def test_demand_pattern_shape_and_jitter():
    cfg = DemandConfig(seed=3)
    p = DemandPattern(cfg)
    t = np.arange(0, 10 * 86400, 300.0)
    c, h = p.cold_w(t), p.heat_w(t)
    hours = (t % 86400) / 3600
    assert np.all(c[(hours < 10) | (hours > 20)] == 0)  # cold only in the afternoon
    assert np.all(h[(hours < 4.5) | (hours > 11)] == 0)  # heat only in the morning
    starts = [p.day_params(d)["cold"][0] for d in range(30)]
    assert max(abs(np.array(starts) - cfg.cold.start_h)) <= cfg.cold.jitter_start_h
    assert np.std(starts) > 0.2  # jitter is on
    assert np.array_equal(DemandPattern(cfg).cold_w(t), c)  # deterministic
    assert not np.array_equal(DemandPattern(DemandConfig(seed=4)).cold_w(t), c)
    assert np.all(p.pump2_duty(t) <= 1.0)
