"""security/verify.py against a DB produced by the real gateway code (Hedera mocked)."""
import json
import sqlite3
import sys
from pathlib import Path

import pytest

from argogw.service import Gateway
from argosec.keys import Keyring
from argosec.siteconfig import CONTRACT_DIR, load_site
from gwfakes import T0, FakeAnchor, FakeGraph, tsubj

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "security"))
import verify  # noqa: E402

SITE = load_site(CONTRACT_DIR / "site.example.json")


@pytest.fixture
def anchored_db(settings, devices):
    """Per site (site1, site2): two anchored 1-minute batches + one still pending.
    The twin (site3) sends too: its readings must never disturb the real roots."""
    anchor = FakeAnchor()
    gw = Gateway(settings, anchor, FakeGraph(), now=T0)
    for p in range(3):
        start = T0 + 60 * p
        for i in range(0, 60, 5):
            t = start + i
            for kid, m, v in (("esp32-01", "heater_1", {"P_heater": 300.0 + i / 10, "duty": 0.9}),
                              ("esp32-02", "chiller_1", {"P_peltier": 60.0, "duty": 1.0}),
                              ("esp32-03", "twin_heater_1", {"P_heater": 300.0, "duty": 0.9})):
                gw.on_message(tsubj(m), devices.env(kid, m, t, v), now=t)
        gw.tick(start + 66)
        if p < 2:
            gw.outbox_step(start + 66)
    gw.store.close()
    return settings.db_path, anchor, Keyring.from_devices_json(devices.path)


def run(db, anchor, ring, **kw):
    return verify.verify_db(db, site=SITE, keyring=ring, topic=anchor.topic,
                            fetch=lambda topic, seq: anchor.by_seq(seq), **kw)


def test_untouched(anchored_db):
    db, anchor, ring = anchored_db
    rep = run(db, anchor, ring, machine="heater_1")
    assert rep.verdict == "UNTOUCHED"
    assert [(r.batch_id.split(":")[0], r.pending) for r in rep.results] == \
        [("site1", False), ("site1", False), ("site1", True)]
    assert all(r.proof_ok for r in rep.anchored)
    full = run(db, anchor, ring)
    assert full.verdict == "UNTOUCHED" and len(full.anchored) == 4  # 2 sites x 2 periods


def test_time_range(anchored_db):
    db, anchor, ring = anchored_db
    rep = run(db, anchor, ring, t_from=int(T0) + 60, t_to=int(T0) + 120)
    assert [(r.start, r.batch_id) for r in rep.results] == [(int(T0) + 60, f"site1:{int(T0) + 60}"),
                                                             (int(T0) + 60, f"site2:{int(T0) + 60}")]


def _tamper(db, tmp_path, sql, params=()):
    copy = tmp_path / "copy.db"
    copy.write_bytes(Path(db).read_bytes())
    c = sqlite3.connect(copy)
    c.execute(sql, params)
    c.commit()
    c.close()
    return copy


def test_tampered_raw_value_detected(anchored_db, tmp_path):
    db, anchor, ring = anchored_db
    copy = tmp_path / "t.db"
    what = verify.tamper_copy(Path(db), copy, "heater_1", SITE)
    assert "heater_1" in what
    rep = run(copy, anchor, ring)
    assert rep.verdict == "TAMPERED"
    bad = [r for r in rep.results if not r.ok][0]
    text = "\n".join(bad.reasons)
    assert "SIGNATURE INVALID" in text and "!= Hedera root" in text and "rewritten too" in text
    assert run(db, anchor, ring).verdict == "UNTOUCHED"  # original untouched


def test_deleted_reading_detected(anchored_db, tmp_path):
    db, anchor, ring = anchored_db
    copy = _tamper(db, tmp_path, "DELETE FROM readings WHERE id = (SELECT MIN(id) FROM readings)")
    rep = run(copy, anchor, ring)
    assert rep.verdict == "TAMPERED" and any("!= Hedera root" in w for r in rep.results for w in r.reasons)


def test_moved_reading_detected(anchored_db, tmp_path):
    db, anchor, ring = anchored_db
    copy = _tamper(db, tmp_path, "UPDATE readings SET period_start = period_start + 60 "
                                 "WHERE id = (SELECT MIN(id) FROM readings)")
    assert run(copy, anchor, ring).verdict == "TAMPERED"


def test_simulated_reading_slipped_into_real_data_detected(anchored_db, tmp_path, devices):
    """Insider with the site1 key signs a SIMULATED reading for heater_1 and inserts it
    into an anchored real period: the verifier refuses it (and the root breaks too)."""
    db, anchor, ring = anchored_db
    raw = json.loads(devices.env("esp32-01", "heater_1", T0 + 30, {"P_heater": 900.0, "duty": 0.9},
                                 seq=9999, source="simulated"))
    copy = _tamper(db, tmp_path, "INSERT INTO readings(kid,site,machine,source,seq,ts,rx_ts,period_start,body,sig) "
                   "VALUES('esp32-01','site1','heater_1','simulated',9999,?,?,?,?,?)",
                   (int((T0 + 30) * 1000), int((T0 + 30) * 1000), int(T0), raw["body"], raw["sig"]))
    rep = run(copy, anchor, ring)
    assert rep.verdict == "TAMPERED"
    text = "\n".join(w for r in rep.results for w in r.reasons)
    assert "source 'simulated' found among real data" in text


def test_twin_readings_do_not_affect_real_roots(anchored_db, tmp_path):
    db, anchor, ring = anchored_db
    copy = _tamper(db, tmp_path, "DELETE FROM readings WHERE source='simulated'")
    assert run(copy, anchor, ring).verdict == "UNTOUCHED"


def test_redirected_hedera_pointer_detected(anchored_db, tmp_path):
    db, anchor, ring = anchored_db
    # site2's batch now points at site1's Hedera message
    copy = _tamper(db, tmp_path, "UPDATE batches SET hedera_seq = (SELECT hedera_seq FROM batches WHERE batch_id=?) "
                   "WHERE batch_id=?", (f"site1:{int(T0)}", f"site2:{int(T0)}"))
    assert run(copy, anchor, ring).verdict == "TAMPERED"


def test_cli_tamper_demo(anchored_db, capsys, monkeypatch):
    db, anchor, ring = anchored_db
    devices = Path(db).parent / "devices.json"
    rc = verify.main(["--db", str(db), "--topic", anchor.topic, "--devices", str(devices),
                      "--machine", "heater_1", "--tamper-demo"],
                     fetch=lambda topic, seq: anchor.by_seq(seq))
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "RESULT: UNTOUCHED" in out and "RESULT: TAMPERED" in out and "DEMO PASSED" in out


def test_cli_tamper_demo_json_for_the_dashboard(anchored_db, tmp_path, capsys):
    db, anchor, ring = anchored_db
    devices = Path(db).parent / "devices.json"
    out = tmp_path / "tamper.json"
    rc = verify.main(["--db", str(db), "--topic", anchor.topic, "--devices", str(devices),
                      "--machine", "heater_1", "--tamper-demo", "--json", str(out)],
                     fetch=lambda topic, seq: anchor.by_seq(seq))
    capsys.readouterr()
    j = json.loads(out.read_text(encoding="utf-8"))
    assert rc == 0 and j["passed"] is True
    assert (j["original"], j["tampered"]) == ("UNTOUCHED", "TAMPERED")
    assert "heater_1" in j["changed"] and j["failing"] and j["failing"][0]["kind"] == "batch"


def test_cli_exit_codes(anchored_db, capsys):
    db, anchor, ring = anchored_db
    devices = str(Path(db).parent / "devices.json")
    ok = verify.main(["--db", str(db), "--topic", anchor.topic, "--devices", devices],
                     fetch=lambda t, s: anchor.by_seq(s))
    assert ok == 0

    def down(t, s):
        raise verify.HederaUnavailable("mirror node unreachable (mock)")
    assert verify.main(["--db", str(db), "--topic", anchor.topic, "--devices", devices], fetch=down) == 4


def test_mirror_fetcher_parses_response(monkeypatch):
    payload = {"v": 1, "type": "batch", "batch": "site1:1", "root": "ab"}

    class R:
        status_code = 200

        def json(self):
            import base64
            return {"message": base64.b64encode(json.dumps(payload).encode()).decode(),
                    "consensus_timestamp": "1763028901.000000001"}
    monkeypatch.setattr(verify.httpx, "get", lambda url, timeout: R())
    m = verify.mirror_fetcher("https://mirror.example")("0.0.42", 7)
    assert m["root"] == "ab" and m["_consensus_timestamp"] == "1763028901.000000001"


def test_copy_db_includes_uncheckpointed_wal(tmp_path):
    """The gateway DB is in WAL mode: a plain file copy can miss recent rows."""
    src = tmp_path / "live.db"
    w = sqlite3.connect(src)
    w.execute("PRAGMA journal_mode=WAL")
    w.execute("PRAGMA wal_autocheckpoint=0")
    w.execute("CREATE TABLE t (x)")
    w.execute("INSERT INTO t VALUES (42)")
    w.commit()  # still open: rows live only in live.db-wal
    dst = tmp_path / "copy.db"
    verify.copy_db(src, dst)
    w.close()
    c = sqlite3.connect(dst)
    assert c.execute("SELECT x FROM t").fetchall() == [(42,)]
    c.close()
