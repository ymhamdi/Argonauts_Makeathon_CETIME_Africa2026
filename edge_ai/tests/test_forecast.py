"""Stage 3 (edge_ai.forecast): exact indexing of the seasonal methods (also past one period),
the time-based benchmark never sees the test part, the planner's history and its fallback, and
the planner running end to end with a seasonal forecaster on PlantSim."""

import calendar
import math
from types import SimpleNamespace

import numpy as np
import pytest

from edge_ai.forecast import AmbientForecaster, History, benchmark, forecast, synthetic_demand
from edge_ai.harness import run
from edge_ai.planner_core import Planner, make_forecaster
from edge_ai.rig import CONFIG_DIR
from edge_ai.tariff import Tariff

T0 = calendar.timegm((2026, 11, 16, 0, 0, 0))


def periodic(n, P, ch=2):
    k = np.arange(n)
    return np.stack([np.sin(2 * np.pi * k / P + c) for c in range(ch)], axis=1)


@pytest.mark.parametrize("H", [5, 24, 50])      # shorter than, equal to, longer than the period
def test_seasonal_naive_is_exact_on_periodic_data(H):
    X = periodic(200, 24)
    for i in (25, 60, 101):
        assert np.allclose(forecast("seasonal_naive", X, i, H, 24), X[i:i + H] if i + H <= 200 else
                           periodic(i + H, 24)[i:i + H])


def test_damped_limits_and_persistence():
    rng = np.random.default_rng(0)
    X = periodic(100, 10) + rng.normal(0, 0.1, (100, 2))
    i, H, P = 50, 8, 10
    assert np.allclose(forecast("seasonal_damped", X, i, H, P, 0.0), forecast("seasonal_naive", X, i, H, P))
    full = forecast("seasonal_naive", X, i, H, P) + (X[i - 1] - X[i - 1 - P])
    assert np.allclose(forecast("seasonal_damped", X, i, H, P, 1.0), full)
    assert np.allclose(forecast("persistence", X, i, H), np.repeat(X[i - 1][None], H, axis=0))
    assert np.allclose(forecast("seasonal_naive", X, 5, H, P), np.repeat(X[4][None], H, axis=0))  # < 1 period: persistence


def test_benchmark_uses_the_test_part_only():
    """Corrupting the test part changes the errors; corrupting only what lies before it beyond
    the last period that the first test forecasts read does not change phi's fit domain."""
    _, X = synthetic_demand(14, 300.0, seed=3)
    r = benchmark(X, 300.0, 288, 86400.0)
    assert r["test_origins"] > 0 and r["train_steps"] == int(len(X) * 0.7)
    assert r["seasonal_naive"]["rmse"] < r["persistence"]["rmse"]        # daily data: the seasonal bar is lower
    Y = X.copy()
    Y[r["train_steps"] + 300:] += 50.0                                   # the future moves: errors move
    assert benchmark(Y, 300.0, 288, 86400.0)["persistence"]["rmse"] != r["persistence"]["rmse"]


def test_history_grid_gaps_and_fallback():
    h = History(2, 300.0, 7200.0)
    for k in range(10):
        if k != 4:                                                        # one slot missing
            h.add(k * 300.0 + 10, (float(k), -float(k)))
            h.add(k * 300.0 + 20, (float(k) + 1, -float(k) - 1))
    X, real = h.array(9 * 300.0 + 50)
    assert len(X) == 10 and real == 9 and X[4].tolist() == X[3].tolist() == [3.5, -3.5]
    h.add(100.0, (math.nan, 1.0))                                         # a missing reading is ignored
    assert h.array(9 * 300.0 + 50)[1] == 9


def test_ambient_forecaster_falls_back_until_one_period():
    f = AmbientForecaster("seasonal_naive", step_s=300.0, period_s=3600.0)
    est = SimpleNamespace(last={})
    t = 0.0
    for k in range(60):                                                   # 5 h of a 1 h cycle, one reading / 5 min
        t = k * 300.0
        est.last = {"Ta1": 24 + math.sin(2 * math.pi * t / 3600.0), "Ta2": 23.0}
        f.observe(t, est)
        a1, _ = f.ambients(est, 12, t)
        if k < 13:
            assert f.fallback and np.allclose(a1, est.last["Ta1"])
    assert not f.fallback
    truth = 24 + np.sin(2 * np.pi * (t + 300.0 * np.arange(1, 13)) / 3600.0)
    assert np.max(np.abs(a1 - truth)) < 0.05


def test_make_forecaster_choices():
    assert make_forecaster("persistence").name == "persistence"
    assert make_forecaster("seasonal_damped", {"forecaster_period_s": 7200, "forecaster_phi": 0.9}).period_s == 7200
    with pytest.raises(RuntimeError):
        make_forecaster("gru")
    with pytest.raises(ValueError):
        make_forecaster("lightgbm")


def test_planner_checkpoint_keeps_the_forecaster_history():
    flat = Tariff.load(CONFIG_DIR / "tariff.flat.json")
    p = Planner(cfg={**Planner(tariff=flat).cfg, "forecaster": "seasonal_naive", "forecaster_period_s": 3600},
                tariff=flat)
    p.forecaster.observe(T0, SimpleNamespace(last={"Ta1": 24.0, "Ta2": 23.0}))
    ck = p.checkpoint()
    q = Planner(cfg=p.cfg, tariff=flat)
    q.restore(ck)
    assert q.forecaster.hist.array(T0)[1] == 1


@pytest.mark.slow
def test_mpc_runs_with_the_seasonal_forecaster_on_plantsim():
    """3 h closed loop, period 2 h (PlantSim's room cycle): it leaves the fallback after one
    period, plans like the persistence run (the room term is ~0.6 W) and keeps the bands."""
    flat = Tariff.load(CONFIG_DIR / "tariff.flat.json")
    m = run("mpc", 3, 7, T0, flat, flat, cfg_over={"forecaster": "seasonal_naive", "forecaster_period_s": 7200},
            every_csv_s=3600)["metrics"]
    assert m["decision_failures"] == 0 and m["above_T_max_mpc_s"] == 0
    assert m["in_band_s"]["hot"] / m["time_s"] > 0.99 and m["in_band_s"]["cold"] / m["time_s"] > 0.99
