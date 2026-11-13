"""Test doubles shared by the gateway tests: mocked Hedera + Neo4j, test device keys."""
from __future__ import annotations

import base64
import json
from pathlib import Path

from nacl.signing import SigningKey

from argogw.anchor import AnchorResult
from argosec.envelope import make_body, sign_envelope
from argosec.siteconfig import CONTRACT_DIR, load_site, machine_index

T0 = 1763028000.0  # aligned to 15 min and 1 min
DEP = load_site(CONTRACT_DIR / "site.example.json")
MACHINES = machine_index(DEP)
KIDS = ("esp32-01", "esp32-02", "esp32-03")


class FakeAnchor:
    """Mock Hedera: fails the first `fail` submits, then records messages."""

    def __init__(self, fail: int = 0, topic: str = "0.0.4242"):
        self.fail = fail
        self.topic = topic
        self.messages: list[bytes] = []
        self.calls = 0

    def submit(self, message: bytes) -> AnchorResult:
        self.calls += 1
        if self.fail > 0:
            self.fail -= 1
            raise ConnectionError("hedera unreachable (mock)")
        self.messages.append(message)
        seq = len(self.messages)
        return AnchorResult(self.topic, seq, f"0.0.1001@{1763028000 + seq}.000000000")

    def by_seq(self, seq: int) -> dict:
        return json.loads(self.messages[seq - 1])


class FakeGraph:
    """Mock Neo4j: `down=True` raises like an unreachable server."""

    def __init__(self, down: bool = False):
        self.down = down
        self.batches: dict[str, dict] = {}
        self.anchors: dict[str, dict] = {}
        self.configs: dict[str, dict] = {}
        self.settlements: dict[str, dict] = {}
        self.keys: dict[str, dict] = {}
        self.sites = 0

    def _check(self):
        if self.down:
            raise ConnectionError("neo4j unreachable (mock)")

    def write_site(self, site):
        self._check(); self.sites += 1

    def write_batch(self, batch, records):
        self._check(); self.batches[batch["batch_id"]] = {"batch": batch, "records": records}

    def write_anchor(self, batch_id, topic, seq, tx_id, network):
        self._check(); self.anchors[batch_id] = {"topic": topic, "seq": seq, "tx": tx_id}

    def write_config(self, cfg):
        self._check(); self.configs[cfg["hash"]] = dict(cfg)

    def write_key(self, entry, h, anchor):
        self._check(); self.keys[entry["kid"]] = {"entry": entry, "hash": h, "anchor": anchor}

    def write_settlement(self, s):
        self._check(); self.settlements[s["id"]] = dict(s)


class Devices:
    def __init__(self, tmp: Path):
        self.keys = {kid: SigningKey.generate() for kid in KIDS}
        self.path = tmp / "devices.json"
        self.path.write_text(json.dumps({"version": 1, "devices": {
            kid: {"alg": "ed25519", "pubkey": base64.b64encode(bytes(k.verify_key)).decode(),
                  "created": "2026-11-13T09:00:00+00:00", "revoked": False}
            for kid, k in self.keys.items()}}))
        self.seq = {kid: 0 for kid in self.keys}

    def env(self, kid: str, machine: str, ts: float, values=None, seq: int | None = None, key=None,
            source: str | None = None) -> bytes:
        """Signed envelope; `source` defaults to the source of the machine's site."""
        if seq is None:
            self.seq[kid] += 1
            seq = self.seq[kid]
        if source is None:
            source = MACHINES.get(machine, {}).get("source", "measured")
        body = make_body(kid, machine, seq, int(ts * 1000), {} if values is None else values, source)
        return sign_envelope(body, kid, key or self.keys[kid])



def tsubj(machine: str, kind: str = "telemetry", site: str | None = None) -> str:
    """argonauts.<site of machine>.<machine>.<kind> (override `site` to test mismatches)."""
    return f"argonauts.{site or MACHINES[machine]['site']}.{machine}.{kind}"
