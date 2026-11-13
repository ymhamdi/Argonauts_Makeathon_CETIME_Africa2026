"""Device key registry: "who guarantees the public key?"

At commissioning (and after every key change) each device's public key, kid, site and
machine binding are published on the Hedera topic as a `type: "config", kind: "key"`
message. Anyone can later check that security/devices.json still holds the keys that
were registered, and when.

    {"v":1,"type":"config","kind":"key","kid":"esp32-01","alg":"ed25519","pubkey":"<b64>",
     "site":"site1","source":"measured","machines":["heater_1",...],"date":"<created, ISO>"}
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Iterable

from .canonical import canonical_json
from .siteconfig import device_machines, device_site, site_index


def registry_entries(devices_path: str | Path, dep: dict[str, Any]) -> list[dict[str, Any]]:
    """One entry per active (not revoked) device that signs for machines in `dep`."""
    devices = json.loads(Path(devices_path).read_text(encoding="utf-8")).get("devices", {})
    sites = site_index(dep)
    machines = device_machines(dep)
    kid_site = device_site(dep)
    out = []
    for kid in sorted(devices):
        d = devices[kid]
        if d.get("revoked") or kid not in kid_site:
            continue
        sid = kid_site[kid]
        out.append({
            "v": 1, "type": "config", "kind": "key", "kid": kid, "alg": d.get("alg", "ed25519"),
            "pubkey": d["pubkey"], "site": sid, "source": sites[sid]["source"],
            "machines": machines[kid], "date": d.get("created", ""),
        })
    return out


def entry_bytes(entry: dict[str, Any]) -> bytes:
    """The exact Hedera message (canonical JSON)."""
    return canonical_json(entry)


def entry_hash(entry: dict[str, Any]) -> str:
    return hashlib.sha256(entry_bytes(entry)).hexdigest()


def check_registry(entries: Iterable[dict[str, Any]], messages: Iterable[dict[str, Any]]) -> dict[str, str]:
    """Compare the expected entries (from devices.json + site.json) with the key messages
    found on the topic (in consensus order; the latest one per kid wins).

    Returns kid -> "registered" | "not_registered" | "mismatch: <what differs>"."""
    latest: dict[str, dict] = {}
    for m in messages:
        if m.get("type") == "config" and m.get("kind") == "key" and isinstance(m.get("kid"), str):
            latest[m["kid"]] = m
    out = {}
    for e in entries:
        m = latest.get(e["kid"])
        if m is None:
            out[e["kid"]] = "not_registered"
            continue
        diff = [k for k in ("pubkey", "alg", "site", "source", "machines")
                if m.get(k) != e[k]]
        out[e["kid"]] = "registered" if not diff else "mismatch: " + ", ".join(diff)
    return out
