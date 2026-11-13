import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import gen_auth  # noqa: E402
from argosec.envfile import parse_env  # noqa: E402
from argosec.siteconfig import CONTRACT_DIR, load_site  # noqa: E402


def test_least_privilege():
    p = gen_auth.permissions(load_site(CONTRACT_DIR / "site.example.json"))
    e1 = p["esp32-01"]
    assert e1["types"] == ["MQTT"]
    assert sorted(e1["pub"]) == sorted(
        f"argonauts.site1.{m}.{k}" for m in ("heater_1", "pump_1", "tank_hot_1") for k in ("telemetry", "heartbeat"))
    assert sorted(e1["sub"]) == sorted(f"argonauts.site1.{m}.setpoint" for m in ("heater_1", "pump_1", "tank_hot_1"))
    assert not any("chiller_1" in s for s in e1["pub"] + e1["sub"])
    assert not any("*" in s or ">" in s for s in e1["pub"] + e1["sub"])
    assert p["dashboard"]["pub"] == []
    assert "argonauts.site1.*.setpoint" not in p["gateway"]["pub"]


def test_end_to_end_writes_hashes_not_passwords(tmp_path, capsys):
    env = tmp_path / ".env"
    out = tmp_path / "auth.conf"
    env.write_text("SITE_JSON=contract/site.example.json\nNATS_PASS_GATEWAY=keepme-123\n")
    assert gen_auth.main(["--env", str(env), "--out", str(out)]) == 0
    values = parse_env(env.read_text())
    assert values["NATS_PASS_GATEWAY"] == "keepme-123"
    pw = [values[k] for k in values if k.startswith("NATS_PASS_")]
    assert len(pw) == 5 and all(pw)
    conf = out.read_text()
    printed = capsys.readouterr().out
    for secret in pw:
        assert secret not in conf and secret not in printed
    assert conf.count("$2b$") == 5
    assert 'publish: { deny: [">"] }' in conf  # dashboard


def test_refuses_invalid_site(tmp_path):
    env = tmp_path / ".env"
    env.write_text("")
    rc = gen_auth.main(["--env", str(env), "--out", str(tmp_path / "a.conf"),
                        "--site", str(CONTRACT_DIR / "site.invalid.example.json")])
    assert rc == 1 and not (tmp_path / "a.conf").exists()
