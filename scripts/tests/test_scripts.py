"""Pure parts of the demo scripts (the live parts are exercised by `demo.py all` and
`resilience.py`, see docs/demo-checklist.md)."""
import json
import sys
from pathlib import Path

import pytest
from nacl.signing import SigningKey

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import demo  # noqa: E402
import demolib as L  # noqa: E402
import venue_wifi  # noqa: E402
import watch_devices as W  # noqa: E402
from argosec.envelope import make_body, sign_envelope  # noqa: E402
from argosec.keys import Keyring  # noqa: E402


def test_wsl_path():
    if sys.platform == "win32":
        assert L.wsl_path(Path(r"C:\Users\x\repo\infra")) == "/mnt/c/Users/x/repo/infra"
    assert L.INFRA_WSL.endswith("/infra")


def test_every_demo_step_is_a_subcommand():
    assert set(demo.STEPS) <= set(demo.COMMANDS)
    ap = demo.build_parser()
    for cmd in [*demo.STEPS, "stop", "all"]:
        assert ap.parse_args([cmd]).cmd == cmd
    assert ap.parse_args(["start", "--native-nats"]).native_nats
    assert ap.parse_args(["netcut", "--site", "site1", "--down", "30"]).down == 30
    with pytest.raises(SystemExit):
        ap.parse_args(["nonsense"])


def test_results_lines(capsys):
    R = L.Results()
    R.check(True, "a", "x")
    R.check(False, "b")
    out = capsys.readouterr().out.splitlines()
    assert out == ["PASS  a  x", "FAIL  b"] and not R.ok


def test_set_env_line_touches_only_that_key(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("A=1\nNATS_HOSTS=localhost,nats\nSECRET=s3cr3t\n", encoding="utf-8")
    monkeypatch.setattr(venue_wifi, "ENV_FILE", env)
    assert venue_wifi.set_env_line("NATS_HOSTS", "localhost,nats,127.0.0.1,10.0.0.7") == "localhost,nats"
    assert env.read_text() == "A=1\nNATS_HOSTS=localhost,nats,127.0.0.1,10.0.0.7\nSECRET=s3cr3t\n"
    assert venue_wifi.set_env_line("NEW", "v") is None and env.read_text().endswith("NEW=v\n")


def _env(sk, seq, ts_ms, machine="heater_1", values=None):
    return sign_envelope(make_body("esp32-01", machine, seq, ts_ms, values or {}, "measured"), "esp32-01", sk)


def test_device_watch_gaps_replays_skew_and_bad_signatures():
    sk = SigningKey.generate()
    ring = Keyring({"esp32-01": sk.verify_key})
    d = W.Device("esp32-01", ["heater_1"])
    now = 1_794_000_000.0
    d.packet(now, "argonauts.site1.heater_1.telemetry", _env(sk, 10, int(now * 1000)), ring)
    d.packet(now, "argonauts.site1.heater_1.heartbeat", _env(sk, 11, int(now * 1000), values={"mode": "remote"}), ring)
    d.packet(now, "argonauts.site1.heater_1.telemetry", _env(sk, 15, int(now * 1000) - 3500), ring)   # 3 lost
    d.packet(now, "argonauts.site1.heater_1.telemetry", _env(sk, 11, int(now * 1000)), ring)          # replay
    forged = json.loads(_env(SigningKey.generate(), 16, int(now * 1000)))
    d.packet(now, "argonauts.site1.heater_1.telemetry", json.dumps(forged).encode(), ring)
    assert (d.sig_ok, d.sig_fail, d.gaps, d.lost, d.replays, d.last_seq, d.mode) == (4, 1, 1, 3, 1, 15, "remote")
    probs = " ".join(d.problems(now))
    assert "bad signatures" in probs and "replayed" in probs
    assert "clock skew" not in probs                      # last packet was on time
    d.packet(now, "argonauts.site1.heater_1.telemetry", _env(sk, 17, int(now * 1000) - 400_000), ring)
    assert "SNTP not synced" in " ".join(d.problems(now))
    assert W.Device("esp32-02", []).problems(now) == ["never seen"]
