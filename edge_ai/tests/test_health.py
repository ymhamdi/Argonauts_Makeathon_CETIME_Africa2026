"""Descaling alert (edge_ai.health): the trend interval is calibrated, the monitor raises on a
UA drop and only then, clears after descaling, survives a restart, and works end to end on
Mayssam's PlantSim with an injected fouling of the drive exchanger."""

import calendar
import math
from types import SimpleNamespace

import numpy as np
import pytest

from edge_ai.harness import run
from edge_ai.health import DescalingMonitor, slope_ci95
from edge_ai.planner_core import Planner
from edge_ai.rig import CONFIG_DIR, RigSpec
from edge_ai.tariff import Tariff

T0 = calendar.timegm((2026, 11, 16, 0, 0, 0))


@pytest.fixture(scope="module")
def spec():
    return RigSpec.from_contract()


class FakeEst:
    """What the monitor reads from RigEstimator: n_updates and the last raw (t, phi, y) pair."""

    def __init__(self):
        self.n_updates = {"UA_drive": 0}
        self.last_obs = {}

    def observe(self, t, ua, rng, noise=0.02):
        phi = 20.0 + rng.normal(0, 1.0)
        self.n_updates["UA_drive"] += 1
        self.last_obs["UA_drive"] = (t, phi, ua * phi * (1 + rng.normal(0, noise)))


def drive(mon, ua_of_h, hours, seed=0, every_s=60):
    """Feed one pair per minute (the estimator's 60 s RLS windows); returns [(hour, alert)]."""
    rng, est, out = np.random.default_rng(seed), FakeEst(), []
    for k in range(int(hours * 3600 / every_s)):
        t = T0 + (k + 1) * every_s
        est.observe(t, ua_of_h((t - T0) / 3600), rng)
        out += [((t - T0) / 3600, a) for a in mon.update(t, est)]
    return out


def test_trend_interval_is_calibrated():
    rng = np.random.default_rng(1)
    hits = sum(not (lo <= 0.0 <= hi) for lo, hi in
               (slope_ci95(np.arange(24) * 1800.0, 6.25 + rng.normal(0, 0.05, 24))[1:3] for _ in range(600)))
    assert 0.02 <= hits / 600 <= 0.08  # nominal 5 %


def test_no_alert_without_fouling(spec):
    for seed in range(3):
        assert drive(DescalingMonitor(spec), lambda h: 6.25, 7 * 24, seed) == []


def test_raised_on_a_ramp_then_cleared_after_descaling(spec):
    def ua(h):  # clean 12 h, -30 % over 24 h, descaled at 60 h
        return 6.25 if h < 12 else 6.25 * (1 - 0.3 * min((h - 12) / 24, 1)) if h < 60 else 6.25
    alerts = drive(DescalingMonitor(spec), ua, 72)
    assert [a["state"] for _, a in alerts] == ["raised", "cleared"]
    (h_up, up), (h_down, down) = alerts
    true_drop_at_raise = 0.3 * (h_up - 12) / 24
    assert 0.15 <= true_drop_at_raise <= 0.20, h_up  # 15 % reached at 24 h; median of 6 bins + persistence: ~2.5 h late
    assert up["type"] == "descaling" and up["severity"] == "warning" and up["site"] == spec.site_of[spec.chiller]
    assert up["machine"] == spec.chiller and up["unit"] == "W/K" and up["cleanliness_factor"] <= 0.85
    assert up["trend"] == "decreasing" and up["slope_ci95"][1] < 0
    hours = up["hours_to_drop_pct"]["30"]  # truth: 30 % at h 36
    assert hours is not None and abs(h_up + hours - 36) < 3
    assert 60 <= h_down <= 63 and down["severity"] == "info"  # 4 clean bins of 6 move the median: ~2 h


def test_a_short_dip_does_not_raise(spec):
    """One bad hour (e.g. a valve half closed) is below the persistence: no alert."""
    assert drive(DescalingMonitor(spec), lambda h: 4.5 if 20 <= h < 21 else 6.25, 36) == []


def test_no_data_no_bins_no_alert(spec):
    mon, est = DescalingMonitor(spec), FakeEst()
    for k in range(48 * 60):  # the estimator never updates UA_drive (pump_1 off, no flow)
        assert mon.update(T0 + 60 * (k + 1), est) == []
    assert mon.baseline is None and mon.bins == []


def test_restart_keeps_the_baseline(spec):
    """A restart in the middle of the ramp: the restored monitor raises like the uninterrupted one."""
    ua = lambda h: 6.25 if h < 12 else 6.25 * (1 - 0.3 * min((h - 12) / 24, 1))  # noqa: E731
    ref = drive(DescalingMonitor(spec), ua, 40)
    a = DescalingMonitor(spec)
    rng, est = np.random.default_rng(0), FakeEst()
    out = []
    for k in range(40 * 60):
        t = T0 + (k + 1) * 60
        if k == 20 * 60:  # checkpoint, as planner_core.Planner does, and restore into a new monitor
            ck = a.checkpoint()
            a = DescalingMonitor(spec)
            a.restore(ck)
        est.observe(t, ua((t - T0) / 3600), rng)
        out += [((t - T0) / 3600, x["state"]) for x in a.update(t, est)]
    assert out == [(h, x["state"]) for h, x in ref]


def test_planner_checkpoint_carries_the_monitor(spec):
    p = Planner(spec, tariff=Tariff.load(CONFIG_DIR / "tariff.flat.json"))
    p.health.baseline = 6.0
    ck = p.checkpoint()
    q = Planner(spec, tariff=Tariff.load(CONFIG_DIR / "tariff.flat.json"))
    q.restore(ck)
    assert q.health.baseline == 6.0
    del ck["health"]  # a checkpoint written before the monitor existed still loads
    Planner(spec, tariff=Tariff.load(CONFIG_DIR / "tariff.flat.json")).restore(ck)


@pytest.mark.slow
def test_plantsim_fouling_raises_and_clean_rig_does_not():
    """End to end on PlantSim (fixed plan, Stage 2 on the verified windows): the plant's true
    UA_drive falls 30 % from h 8 over 24 h. Raised at a true drop of 15-20 %; none without fault."""
    flat = Tariff.load(CONFIG_DIR / "tariff.flat.json")
    fouled = run("fixed", 30, 7, T0, flat, flat, fouling={"pct": 30.0, "start_h": 8.0, "ramp_h": 24.0},
                 every_csv_s=3600)["metrics"]["alerts"]
    assert [a["state"] for a in fouled] == ["raised"]
    assert 15.0 <= fouled[0]["true_drop_pct"] <= 20.0 and abs(fouled[0]["drop_pct"] - fouled[0]["true_drop_pct"]) < 3
    clean = run("fixed", 30, 7, T0, flat, flat, every_csv_s=3600)["metrics"]["alerts"]
    assert clean == []
    assert math.isfinite(fouled[0]["slope_ci95"][1]) and fouled[0]["slope_ci95"][1] < 0
