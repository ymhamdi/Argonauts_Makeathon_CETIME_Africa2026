"""Device key storage.

* Public keys:  security/devices.json  (committed)
    {"version": 1, "devices": {"esp32-01": {"alg": "ed25519", "pubkey": "<b64 32B>",
                                           "created": "...", "revoked": false}}}
* Private keys: security/keys/<kid>.key (gitignored) - base64 of the 32-byte seed.
"""
from __future__ import annotations

import base64
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

from nacl.signing import SigningKey, VerifyKey

SECURITY_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DEVICES = SECURITY_DIR / "devices.json"
DEFAULT_KEYS_DIR = SECURITY_DIR / "keys"
KID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")


def check_kid(kid: str) -> str:
    if not KID_RE.match(kid):
        raise ValueError(f"invalid kid {kid!r} (lowercase letters, digits, '-', max 32)")
    return kid


@dataclass(frozen=True)
class Keyring:
    """kid -> VerifyKey, revoked keys excluded."""

    keys: dict[str, VerifyKey]

    def get(self, kid: str) -> VerifyKey | None:
        return self.keys.get(kid)

    def __contains__(self, kid: str) -> bool:
        return kid in self.keys

    @classmethod
    def from_devices_json(cls, path: str | os.PathLike = DEFAULT_DEVICES) -> "Keyring":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        keys = {}
        for kid, d in data.get("devices", {}).items():
            if d.get("revoked"):
                continue
            if d.get("alg", "ed25519") != "ed25519":
                raise ValueError(f"{kid}: unsupported alg {d.get('alg')}")
            raw = base64.b64decode(d["pubkey"], validate=True)
            if len(raw) != 32:
                raise ValueError(f"{kid}: pubkey must be 32 bytes")
            keys[check_kid(kid)] = VerifyKey(raw)
        return cls(keys)


def private_key_path(kid: str, keys_dir: str | os.PathLike = DEFAULT_KEYS_DIR) -> Path:
    return Path(keys_dir) / f"{check_kid(kid)}.key"


def load_signing_key(kid: str, keys_dir: str | os.PathLike = DEFAULT_KEYS_DIR) -> SigningKey:
    seed = base64.b64decode(private_key_path(kid, keys_dir).read_text().strip(), validate=True)
    if len(seed) != 32:
        raise ValueError("private key file must hold a 32-byte seed")
    return SigningKey(seed)


def write_private_key(path: Path, seed: bytes) -> None:
    """Create the key file readable by the owner only (best effort on Windows)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    fd = os.open(path, flags, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(base64.b64encode(seed).decode() + "\n")
