"""Key registry: (kid, pubkey, site, machines, date) anchored on Hedera as type "config"."""
import base64
import json
import sys
from pathlib import Path

from nacl.signing import SigningKey

from argogw.anchor import MAX_MESSAGE
from argogw.service import Gateway
from argosec.registry import check_registry, entry_hash, registry_entries
from gwfakes import DEP, T0, FakeAnchor, FakeGraph

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "security"))
import verify  # noqa: E402


def key_msgs(anchor):
    return [json.loads(m) for m in anchor.messages if json.loads(m).get("kind") == "key"]


def test_every_device_registered_on_hedera_and_neo4j(settings, devices):
    anchor, graph = FakeAnchor(), FakeGraph()
    gw = Gateway(settings, anchor, graph, now=T0)
    gw.outbox_step(T0 + 1)
    gw.outbox_step(T0 + 2)  # second pass: Neo4j again with the Hedera tx
    msgs = {m["kid"]: m for m in key_msgs(anchor)}
    assert set(msgs) == {"esp32-01", "esp32-02", "esp32-03"}
    e3 = msgs["esp32-03"]
    assert e3 == {"v": 1, "type": "config", "kind": "key", "kid": "esp32-03", "alg": "ed25519",
                  "pubkey": base64.b64encode(bytes(devices.keys["esp32-03"].verify_key)).decode(),
                  "site": "site3", "source": "simulated",
                  "machines": ["ambient_3", "meter_in_3", "twin_chiller_1", "twin_heater_1", "twin_tank_cold_1",
                               "twin_tank_hot_1"],
                  "date": "2026-11-13T09:00:00+00:00"}
    assert msgs["esp32-01"]["machines"] == ["ambient_1", "heater_1", "meter_out_1", "pump_1", "tank_hot_1", "teg_1"]
    assert all(len(m) < MAX_MESSAGE for m in anchor.messages)
    assert graph.keys["esp32-02"]["anchor"]["topic"] == "0.0.4242"
    assert graph.keys["esp32-02"]["entry"]["site"] == "site2"


def test_registry_is_idempotent_and_rotation_registers_again(settings, devices):
    anchor = FakeAnchor()
    gw = Gateway(settings, anchor, FakeGraph(), now=T0)
    gw.outbox_step(T0 + 1)
    gw.store.close()
    Gateway(settings, anchor, FakeGraph(), now=T0 + 10).outbox_step(T0 + 11)  # restart: nothing new
    assert len(key_msgs(anchor)) == 3

    data = json.loads(devices.path.read_text())                               # rotate esp32-01
    new = SigningKey.generate()
    data["devices"]["esp32-01"]["pubkey"] = base64.b64encode(bytes(new.verify_key)).decode()
    devices.path.write_text(json.dumps(data))
    gw3 = Gateway(settings, anchor, FakeGraph(), now=T0 + 20)
    gw3.outbox_step(T0 + 21)
    ks = key_msgs(anchor)
    assert len(ks) == 4 and ks[-1]["kid"] == "esp32-01" and ks[-1]["pubkey"] == data["devices"]["esp32-01"]["pubkey"]


def test_revoked_key_not_registered(settings, devices):
    data = json.loads(devices.path.read_text())
    data["devices"]["esp32-02"]["revoked"] = True
    devices.path.write_text(json.dumps(data))
    assert [e["kid"] for e in registry_entries(devices.path, DEP)] == ["esp32-01", "esp32-03"]


def test_registry_waits_in_outbox_when_hedera_is_down(settings, devices):
    gw = Gateway(settings, FakeAnchor(fail=99), FakeGraph(), now=T0)
    gw.outbox_step(T0 + 1)
    pending = {r["kind"] for r in gw.store.pending_outbox()}
    assert "hedera_key" in pending
    states = {r["kid"]: r["state"] for r in gw.store.db.execute("SELECT kid, state FROM key_registry")}
    assert states == {"esp32-01": "pending", "esp32-02": "pending", "esp32-03": "pending"}


def test_check_registry_latest_entry_wins(devices):
    entries = registry_entries(devices.path, DEP)
    msgs = [dict(e) for e in entries]
    assert set(check_registry(entries, msgs).values()) == {"registered"}
    stale = dict(entries[0], pubkey="AAAA")
    assert check_registry(entries, msgs + [stale])["esp32-01"] == "mismatch: pubkey"
    assert check_registry(entries, msgs[1:])["esp32-01"] == "not_registered"
    assert entry_hash(entries[0]) != entry_hash(stale)


def test_verify_keys_cli(settings, devices, capsys):
    anchor = FakeAnchor()
    Gateway(settings, anchor, FakeGraph(), now=T0).outbox_step(T0 + 1)
    listed = [dict(json.loads(m), _seq=i + 1, _consensus_timestamp=f"17630280{i:02d}.0")
              for i, m in enumerate(anchor.messages)]
    args = ["--keys", "--topic", "0.0.4242", "--devices", str(devices.path)]
    assert verify.main(args, list_fetch=lambda topic: listed) == 0
    out = capsys.readouterr().out
    assert "ALL KEYS REGISTERED" in out and out.count("[OK      ]") == 3

    forged = [*listed, {"v": 1, "type": "config", "kind": "key", "kid": "esp32-03", "alg": "ed25519",
                        "pubkey": "Zm9yZ2Vk", "site": "site3", "source": "simulated", "machines": [], "date": ""}]
    assert verify.main(args, list_fetch=lambda topic: forged) == 2
    assert verify.main(args, list_fetch=lambda topic: []) == 3


def test_mirror_list_fetcher_follows_pages(monkeypatch):
    pages = {
        "/api/v1/topics/0.0.42/messages?order=asc&limit=100": {
            "messages": [{"message": base64.b64encode(b'{"type":"config","kind":"key","kid":"a"}').decode(),
                          "sequence_number": 1, "consensus_timestamp": "1.0"},
                         {"message": base64.b64encode(b"not json").decode(), "sequence_number": 2}],
            "links": {"next": "/api/v1/topics/0.0.42/messages?order=asc&limit=100&sequencenumber=gt:2"}},
        "/api/v1/topics/0.0.42/messages?order=asc&limit=100&sequencenumber=gt:2": {
            "messages": [{"message": base64.b64encode(b'{"type":"batch"}').decode(), "sequence_number": 3}],
            "links": {"next": None}},
    }

    class R:
        status_code = 200

        def __init__(self, j):
            self.j = j

        def json(self):
            return self.j
    monkeypatch.setattr(verify.httpx, "get", lambda url, timeout: R(pages[url.replace("https://m.example", "")]))
    msgs = verify.mirror_list_fetcher("https://m.example")("0.0.42")
    assert [m.get("kid", m["type"]) for m in msgs] == ["a", "batch"] and msgs[0]["_seq"] == 1
