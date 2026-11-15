"""The dev-mode simulator: physics consistent with site.json, settlement and twin."""
import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import sim_nodes  # noqa: E402
from argosec.envelope import make_body  # noqa: E402
from argosec.settlement import build_settlement  # noqa: E402
from argosec.siteconfig import CONTRACT_DIR, check_values, iter_machines, load_site, machine_index, pipes  # noqa: E402

DEP = load_site(CONTRACT_DIR / "site.example.json")
START = 1763028000


def test_every_declared_variable_is_simulated_with_its_unit():
    """All variables of every machine's type, in the type's order, and the gateway's
    contract check (names, bool vs number, duty in [0, 1]) accepts them."""
    idx = machine_index(DEP)
    for t in range(START, START + 600, 37):
        vals = sim_nodes.plant_values(t, random.Random(t))
        assert set(vals) == set(idx)
        for mid, info in idx.items():
            sent = [n for n, s in info["var_specs"].items()
                    if not s.get("shared") and (mid, n) != ("pump_2", "flow_rate")]   # no flowmeter
            # ESP32-computed values are in every window (chiller Q_drive, COP_used, Q_cold)
            assert all(vals[mid][n] is not None for n, s in info["var_specs"].items() if s["agg"] == "formula")
            assert list(vals[mid]) == sent, mid
            assert check_values(info["var_specs"], vals[mid]) is None, mid
            for name, v in vals[mid].items():
                assert isinstance(v, bool) == (info["variables"][name] == "bool"), (mid, name)


def test_q_cold_is_computed_from_the_signed_meter_in_2_window():
    """Node 2's ESP32: Q_drive = m_dot * c_p * dT from the values meter_in_2 signs in the
    same window, Q_cold = COP_used * Q_drive, COP_used = COP_nominal: recomputable."""
    for name, meter in (("chiller_1", "meter_in_2"), ("twin_chiller_1", "meter_in_3")):
        vals = sim_nodes.plant_values(START, random.Random(3))
        v, mv = vals[name], vals[meter]
        q_drive = mv["flow"] / 60 * 1.0 * 4186 * (mv["T_supply"] - mv["T_return"])
        assert v["Q_drive"] == pytest.approx(q_drive, abs=1e-3)
        assert v["COP_used"] == machine_index(DEP)["chiller_1"]["params"]["COP_nominal"]
        assert v["Q_cold"] == pytest.approx(v["COP_used"] * v["Q_drive"], abs=1e-3)


def test_packets_are_5_s_windows_of_1_hz_samples(monkeypatch):
    """mean for temperatures/powers/flows, last for duty, any for cutoff_tripped."""
    calls = []
    real = sim_nodes.plant_sample

    def sample(t, rng, *a):
        calls.append(t)
        s = real(t, rng, *a)
        s["heater_1"]["cutoff_tripped"] = t == START - 2           # tripped at one sample only
        s["heater_1"]["duty"] = 0.1 * (t - START + 5)
        return s
    monkeypatch.setattr(sim_nodes, "plant_sample", sample)
    v = sim_nodes.plant_values(START, random.Random(0))["heater_1"]
    assert calls == [START - 4, START - 3, START - 2, START - 1, START]
    assert v["cutoff_tripped"] is True and v["duty"] == 0.5


def test_real_nodes_report_their_control_mode():
    assert sim_nodes.parser({}).parse_args([]).mode == "remote"
    assert sim_nodes.parser({}).parse_args(["--mode", "local_fallback"]).mode == "local_fallback"


def _settle(pipe_idx, overclaim=0.0, seed=2):
    rng = random.Random(seed)
    p = pipes(DEP)[pipe_idx]
    kid_of = {m["id"]: m["device"] for _, m in iter_machines(DEP)}
    src_of = {m["id"]: s["source"] for s, m in iter_machines(DEP)}
    sent, recv = [], []
    for i in range(12):
        t = START + 5 * i
        v = sim_nodes.plant_values(t, rng, overclaim)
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


def test_refuses_without_dev_mode(monkeypatch, capsys):
    monkeypatch.delenv("ARGONAUTS_DEV", raising=False)
    monkeypatch.setattr(sim_nodes, "load_env", lambda: {"ARGONAUTS_DEV": "0"})
    assert sim_nodes.main(["--count", "1"]) == 2
    assert "dev mode only" in capsys.readouterr().err


def test_run_honours_count_and_stop(monkeypatch):
    """Regression: Simulator.run() used to ignore --count when called directly (ran forever)."""
    import threading
    sent = []

    class FakeNode:
        kid = "esp32-01"

        def publish(self, values, now_ms):
            sent.append(now_ms)

        def close(self):
            pass
    sim = sim_nodes.Simulator.__new__(sim_nodes.Simulator)
    sim.nodes, sim.interval, sim.count, sim.ticks = [FakeNode()], 0.0, 3, 0
    sim.overclaim_pct = sim.twin_offset = 0.0
    sim.rng = random.Random(0)
    sim.run()
    assert sim.ticks == 3 and len(sent) == 3
    stop = threading.Event()
    stop.set()
    sim.ticks = 0
    sim.run(stop, 0)
    assert sim.ticks == 0


def test_control_file_changes_the_running_simulation_and_stops_cleanly(tmp_path):
    """scripts/demo.py drives the running simulator through --control (no restart)."""
    import json
    sent = []

    class FakeNode:
        kid = "esp32-02"

        def publish(self, values, now_ms):
            sent.append(values["meter_out_1"]["flow"])

        def close(self):
            pass
    ctl = tmp_path / "ctl.json"
    sim = sim_nodes.Simulator.__new__(sim_nodes.Simulator)
    sim.nodes, sim.interval, sim.count, sim.ticks = [FakeNode()], 0.0, 2, 0
    sim.overclaim_pct = sim.twin_offset = 0.0
    sim.rng, sim.control, sim.sites = random.Random(0), ctl, ["site2"]
    ctl.write_text(json.dumps({"overclaim": 30, "twin_offset": 4}))
    sim.run()
    assert (sim.overclaim_pct, sim.twin_offset) == (30.0, 4.0) and min(sent) > 1.4   # 1.2 L/min * 1.3
    ctl.write_text(json.dumps({"stop": ["site2"]}))
    sim.ticks = 0
    sim.run(count=5)
    assert sim.ticks == 0                                    # stopped before publishing anything
    ctl.write_text("not json")                               # a half-written file is ignored
    assert sim.apply_control() is False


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
