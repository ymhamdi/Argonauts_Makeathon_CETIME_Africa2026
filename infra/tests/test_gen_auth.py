import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import gen_auth  # noqa: E402
from argosec.envfile import parse_env  # noqa: E402
from argosec.siteconfig import CONTRACT_DIR, load_site  # noqa: E402


SITE1 = ("ambient_1", "heater_1", "meter_out_1", "pump_1", "tank_hot_1", "teg_1")
SITE3 = ("ambient_3", "meter_in_3", "twin_chiller_1", "twin_heater_1", "twin_tank_cold_1", "twin_tank_hot_1")


def test_least_privilege_per_device():
    p = gen_auth.permissions(load_site(CONTRACT_DIR / "site.example.json"))
    assert set(p) == {"gateway", "controller", "planner", "aas", "dashboard", "devwatch",
                      "esp32-01", "esp32-02", "esp32-03"}
    e1, e3 = p["esp32-01"], p["esp32-03"]
    assert e1["types"] == e3["types"] == ["MQTT"]
    assert sorted(e1["pub"]) == sorted(f"argonauts.site1.{m}.{k}" for m in SITE1 for k in ("telemetry", "heartbeat"))
    assert sorted(e1["sub"]) == sorted(f"argonauts.site1.{m}.setpoint" for m in SITE1)
    assert sorted(e3["pub"]) == sorted(f"argonauts.site3.{m}.{k}" for m in SITE3 for k in ("telemetry", "heartbeat"))
    for kid, own in (("esp32-01", "site1"), ("esp32-02", "site2"), ("esp32-03", "site3")):
        subjects = p[kid]["pub"] + p[kid]["sub"]
        assert all(s.startswith(f"argonauts.{own}.") for s in p[kid]["pub"]), kid     # publishes: own site only
        outside = [s for s in p[kid]["sub"] if not s.startswith(f"argonauts.{own}.")]
        # the ONE exception: the twin board reads the VERIFIED telemetry of the real actuators it
        # mirrors (their applied duty is its input in local_fallback); real boards read nothing else
        assert sorted(outside) == (["argonauts.site1.heater_1.verified", "argonauts.site2.chiller_1.verified"]
                                   if kid == "esp32-03" else []), kid
        assert not any("*" in s or ">" in s for s in subjects), kid


def test_service_users():
    p = gen_auth.permissions(load_site(CONTRACT_DIR / "site.example.json"))
    assert p["dashboard"]["pub"] == [] and p["dashboard"]["sub"] == ["argonauts.>"]
    gw = p["gateway"]["pub"]
    assert not any(s.endswith(".setpoint") for s in gw)
    assert "argonauts.site1.settlement" in gw and "argonauts.site2.settlement" in gw
    assert "argonauts.site3.settlement_sim" in gw and "argonauts.site3.settlement" not in gw
    assert all(f"argonauts.{s}.alert" in gw for s in ("site1", "site2", "site3"))
    assert sorted(p["gateway"]["sub"]) == sorted(f"argonauts.site{i}.*.{k}" for i in (1, 2, 3)
                                                 for k in ("telemetry", "heartbeat"))
    assert p["controller"]["pub"] == [f"argonauts.site{i}.*.setpoint" for i in (1, 2, 3)]


def test_keeper_and_planner():
    """controller = setpoint keeper: reads requests, writes setpoints, answers requests.
    planner (Haffouz): may publish ONLY setpoint_request, for the real actuators."""
    p = gen_auth.permissions(load_site(CONTRACT_DIR / "site.example.json"))
    c, pl = p["controller"], p["planner"]
    assert c["sub"] == [f"argonauts.site{i}.*.setpoint_request" for i in (1, 2, 3)] and c["allow_responses"]
    assert pl["pub"] == ["argonauts.site1.heater_1.setpoint_request", "argonauts.site1.pump_1.setpoint_request",
                         "argonauts.site2.chiller_1.setpoint_request", "argonauts.site2.pump_2.setpoint_request",
                         "argonauts.site2.alert"]   # its health alert (descaling): the chiller's site only
    assert not any(s.endswith(".setpoint") for s in pl["pub"])
    assert "argonauts.site1.*.setpoint" in pl["sub"] and "argonauts.site1.*.verified" in pl["sub"]
    assert "_INBOX.>" in pl["sub"]                     # replies to nats request()
    for user, perms in p.items():                      # nobody else may ask
        if user != "planner":
            assert not any(s.endswith("setpoint_request") for s in perms["pub"]), user
    conf = gen_auth.render(p, {u: "$2b$11$x" for u in p})
    assert conf.count("allow_responses: true") == 1


def test_end_to_end_writes_hashes_not_passwords(tmp_path, capsys):
    env = tmp_path / ".env"
    out = tmp_path / "auth.conf"
    env.write_text("SITE_JSON=contract/site.example.json\nNATS_PASS_GATEWAY=keepme-123\n")
    assert gen_auth.main(["--env", str(env), "--out", str(out)]) == 0
    values = parse_env(env.read_text())
    assert values["NATS_PASS_GATEWAY"] == "keepme-123"
    pw = [values[k] for k in values if k.startswith("NATS_PASS_")]
    assert len(pw) == 9 and all(pw)
    conf = out.read_text()
    printed = capsys.readouterr().out
    for secret in pw:
        assert secret not in conf and secret not in printed
    assert conf.count("$2b$") == 9
    assert 'publish: { deny: [">"] }' in conf  # dashboard


def test_refuses_invalid_site(tmp_path):
    env = tmp_path / ".env"
    env.write_text("")
    rc = gen_auth.main(["--env", str(env), "--out", str(tmp_path / "a.conf"),
                        "--site", str(CONTRACT_DIR / "site.invalid.example.json")])
    assert rc == 1 and not (tmp_path / "a.conf").exists()


def test_aas_adapter_is_read_only():
    """Ons's AAS / OPC UA adapter: verified telemetry, records, proof.status and settlements,
    nothing else, and no publish at all."""
    p = gen_auth.permissions(load_site(CONTRACT_DIR / "site.example.json"))["aas"]
    assert p["types"] == ["STANDARD"] and p["pub"] == []
    settle = {"site1": "settlement", "site2": "settlement", "site3": "settlement_sim"}
    assert sorted(p["sub"]) == sorted(f"argonauts.{s}.{x}" for s in settle
                                      for x in ("*.verified", "*.record", "proof.status", settle[s]))
    assert not any(x.endswith((".setpoint", ".setpoint_request", ".heartbeat", ".alert", ".status"))
                   and not x.endswith("proof.status") for x in p["sub"])
    conf = gen_auth.render({"aas": p}, {"aas": "$2b$11$x"})
    assert 'publish: { deny: [">"] }' in conf


def test_only_the_gateway_publishes_verified_and_raw_telemetry_is_for_gateway_and_devwatch():
    p = gen_auth.permissions(load_site(CONTRACT_DIR / "site.example.json"))
    for user, perms in p.items():
        pub_verified = [x for x in perms["pub"] if x.endswith(".verified")]
        assert bool(pub_verified) == (user == "gateway"), user
        raw = [x for x in perms["sub"] if x.endswith(".telemetry")]
        assert bool(raw) == (user in ("gateway", "devwatch")), user
    gw_verified = sorted(x for x in p["gateway"]["pub"] if x.endswith(".verified"))
    assert gw_verified == [f"argonauts.site{i}.*.verified" for i in (1, 2, 3)]
    for user in ("aas", "planner"):
        assert {f"argonauts.site{i}.*.verified" for i in (1, 2, 3)} <= set(p[user]["sub"]), user
    d = p["dashboard"]
    assert d["sub"] == ["argonauts.>"] and d["sub_deny"] == ["argonauts.*.*.telemetry"] and d["pub"] == []
    assert p["devwatch"]["pub"] == [] and p["devwatch"]["types"] == ["STANDARD"]
    conf = gen_auth.render(p, {u: "$2b$11$x" for u in p})
    assert 'subscribe: { allow: ["argonauts.>"], deny: ["argonauts.*.*.telemetry"] }' in conf
