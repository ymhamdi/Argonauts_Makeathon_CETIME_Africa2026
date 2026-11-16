import pytest

from argosec.envelope import make_body
from argosec.records import (NotRealDataError, Reading, build_record, period_start, rebuild_period,
                             record_bytes, record_leaf)
from argosec.siteconfig import CONTRACT_DIR, load_site

DEP = load_site(CONTRACT_DIR / "site.example.json")


def readings(n=4, p=360.0, dt_ms=5000, start_ms=1763028000000, seq0=10):
    out = []
    for i in range(n):
        vals = {"P_heater": p, "T_top": 50.0 + i}
        ts = start_ms + i * dt_ms
        out.append(Reading(seq0 + i, ts, make_body("esp32-01", "heater_1", seq0 + i, ts, vals), vals))
    return out


def rec(rs, **kw):
    return build_record(site="site1", machine="heater_1", device="esp32-01", start=1763028000,
                        period_s=900, readings=rs, power_vars=["P_heater"], **kw)


def test_record_fields_and_kwh():
    r = rec(readings())
    assert r["n"] == 4 and r["seq_first"] == 10 and r["seq_last"] == 13
    assert r["avg"]["T_top"] == 51.5 and r["min"]["T_top"] == 50.0 and r["max"]["T_top"] == 53.0
    # 360 W for 15 s = 1.5 Wh = 0.0015 kWh
    assert r["kwh"]["P_heater"] == pytest.approx(0.0015)
    assert r["period_end"] - r["period_start"] == 900


def test_kwh_skips_long_gaps():
    rs = readings(n=2, dt_ms=120_000)  # 2 min gap: device was offline, do not invent energy
    assert rec(rs)["kwh"]["P_heater"] == 0.0


def test_deterministic_and_order_independent():
    rs = readings()
    assert record_bytes(rec(rs)) == record_bytes(rec(list(reversed(rs))))


def test_raw_digest_detects_changed_raw_body():
    rs = readings()
    changed = list(rs)
    r = changed[1]
    changed[1] = Reading(r.seq, r.ts, r.body_str.replace("51.0", "51.000"), r.values)
    a, b = rec(rs), rec(changed)
    assert a["avg"] == b["avg"] and a["raw_digest"] != b["raw_digest"]
    assert record_leaf(a) != record_leaf(b)


def test_period_alignment():
    assert period_start(1763028899999, 900) == 1763028000
    assert period_start(1763028900000, 900) == 1763028900
    assert period_start(1763028059999, 60) == 1763028000


def _row(kid, machine, seq, source, ts=1763028000000):
    return {"kid": kid, "machine": machine, "seq": seq, "ts": ts,
            "body": make_body(kid, machine, seq, ts, {"P_heater": 300.0, "duty": 0.9}, source)}


def test_rebuild_period_builds_real_records_per_site():
    recs = rebuild_period([_row("esp32-01", "heater_1", 1, "measured")], DEP, "site1", 1763028000, 60)
    assert [(r["site"], r["machine"]) for r in recs] == [("site1", "heater_1")]


def test_simulated_reading_can_never_enter_a_real_record():
    with pytest.raises(NotRealDataError, match="source 'simulated'"):
        rebuild_period([_row("esp32-01", "heater_1", 1, "measured"), _row("esp32-01", "heater_1", 2, "simulated")],
                       DEP, "site1", 1763028000, 60)
    with pytest.raises(NotRealDataError, match="twin_heater_1 is not a machine of site1"):
        rebuild_period([_row("esp32-03", "twin_heater_1", 1, "measured")], DEP, "site1", 1763028000, 60)
    with pytest.raises(NotRealDataError, match="simulated site"):
        rebuild_period([_row("esp32-03", "twin_heater_1", 1, "simulated")], DEP, "site3", 1763028000, 60)
