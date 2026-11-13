"""Test doubles shared by the gateway tests: mocked Hedera + Neo4j, test device keys."""
from __future__ import annotations

import base64
import json
from pathlib import Path

from nacl.signing import SigningKey

from argogw.anchor import AnchorResult
from argosec.envelope import make_body, sign_envelope

T0 = 1763028000.0  # aligned to 15 min and 1 min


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


class Devices:
    def __init__(self, tmp: Path):
        self.keys = {kid: SigningKey.generate() for kid in ("esp32-01", "esp32-02")}
        self.path = tmp / "devices.json"
        self.path.write_text(json.dumps({"version": 1, "devices": {
            kid: {"alg": "ed25519", "pubkey": base64.b64encode(bytes(k.verify_key)).decode()}
            for kid, k in self.keys.items()}}))
        self.seq = {kid: 0 for kid in self.keys}

    def env(self, kid: str, machine: str, ts: float, values=None, seq: int | None = None, key=None) -> bytes:
        if seq is None:
            self.seq[kid] += 1
            seq = self.seq[kid]
        body = make_body(kid, machine, seq, int(ts * 1000), {} if values is None else values)
        return sign_envelope(body, kid, key or self.keys[kid])



def tsubj(machine: str, kind: str = "telemetry") -> str:
    return f"argonauts.site1.{machine}.{kind}"
