"""Signed envelope v1.

{"v":1,"kid":"esp32-01","body":"<JSON string>","sig":"<b64 Ed25519 over UTF-8(body)>"}

The signature covers the exact body bytes; body is parsed only after it verifies.
"""
from __future__ import annotations

import base64
import binascii
import json
import math
from dataclasses import dataclass
from typing import Any

from nacl.exceptions import BadSignatureError
from nacl.signing import SigningKey

from .keys import Keyring

MAX_ENVELOPE_BYTES = 4096
BODY_FIELDS = ("device", "machine", "seq", "ts", "source", "values")
SOURCES = ("measured", "simulated")
MAX_STRING_VALUE = 32      # heartbeat {"mode": "local_fallback"}; telemetry values are never strings


class EnvelopeError(Exception):
    """Rejected envelope. `reason` is one of the codes in contract/README.md."""

    def __init__(self, reason: str, detail: str = "", kid: str | None = None):
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail
        self.kid = kid


@dataclass(frozen=True)
class Verified:
    kid: str
    body_str: str          # exact signed text - store this, never a re-serialisation
    sig_b64: str
    body: dict[str, Any]

    @property
    def machine(self) -> str:
        return self.body["machine"]

    @property
    def seq(self) -> int:
        return self.body["seq"]

    @property
    def ts(self) -> int:
        return self.body["ts"]

    @property
    def source(self) -> str:
        return self.body["source"]

    @property
    def values(self) -> dict[str, Any]:
        return self.body["values"]


def make_body(device: str, machine: str, seq: int, ts_ms: int, values: dict[str, Any],
              source: str = "measured") -> str:
    """Body text in the same key order as the ESP32 sign_packet():
    {"device","machine","seq","ts","source","values"}."""
    return json.dumps(
        {"device": device, "machine": machine, "seq": seq, "ts": ts_ms, "source": source, "values": values},
        separators=(",", ":"),
    )


def sign_envelope(body: str, kid: str, key: SigningKey) -> bytes:
    sig = key.sign(body.encode("utf-8")).signature
    env = {"v": 1, "kid": kid, "body": body, "sig": base64.b64encode(sig).decode("ascii")}
    return json.dumps(env, separators=(",", ":")).encode("utf-8")


def _is_int(x: Any) -> bool:
    return isinstance(x, int) and not isinstance(x, bool)


def verify_envelope(raw: bytes | str, keyring: Keyring) -> Verified:
    """Stateless checks only (format, key, signature, body shape, kid == device).

    Replay / subject / machine-binding checks are stateful and live in the gateway.
    """
    if isinstance(raw, str):
        raw = raw.encode("utf-8")
    if len(raw) > MAX_ENVELOPE_BYTES:
        raise EnvelopeError("malformed", "envelope too large")
    try:
        env = json.loads(raw)
    except (ValueError, UnicodeDecodeError) as e:
        raise EnvelopeError("malformed", f"not JSON ({e.__class__.__name__})") from None
    if not isinstance(env, dict) or env.get("v") != 1:
        raise EnvelopeError("malformed", "not a v1 envelope")
    kid, body, sig = env.get("kid"), env.get("body"), env.get("sig")
    if not (isinstance(kid, str) and isinstance(body, str) and isinstance(sig, str)):
        raise EnvelopeError("malformed", "kid/body/sig must be strings")

    vk = keyring.get(kid)
    if vk is None:
        raise EnvelopeError("unknown_kid", kid=kid)
    try:
        sig_bytes = base64.b64decode(sig, validate=True)
    except (binascii.Error, ValueError):
        raise EnvelopeError("bad_sig", "sig is not base64", kid=kid) from None
    if len(sig_bytes) != 64:
        raise EnvelopeError("bad_sig", "sig must be 64 bytes", kid=kid)
    try:
        vk.verify(body.encode("utf-8"), sig_bytes)
    except BadSignatureError:
        raise EnvelopeError("bad_sig", kid=kid) from None

    # Signature is valid: now (and only now) parse the body.
    try:
        b = json.loads(body)
    except ValueError:
        raise EnvelopeError("malformed", "body is not JSON", kid=kid) from None
    if not isinstance(b, dict) or any(f not in b for f in BODY_FIELDS):
        raise EnvelopeError("malformed", "body missing fields", kid=kid)
    if not (isinstance(b["device"], str) and isinstance(b["machine"], str)
            and _is_int(b["seq"]) and b["seq"] >= 1 and _is_int(b["ts"])
            and isinstance(b["values"], dict)):
        raise EnvelopeError("malformed", "body field types", kid=kid)
    if b["source"] not in SOURCES:
        raise EnvelopeError("malformed", "source must be 'measured' or 'simulated'", kid=kid)
    for k, v in b["values"].items():
        if isinstance(v, str):
            if len(v) > MAX_STRING_VALUE:
                raise EnvelopeError("malformed", f"value {k!r} longer than {MAX_STRING_VALUE} characters", kid=kid)
        elif v is not None and not isinstance(v, bool) and (not isinstance(v, (int, float))
                                                            or not math.isfinite(v)):
            raise EnvelopeError("malformed", f"value {k!r} not a finite number, bool, short string or null",
                                kid=kid)
    if b["device"] != kid:
        raise EnvelopeError("kid_mismatch", f"kid={kid} body.device={b['device']}", kid=kid)
    return Verified(kid=kid, body_str=body, sig_b64=sig, body=b)
