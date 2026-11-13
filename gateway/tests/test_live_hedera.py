"""Full chain against the REAL Hedera testnet (opt-in; costs a few testnet tinybars).

    sh infra/gen-certs.sh && python infra/gen_auth.py      # once
    python gateway/scripts/create_topic.py                   # once, HEDERA_TOPIC_ID in infra/.env
    ARGO_NATS_SERVER=/path/to/nats-server ARGO_HEDERA_LIVE=1 pytest -s gateway/tests/test_live_hedera.py

fake_device (MQTT/TLS, real esp32-01 key) -> NATS -> Gateway.run() (10 s periods)
-> Merkle batch -> HCS topic (real) -> security/verify.py against the public mirror
node: UNTOUCHED. Then one byte of one signed raw reading is flipped in a COPY of the
DB -> TAMPERED (and the 'careful attacker' tamper_copy -> TAMPERED too).
Neo4j stays mocked. The DB and a small JSON report are kept in gateway/data/
(gitignored) so `python security/verify.py --db gateway/data/live_e2e.db` can be re-run.
"""
import asyncio
import json
import os
import socket
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

from argogw.anchor import HederaAnchor
from argogw.config import Settings
from argogw.service import Gateway
from argosec.envfile import load_env
from argosec.keys import Keyring
from argosec.siteconfig import CONTRACT_DIR, load_site
from gwfakes import FakeGraph

NATS_BIN = os.environ.get("ARGO_NATS_SERVER")
ROOT = Path(__file__).resolve().parents[2]
ENV = load_env() if (ROOT / "infra" / ".env").exists() else {}
pytestmark = pytest.mark.skipif(
    not (NATS_BIN and os.environ.get("ARGO_HEDERA_LIVE") == "1" and ENV.get("HEDERA_TOPIC_ID")
         and (ROOT / "security/keys/esp32-01.key").exists()),
    reason="set ARGO_NATS_SERVER + ARGO_HEDERA_LIVE=1, HEDERA_* in infra/.env, dev device keys")
sys.path[:0] = [str(ROOT / "security" / "tools"), str(ROOT / "security")]
import verify  # noqa: E402

SITE = load_site(CONTRACT_DIR / "site.example.json")
KEEP_DIR = ROOT / "gateway" / "data"


@pytest.fixture
def server(tmp_path):
    p = subprocess.Popen([NATS_BIN, "-c", "nats.conf", "-sd", str(tmp_path / "js")],
                         cwd=ROOT / "infra" / "nats", stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    t0 = time.time()
    while time.time() - t0 < 10:
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", 8883)) == 0:
                break
        time.sleep(0.1)
    yield
    p.terminate()
    p.wait(10)


def _flip_one_byte(src: Path, dst: Path) -> str:
    """Copy the DB and change exactly one byte of one anchored, signed raw body."""
    verify.copy_db(src, dst)
    db = sqlite3.connect(dst)
    rid, body = db.execute(
        "SELECT r.id, r.body FROM readings r JOIN batches b ON b.period_start = r.period_start "
        "WHERE b.hedera_seq IS NOT NULL ORDER BY r.id LIMIT 1").fetchone()
    i = body.index('"values"')
    i = next(j for j in range(i, len(body)) if body[j].isdigit())
    new = body[:i] + ("1" if body[i] != "1" else "2") + body[i + 1:]
    assert len(new.encode()) == len(body.encode()) and sum(a != b for a, b in zip(new, body)) == 1
    db.execute("UPDATE readings SET body = ? WHERE id = ?", (new, rid))
    db.commit()
    db.close()
    return f"reading id {rid}: byte {i} {body[i]!r} -> {new[i]!r}"


def test_device_to_hedera_to_verifier(server, tmp_path):
    import nats
    import fake_device

    s = Settings.from_env(env={**ENV, "GATEWAY_PERIOD_S": "10", "GATEWAY_CLOSE_GRACE_S": "1",
                               "GATEWAY_DB": str(tmp_path / "gw.db")})
    anchor = HederaAnchor(s.hedera_network, s.hedera_operator_id, s.hedera_operator_key, s.hedera_topic_id)
    gw = Gateway(s, anchor, FakeGraph())

    async def run():
        import ssl
        stop = asyncio.Event()
        gw_task = asyncio.create_task(gw.run(stop))
        ctx = ssl.create_default_context(cafile=str(ROOT / ENV["NATS_CA"]))
        dash = await nats.connect("tls://localhost:4222", tls=ctx, user="dashboard",
                                  password=ENV["NATS_PASS_DASHBOARD"])
        seen = []

        async def cb(m):
            seen.append((m.subject, json.loads(m.data)))
        await dash.subscribe("argonauts.site1.proof.status", cb=cb)
        await asyncio.sleep(1)
        rc = await asyncio.to_thread(fake_device.main, ["--kid", "esp32-01", "--interval", "1", "--count", "12"])
        assert rc == 0
        for _ in range(900):  # real HCS consensus: a few seconds per batch
            if any(d["state"] == "anchored" for _, d in seen):
                break
            await asyncio.sleep(0.1)
        stop.set()
        await gw_task
        await dash.close()
        return seen

    seen = asyncio.run(run())
    anchored = [d for _, d in seen if d["state"] == "anchored"]
    assert anchored, f"no batch anchored on testnet; proof.status seen: {seen}"
    assert anchored[0]["hedera"]["topic"] == s.hedera_topic_id

    # --- independent verification against the public mirror node
    db = Path(s.db_path)
    ring = Keyring.from_devices_json(ROOT / "security" / "devices.json")
    fetch = verify.mirror_fetcher(s.hedera_mirror_url)

    def verify_until_visible(path):
        for _ in range(60):  # mirror node lags consensus by a few seconds
            rep = verify.verify_db(path, site=SITE, keyring=ring, topic=s.hedera_topic_id, fetch=fetch)
            if rep.anchored and all(r.hedera_root for r in rep.anchored):
                return rep
            time.sleep(2)
        return rep

    rep = verify_until_visible(db)
    assert rep.verdict == "UNTOUCHED", [r.reasons for r in rep.results]

    flipped = tmp_path / "one_byte.db"
    what = _flip_one_byte(db, flipped)
    rep_t = verify.verify_db(flipped, site=SITE, keyring=ring, topic=s.hedera_topic_id, fetch=fetch)
    assert rep_t.verdict == "TAMPERED"
    assert any("SIGNATURE INVALID" in w for r in rep_t.results for w in r.reasons)

    careful = tmp_path / "careful.db"
    verify.tamper_copy(db, careful, "heater_1", SITE)
    rep_c = verify.verify_db(careful, site=SITE, keyring=ring, topic=s.hedera_topic_id, fetch=fetch)
    assert rep_c.verdict == "TAMPERED"
    assert any("!= Hedera root" in w for r in rep_c.results for w in r.reasons)
    assert verify.verify_db(db, site=SITE, keyring=ring, topic=s.hedera_topic_id,
                            fetch=fetch).verdict == "UNTOUCHED"  # original still fine

    # keep evidence for the demo (gateway/data/ is gitignored; no secrets in it)
    KEEP_DIR.mkdir(parents=True, exist_ok=True)
    verify.copy_db(db, KEEP_DIR / "live_e2e.db")
    net, topic = s.hedera_network, s.hedera_topic_id
    # key registry (kid, pubkey, site, machines, date) must be readable back from the mirror node
    from argosec.registry import check_registry, registry_entries
    lister = verify.mirror_list_fetcher(s.hedera_mirror_url)
    entries = registry_entries(ROOT / "security" / "devices.json", SITE)
    for _ in range(30):
        topic_msgs = lister(s.hedera_topic_id)
        keys_state = check_registry(entries, topic_msgs)
        if set(keys_state.values()) == {"registered"}:
            break
        time.sleep(2)
    assert set(keys_state.values()) == {"registered"}, keys_state
    key_msgs = {m["kid"]: m["_seq"] for m in topic_msgs if m.get("kind") == "key"}

    report = {
        "topic": topic,
        "topic_hashscan": f"https://hashscan.io/{net}/topic/{topic}",
        "batches": [{"batch_id": r.batch_id, "root": r.hedera_root, "hcs_seq": r.hedera_seq,
                     "consensus": r.consensus,
                     "hashscan_tx": f"https://hashscan.io/{net}/transaction/{r.consensus}",
                     "mirror": f"{s.hedera_mirror_url}/api/v1/topics/{topic}/messages/{r.hedera_seq}"}
                    for r in rep.anchored],
        "untouched": rep.verdict, "one_byte_flip": {"change": what, "verdict": rep_t.verdict},
        "careful_attacker": rep_c.verdict,
        "key_registry": {kid: {"hcs_seq": seq, "mirror": f"{s.hedera_mirror_url}/api/v1/topics/{topic}/messages/{seq}"}
                         for kid, seq in sorted(key_msgs.items())},
    }
    (KEEP_DIR / "live_e2e_report.json").write_text(json.dumps(report, indent=2))
    print("\n" + json.dumps(report, indent=2))
