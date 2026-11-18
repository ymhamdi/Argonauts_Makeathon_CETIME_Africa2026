"""The dev-mode simulator: physics consistent with site.json, energy balance, STM32
modes, settlement and twin."""
import json
import random
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import sim_nodes  # noqa: E402
from argosec.envelope import make_body  # noqa: E402
from argosec.settlement import build_settlement  # noqa: E402
from argosec.siteconfig import CONTRACT_DIR, check_values, iter_machines, load_site, machine_index, pipes  # noqa: E402
from rig_model import DEMO_PLAN, FALLBACK, FALLBACK_BANDS  # noqa: E402

DEP = load_site(CONTRACT_DIR / "site.example.json")
IDX = machine_index(DEP)
START = 1763028000


def sim(plan=DEMO_PLAN, seed=0, t0=START - 5, **kw):
    return sim_nodes.PlantSim(rng=random.Random(seed), t0=t0, plan=plan, **kw)


def windows(s, n, t0=START, step=5):
    return [s.window(t0 + step * i) for i in range(n)]


def test_every_declared_variable_is_simulated_with_its_unit():
    """All variables of every machine's type, in the type's order, and the gateway's
    contract check (names, bool vs number, duty in [0, 1]) accepts them."""
    for vals in windows(sim(), 120):
        assert set(vals) == set(IDX)
        for mid, info in IDX.items():
            sent = [n for n, s in info["var_specs"].items()           # pump_2: no flowmeter, no ADXL345
                    if not s.get("shared") and (mid, n) not in {("pump_2", "flow_rate"), ("pump_2", "vib_rms")}]
            # ESP32-computed values are in every window (chiller Q_drive, COP_used, Q_cold)
            assert all(vals[mid][n] is not None for n, s in info["var_specs"].items() if s["agg"] == "formula")
            assert list(vals[mid]) == sent, mid
            assert check_values(info["var_specs"], vals[mid]) is None, mid
            for name, v in vals[mid].items():
                assert isinstance(v, bool) == (info["variables"][name] == "bool"), (mid, name)


def test_q_cold_is_computed_from_the_signed_meter_in_2_window():
    """Node 2's ESP32: Q_drive = m_dot * c_p * dT from the values meter_in_2 signs in the
    same window, Q_cold = COP_used * Q_drive, COP_used = COP_nominal: recomputable."""
    vals = sim(seed=3).window(START)
    for name, meter in (("chiller_1", "meter_in_2"), ("twin_chiller_1", "meter_in_3")):
        v, mv = vals[name], vals[meter]
        q_drive = mv["flow"] / 60 * 1.0 * 4186 * (mv["T_supply"] - mv["T_return"])
        assert v["Q_drive"] == pytest.approx(q_drive, abs=1e-3)
        assert v["COP_used"] == IDX["chiller_1"]["params"]["COP_nominal"]
        assert v["Q_cold"] == pytest.approx(v["COP_used"] * v["Q_drive"], abs=1e-3)


def test_packets_are_5_s_windows_of_1_hz_samples():
    """mean for temperatures/powers/flows, last for duty, any for cutoff_tripped."""
    s = sim()
    real, times = s._frame, []

    def frame(t, *a):
        times.append(t)
        f = real(t, *a)
        f["heater_1"]["cutoff_tripped"] = t == START - 2           # tripped at one sample only
        f["heater_1"]["duty"] = round(0.1 * (t - START + 5), 1)
        f["tank_hot_1"]["T_top"] = float(t - START)                # -4 .. 0
        return f
    s._frame = frame
    v = s.window(START)
    assert times == [START - 4, START - 3, START - 2, START - 1, START]
    assert v["heater_1"]["cutoff_tripped"] is True and v["heater_1"]["duty"] == 0.5
    assert v["tank_hot_1"]["T_top"] == -2.0


# ----------------------------------------------------------------------------- physics
def _published_balance(ws, step=5):
    """Site 1 energy balance from what the boards SIGN (window values), in J:
    heat in (heater) vs stored in the hot tank + lost through UA_loss + sent (meter_out_1)."""
    tank, meter = IDX["tank_hot_1"]["params"], IDX["meter_out_1"]["params"]
    C = tank["volume_m3"] * 1000 * meter["rho"] * meter["c_p"]
    names = list(IDX["tank_hot_1"]["variables"])                      # 4 layers (site.json v4)
    n = len(names)
    layers = lambda w: sum(w["tank_hot_1"][x] for x in names)  # noqa: E731
    heat_in = sum(w["heater_1"]["P_heater"] for w in ws) * step
    lost = sum(tank["UA_loss"] / n * (layers(w) - n * w["ambient_1"]["T_amb"]) for w in ws) * step
    q = lambda m: [w[m]["flow"] / 60 * meter["rho"] * meter["c_p"] * (w[m]["T_supply"] - w[m]["T_return"])  # noqa: E731
                   for w in ws]
    stored = C / n * (layers(ws[-1]) - layers(ws[0]))
    return heat_in, stored, lost, sum(q("meter_out_1")) * step, sum(q("meter_in_2")) * step


def test_energy_balance_over_a_simulated_hour():
    """Heat in = heat stored + heat lost + heat sent, from the signed values, within 5 %,
    through plan changes (heater 0.72 -> 0.95 -> 0.45 -> 0.72): the tank charges and
    discharges. Fails if the balance drifts by more than 5 %."""
    s = sim(seed=11)
    ws = []
    for i, heater in enumerate((0.72, 0.95, 0.45, 0.72)):
        s.plan = {**DEMO_PLAN, "heater_1": heater}
        ws += windows(s, 180, START + 900 * i)                        # 4 x 15 min
    heat_in, stored, lost, sent, received = _published_balance(ws)
    assert heat_in > 0.15 * 3.6e6                                     # ~0.2 kWh in the hour
    drift = abs(heat_in - (stored + lost + sent)) / heat_in
    assert drift < 0.05, f"energy balance drifts {drift:.1%}"
    assert 0.03 < (sent - received) / sent < 0.08                     # pipe_12 loses ~5 % (expected_loss_pct)
    e = s.energy                                                      # the model itself: exact
    assert e["P_heater"] == pytest.approx(e["tank_stored"] + e["tank_loss"] + e["Q_sent"], rel=1e-9)
    assert e["Q_sent"] > e["Q_recv"] == pytest.approx(e["Q_drive"])
    # Q_drive through pipe_12 stays below what the heater puts in minus the tank losses
    assert e["Q_drive"] < e["P_heater"] - e["tank_loss"]
    assert s.max_T_hot < 60.0


def test_steady_state_numbers_are_those_of_the_rig():
    """~2-3 K across pipe_12 at 1.2 L/min = 170-250 W with the 300 W heater, cold tank
    near T_cold_nominal, Q_cold the emulation law, the Peltier's own power next to it."""
    for w in windows(sim(seed=2), 60):
        m, ch = w["meter_out_1"], w["chiller_1"]
        assert 1.1 < m["flow"] < 1.3 and 2.0 < m["T_supply"] - m["T_return"] < 3.0
        assert 170 < ch["Q_drive"] < 250 < w["heater_1"]["P_heater"] + 40
        assert ch["Q_drive"] < w["heater_1"]["P_heater"] - 10            # minus tank + pipe losses
        assert ch["Q_cold"] == pytest.approx(0.7 * ch["Q_drive"], abs=1e-3)
        assert ch["P_peltier"] == pytest.approx(60 * ch["duty"], abs=1e-3)     # estimated: P_nominal * duty
        h = w["tank_hot_1"]
        # stratified: heat enters at the top; the return water (~51.5) enters at the bottom, so
        # the two lower layers sit within a few tenths of each other
        assert 50 < h["T_top"] < 55 and h["T_top"] > h["T_upper"] > max(h["T_lower"], h["T_bot"])
        assert abs(h["T_lower"] - h["T_bot"]) < 0.3
        # T_drive is the pipe inlet probe (shared_sensor): signed once, as meter_in_2.T_supply
        assert "T_drive" not in ch and 45 < w["meter_in_2"]["T_supply"] < 60
        assert 9 < w["tank_cold_1"]["T_cold"] < 14
        assert 1 < w["pump_1"]["vib_rms"] < 2 and 0 < w["teg_1"]["V_teg"] < 1.5   # optional, logged only


def test_heater_full_on_never_reaches_the_cutoff():
    """Plan asks for 100 % heater for 2 h: the STM32 clamps it at T_clamp (59 degC), the
    KSD301 (T_max 60 degC) never opens, the tank heats at a rate its 2 L allow (< P / C)."""
    s = sim(plan={**DEMO_PLAN, "heater_1": 1.0}, seed=4)
    ws = windows(s, 1440)
    tops = [w["tank_hot_1"]["T_top"] for w in ws]
    assert max(tops) < 60.0 and s.max_T_hot < 60.0
    assert not any(w["heater_1"]["cutoff_tripped"] for w in ws)
    assert any(w["heater_1"]["duty"] == 0.0 for w in ws)              # interlock used
    C = 2 * 4186
    assert max(b - a for a, b in zip(tops, tops[1:])) < 300 / C * 5 + 0.2


def test_tanks_and_ambient_change_at_realistic_rates():
    s = sim(seed=5)                                                     # warm, then heater off
    s.plan = {**DEMO_PLAN, "heater_1": 0.0}
    ws = windows(s, 720)
    hot = [w["tank_hot_1"]["T_top"] for w in ws]
    amb = [w["ambient_1"]["T_amb"] for w in ws]
    assert hot[0] - hot[-1] > 10 and max(a - b for a, b in zip(hot, hot[1:])) < 0.5     # cools, no jumps
    assert max(amb) - min(amb) < 1.5                                                      # T_amb drifts slowly
    # Peltier stops below T_drive_min (the emulated chiller cannot run without drive heat)
    assert ws[-1]["meter_in_2"]["T_supply"] < 45 and ws[-1]["chiller_1"]["duty"] == 0.0
    s = sim(seed=6)                                                     # Peltier at full power for 1 h
    s.plan = {**DEMO_PLAN, "chiller_1": 1.0}
    cold = [w["tank_cold_1"]["T_cold"] for w in windows(s, 720)]
    assert 1 < cold[0] - cold[-1] < 20 and min(cold) >= 4.5                              # 1 L: slow, no freezing
    assert max(a - b for a, b in zip(cold, cold[1:])) < 0.2


# ----------------------------------------------------------------------------- STM32 modes
def test_stm32_setpoint_ttl_can_shorten_never_lengthen_the_timeout():
    """As the firmware (firmware/stm32/node/app/control.c): a frame's ttl_s above
    control.setpoint_timeout_s (60 s) is capped, so no frame keeps a board in remote longer."""
    from rig_model import Stm32
    stm = Stm32({"heater_1": {"type": "heater", "boot": 0.0}}, timeout_s=60.0)
    stm.setpoint("heater_1", 0.5, 0.0, ttl_s=3600)
    assert stm.update(59.9) == "remote" and stm.update(60.0) == "local_fallback"
    stm.setpoint("heater_1", 0.5, 100.0, ttl_s=30)                  # shorter: allowed
    assert stm.update(129.9) == "remote" and stm.update(130.0) == "local_fallback"


def test_stm32_local_fallback_thermostat_bands():
    """docs/uart.md 5.2, as the firmware (firmware/tests/host/test_control.c): heater 1.0 at
    T_top <= 50, 0 from 53; Peltier 0.5 from T_cold >= 12, 0 at 10; hysteresis between; only
    in local_fallback; a missing reading leaves the actuator to its interlock."""
    from rig_model import Stm32
    stm = Stm32({"heater_1": {"type": "heater", "boot": 0.0}, "chiller_1": {"type": "chiller", "boot": 0.0}})
    stm.setpoint("heater_1", 0.4, 0.0)
    stm.update(1.0)
    assert stm.applied("heater_1", T_top=54.0) == 0.4                    # remote: the setpoint
    stm.update(61.0)
    assert stm.mode == "local_fallback"
    heater = [stm.applied("heater_1", T_top=t) for t in (54.0, 52.0, 50.0, 52.9, 53.0, 49.0)]
    assert heater == [0.0, 0.0, 1.0, 1.0, 0.0, 1.0]
    peltier = [stm.applied("chiller_1", T_drive=47.0, T_cold=t) for t in (12.0, 10.5, 10.0, 11.9, 12.0)]
    assert peltier == [0.5, 0.5, 0.0, 0.0, 0.5]
    assert stm.applied("chiller_1", T_drive=44.0, T_cold=12.5) == 0.0     # the gate still wins

def test_stm32_interlocks_engaged_at_power_on_until_a_valid_reading_releases_them():
    """As the firmware (control.c ctl_init / update_interlock, docs/uart.md section 5): after a
    reset the heater waits for T_top <= 57 degC and the Peltier for T_drive >= 46 and T_cold >= 6.
    Booting inside a hysteresis band keeps the actuator off."""
    from rig_model import Stm32
    acts = {"heater_1": {"type": "heater", "boot": 0.0}, "chiller_1": {"type": "chiller", "boot": 0.0}}
    stm = Stm32(acts)
    stm.setpoint("heater_1", 0.8, 0.0)
    stm.setpoint("chiller_1", 0.5, 0.0)
    assert stm.applied("heater_1", T_top=58.0) == 0.0                  # boots at 58: inside 57-59, held off
    assert stm.applied("heater_1", T_top=57.0) == 0.8                  # released at 57
    assert stm.applied("chiller_1", T_drive=45.5, T_cold=10.0) == 0.0  # boots at 45.5: inside 45-46, held off
    assert stm.applied("chiller_1", T_drive=46.0, T_cold=10.0) == 0.5  # released at 46
    assert stm.applied("chiller_1", T_drive=45.5, T_cold=10.0) == 0.5  # hysteresis: runs down to 45


@pytest.mark.parametrize("missing", [None, float("nan")])
def test_stm32_missing_interlock_sensor_holds_the_actuator_at_0(missing):
    """As the firmware: a sensor an interlock needs that reads missing engages it (heater without
    T_top; Peltier without T_drive or T_cold) until a valid reading releases it."""
    from rig_model import Stm32
    acts = {"heater_1": {"type": "heater", "boot": 0.0}, "chiller_1": {"type": "chiller", "boot": 0.0}}
    stm = Stm32(acts)
    stm.setpoint("heater_1", 0.8, 0.0)
    stm.setpoint("chiller_1", 0.5, 0.0)
    assert stm.applied("heater_1", T_top=50.0) == 0.8 and stm.applied("chiller_1", T_drive=50.0, T_cold=10.0) == 0.5
    assert stm.applied("heater_1", T_top=missing) == 0.0
    assert stm.applied("heater_1", T_top=58.0) == 0.0                  # latched: 58 does not release (<= 57 does)
    assert stm.applied("heater_1", T_top=56.0) == 0.8
    assert stm.applied("chiller_1", T_drive=missing, T_cold=10.0) == 0.0
    assert stm.applied("chiller_1", T_drive=50.0, T_cold=missing) == 0.0
    assert stm.applied("chiller_1", T_drive=50.0, T_cold=10.0) == 0.5


def test_stm32_modes_boot_safe_remote_local_fallback():
    s = sim(plan=None)
    w = s.window(START)
    assert s.modes() == {"esp32-01": "boot_safe", "esp32-02": "boot_safe", "esp32-03": "boot_safe"}
    assert (w["heater_1"]["duty"], w["pump_1"]["duty"], w["chiller_1"]["duty"], w["pump_2"]["duty"]) == (0, 0.3, 0, 0.3)
    assert s.setpoint("heater_1", 0.8, START) == (0, 0.8)
    assert s.setpoint("pump_1", 1.7, START) == (1, 1.0)                # clipped
    assert s.setpoint("tank_hot_1", 0.5, START) == (3, None)           # not an actuator
    w = s.window(START + 5)
    assert s.modes()["esp32-01"] == "remote" and s.modes()["esp32-02"] == "boot_safe"
    assert (w["heater_1"]["duty"], w["pump_1"]["duty"]) == (0.8, 1.0)
    s.window(START + 59)
    assert s.modes()["esp32-01"] == "remote"
    w = s.window(START + 65)                                           # 60 s without a setpoint
    assert s.modes()["esp32-01"] == "local_fallback"
    assert w["pump_1"]["duty"] == FALLBACK["pump"]
    t_top, (lo, hi) = s.rig.T[-1], FALLBACK_BANDS["heater"]               # the heater on its thermostat band
    assert w["heater_1"]["duty"] in (0.0, FALLBACK["heater"])
    assert w["heater_1"]["duty"] == (0.0 if t_top >= hi else FALLBACK["heater"] if t_top <= lo else w["heater_1"]["duty"])
    s.setpoint("heater_1", 0.7, START + 66)
    w = s.window(START + 70)
    assert s.modes()["esp32-01"] == "remote" and w["heater_1"]["duty"] == 0.7
    assert w["pump_1"]["duty"] == 1.0                                  # last setpoint of each actuator


def test_cutoff_forces_heater_duty_0_in_every_mode():
    s = sim()
    s.window(START)
    s.rig.ksd301_open = True
    s.rig.T[-1] = 59.95                                                # thermostat just opened
    w = s.window(START + 5)
    assert w["heater_1"]["cutoff_tripped"] is True and w["heater_1"]["duty"] == 0.0
    assert w["heater_1"]["P_heater"] < 5


def test_builtin_plan_is_mirrored_to_the_twin_and_twin_follows():
    s = sim(seed=8)
    for w in windows(s, 120):
        assert w["twin_heater_1"]["duty"] == w["heater_1"]["duty"] == DEMO_PLAN["heater_1"]
        assert abs(w["twin_tank_hot_1"]["T_top"] - w["tank_hot_1"]["T_top"]) < 1.0
        assert abs(w["twin_chiller_1"]["Q_drive"] - w["chiller_1"]["Q_drive"]) < 20
        assert abs(w["meter_in_3"]["flow"] - w["meter_in_2"]["flow"]) < 0.1


# ----------------------------------------------------------------------------- settlement
def _settle(pipe_idx, overclaim=0.0, seed=2):
    s = sim(seed=seed, overclaim_pct=overclaim)
    p = pipes(DEP)[pipe_idx]
    kid_of = {m["id"]: m["device"] for _, m in iter_machines(DEP)}
    src_of = {m["id"]: s_["source"] for s_, m in iter_machines(DEP)}
    sent, recv = [], []
    for i in range(12):
        t = START + 5 * i
        v = s.window(t)
        for meter, rows in ((p.from_meter, sent), (p.to_meter, recv)):
            body = make_body(kid_of[meter], meter, i + 1, t * 1000, v[meter], src_of[meter])
            rows.append({"seq": i + 1, "ts": t * 1000, "body": body})
    return build_settlement(p, DEP, START, 60, sent, recv)


def test_honest_simulation_settles_ok_with_about_5_percent_loss():
    s = _settle(0)
    assert s["status"] == "ok" and s["loss_pct"] == pytest.approx(5.0, abs=1.5)
    assert _settle(1)["type"] == "settlement_sim" and _settle(1)["status"] == "ok"


def test_overclaim_breaks_the_settlement():
    s = _settle(0, overclaim=30)
    assert s["status"] == "mismatch" and s["loss_pct"] > 20


# ----------------------------------------------------------------------------- runner
def test_setpoint_options():
    assert sim_nodes.parser({}).parse_args([]).setpoints == "builtin"
    assert sim_nodes.parser({}).parse_args(["--setpoints", "nats"]).setpoints == "nats"


def test_refuses_without_dev_mode(monkeypatch, capsys):
    monkeypatch.delenv("ARGONAUTS_DEV", raising=False)
    monkeypatch.setattr(sim_nodes, "load_env", lambda: {"ARGONAUTS_DEV": "0"})
    assert sim_nodes.main(["--count", "1"]) == 2
    assert "dev mode only" in capsys.readouterr().err


class FakeNode:
    kid, site, cut, mode = "esp32-02", "site2", False, "remote"

    def __init__(self, sent):
        self.sent = sent

    def publish(self, values, now_ms):
        self.sent.append(values["meter_out_1"]["flow"])

    def set_cut(self, cut):
        self.cut = cut

    def close(self):
        pass


def _bare_sim(sent, count):
    s = sim_nodes.Simulator.__new__(sim_nodes.Simulator)
    s.nodes, s.interval, s.count, s.ticks = [FakeNode(sent)], 0.0, count, 0
    s.overclaim_pct = s.twin_offset = 0.0
    s.plant = sim(t0=None)
    return s


def test_run_honours_count_and_stop():
    """Regression: Simulator.run() used to ignore --count when called directly (ran forever)."""
    sent = []
    s = _bare_sim(sent, 3)
    s.run()
    assert s.ticks == 3 and len(sent) == 3
    stop = threading.Event()
    stop.set()
    s.ticks = 0
    s.run(stop, 0)
    assert s.ticks == 0


def test_control_file_changes_the_running_simulation_cuts_and_stops(tmp_path):
    """scripts/demo.py drives the running simulator through --control (no restart)."""
    sent = []
    ctl = tmp_path / "ctl.json"
    s = _bare_sim(sent, 2)
    s.control, s.sites = ctl, ["site2"]
    ctl.write_text(json.dumps({"overclaim": 30, "twin_offset": 4}))
    s.run()
    assert (s.overclaim_pct, s.twin_offset) == (30.0, 4.0) and min(sent) > 1.4   # 1.2 L/min * 1.3
    ctl.write_text(json.dumps({"cut": ["site2"]}))
    assert s.apply_control() is False and s.nodes[0].cut is True
    ctl.write_text(json.dumps({"cut": []}))
    assert s.apply_control() is False and s.nodes[0].cut is False
    ctl.write_text(json.dumps({"stop": ["site2"]}))
    s.ticks = 0
    s.run(count=5)
    assert s.ticks == 0                                      # stopped before publishing anything
    ctl.write_text("not json")                               # a half-written file is ignored
    assert s.apply_control() is False


def test_setpoint_message_reaches_the_stm32():
    """What the ESP32 does with argonauts/<site>/<machine>/setpoint (keeper format)."""
    node = sim_nodes.Node.__new__(sim_nodes.Node)
    node.plant, node.setpoints_rx = sim(plan=None), 0
    msg = {"v": 1, "machine": "chiller_1", "var": "duty", "value": 0.4, "ttl_s": 60, "setpoint_id": 3}
    node.on_setpoint("argonauts/site2/chiller_1/setpoint", json.dumps(msg).encode())
    node.on_setpoint("argonauts/site2/chiller_1/setpoint", b"garbage")
    node.on_setpoint("argonauts/site2/pump_2/setpoint", json.dumps(msg).encode())   # machine mismatch
    assert node.setpoints_rx == 1 and node.plant.stm["esp32-02"].setpoints == {"chiller_1": 0.4}
    assert node.plant.modes()["esp32-02"] == "remote"


def test_clean_shutdown_continues_the_sequence(tmp_path):
    """Graceful stop -> restart continues at seq + 1; a crash skips to the next block."""
    from fake_device import SeqStore
    s = SeqStore(tmp_path / "k.seq")
    assert [s.next() for _ in range(3)] == [1, 2, 3]
    s.close()
    s2 = SeqStore(tmp_path / "k.seq")
    assert s2.next() == 4                                    # continuous after a clean stop
    s3 = SeqStore(tmp_path / "k.seq")                        # s2 "crashed" without close()
    assert s3.next() == 4 + SeqStore.BLOCK                   # never reused


def test_a_local_fallback_period_is_metered():
    """docs/uart.md section 5: fallback pumps 0.6 = 1.2 L/min, inside the YF-S201 range, so a
    period run on the STM32's fixed schedule settles (ok), never unmetered."""
    s = sim(plan=None, seed=9)
    s.window(START)
    for m in ("heater_1", "pump_1", "chiller_1", "pump_2"):
        s.setpoint(m, DEMO_PLAN[m], START)                         # one plan, then silence
    t0 = START + 120                                               # > 60 s later: local_fallback
    s.window(t0)
    assert {s.modes()[k] for k in ("esp32-01", "esp32-02")} == {"local_fallback"} and FALLBACK["pump"] == 0.6
    p = pipes(DEP)[0]
    kid_of = {m["id"]: m["device"] for _, m in iter_machines(DEP)}
    sent, recv = [], []
    for i in range(12):
        t = t0 + 5 * (i + 1)
        v = s.window(t)
        assert v["pump_1"]["duty"] == 0.6 and v["meter_out_1"]["flow"] >= 1.0
        for meter, rows in ((p.from_meter, sent), (p.to_meter, recv)):
            rows.append({"seq": i + 1, "ts": t * 1000,
                         "body": make_body(kid_of[meter], meter, i + 1, t * 1000, v[meter], "measured")})
    st = build_settlement(p, DEP, t0, 60, sent, recv)
    assert st["status"] == "ok" and st["sent"]["below_range"] == st["received"]["below_range"] == 0


@pytest.mark.parametrize("network", [False, True])
def test_twin_follows_the_boards_applied_duty_in_local_fallback_no_false_divergence(network):
    """The controller is gone: the boards and the twin all fall back. The boards run their own
    thermostat; the twin must not run a second one on its own predicted temperatures (it would
    switch at other moments: false divergences on duty, power and temperatures). It takes the
    duty the board applies, from its signed telemetry: directly when the boards are simulated in
    this process, over MQTT (observe_real_duty) when they are elsewhere (demo.py sim --real),
    one window late. The gateway's TwinMonitor (told the boards' modes by their heartbeats) sees
    no divergence from the cut to 20 min later: temperatures and heat track, and the duty and
    power the boards decide themselves are not compared in local_fallback."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "gateway"))
    from argogw.twin import TwinMonitor

    s = sim(plan=None, seed=4)
    if network:
        s.twin_input = "network"
    s.window(START)
    for m in ("heater_1", "pump_1", "chiller_1", "pump_2"):            # one plan, mirrored like the keeper
        for target in (m, *s.twins_of.get(m, ())):
            s.setpoint(target, DEMO_PLAN[m], START)
    mon = TwinMonitor(DEP)
    raised, fallback_seen, switched = [], False, set()
    for k in range(1, 240):                                             # 20 min of 5 s windows
        t = START + 5 * k
        w = s.window(t)
        if network:                                                     # what the twin's MQTT login reads
            for m in ("heater_1", "chiller_1"):
                s.observe_real_duty(m, w[m]["duty"], t)
        modes = set(s.modes().values())
        fallback_seen |= modes == {"local_fallback"}
        switched.add(w["heater_1"]["duty"])
        for m, dev in s.board_of.items():                               # the heartbeats' mode, as the gateway
            if not IDX[m].get("twin_of"):
                mon.set_mode(m, s.modes()[dev])
        for m, vals in w.items():
            raised += [a for a in mon.observe(m, vals, t * 1000, t * 1000) if a["state"] == "raised"]
    assert fallback_seen and {0.0, FALLBACK["heater"]} <= switched     # the thermostat really switched
    assert raised == [], [(a["type"], a["machine"], a["variable"], round(a["diff"], 2)) for a in raised[:5]]
