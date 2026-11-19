"""The 3D twin adds ZERO physics: its in-process source gives the same numbers as edge_ai.harness
(the planner's validation track) at the same commit, seed and settings, and the plant model's
energy balance holds."""

from conftest import T0
from edge_ai.harness import run as harness_run
from edge_ai.rig import CONFIG_DIR
from edge_ai.tariff import Tariff


def test_same_numbers_as_edge_ai_harness(cm, mpc_hour):
    run, states = mpc_hour
    flat = Tariff.load(CONFIG_DIR / "tariff.flat.json")
    ref = harness_run("mpc", 1.0, 7, T0, Tariff.load(), flat, every_csv_s=60)
    spec = cm.spec
    by_t = {s.t: s for s in states}
    assert len(ref["series"]) == 60
    for row in ref["series"]:                          # every 60 s: layers, cold tank, applied duties, powers
        s = by_t[row["t"]]
        top_to_bottom = list(reversed(s.truth["T_layers"]))
        for var, v in zip(spec.hot_layers, top_to_bottom):
            assert row[var] == v, (row["t"], var)       # exact: same code, same order, same floats
        assert row[spec.cold_var] == s.truth["T_cold"]
        for a in spec.actuators:
            assert row[f"duty_{a}"] == s.duties[a], (row["t"], a)
    m = ref["metrics"]
    heater_wh = (states[-1].energy_Wh["P_heater"] * 3600 - run.energy0["P_heater"]) / 3600
    assert abs(heater_wh - m["energy_Wh"][spec.heater]) <= 1e-9 * max(1.0, heater_wh)   # summation order only
    assert m["decisions"] == 12 and m["decision_failures"] == 0


def test_energy_balance_within_0_1_percent(mpc_hour):
    """Heat in = stored + lost + sent over 1 h with plan changes (rig_model's balance, the bar of
    security/tests/test_sim_nodes.py)."""
    run, states = mpc_hour
    e1 = {k: v * 3600 for k, v in states[-1].energy_Wh.items()}
    d = {k: e1[k] - run.energy0.get(k, 0.0) for k in ("P_heater", "tank_stored", "tank_loss", "Q_sent")}
    out = d["tank_stored"] + d["tank_loss"] + d["Q_sent"]
    assert abs(d["P_heater"] - out) / d["P_heater"] <= 1e-3
    plans = {s.plan.plan_id for s in states if s.plan}
    assert len(plans) >= 2                              # the plan changed during the hour
