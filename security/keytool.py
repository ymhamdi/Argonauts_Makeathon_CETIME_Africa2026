#!/usr/bin/env python3
"""Ed25519 device key tool.

  python keytool.py gen esp32-01          # new key: keys/esp32-01.key + pubkey in devices.json
  python keytool.py gen esp32-01 --rotate # replace an existing key (old pubkey dropped)
  python keytool.py list
  python keytool.py nvs esp32-01          # keys/esp32-01.nvs.csv for nvs_partition_gen.py (kid, source, seed)
  python keytool.py revoke esp32-01       # gateway rejects this kid from now on

Private keys never leave security/keys/ (gitignored) and are never printed.
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import os
import sys
from pathlib import Path

from nacl.signing import SigningKey

sys.path.insert(0, str(Path(__file__).resolve().parent))
from argosec.keys import (  # noqa: E402
    DEFAULT_DEVICES, DEFAULT_KEYS_DIR, check_kid, load_signing_key, private_key_path,
    write_private_key,
)
from argosec.envfile import load_env, repo_path  # noqa: E402
from argosec.siteconfig import device_site, load_site, site_index  # noqa: E402


def _load(devices: Path) -> dict:
    if devices.exists():
        return json.loads(devices.read_text(encoding="utf-8"))
    return {"version": 1, "devices": {}}


def _save(devices: Path, data: dict) -> None:
    data["devices"] = dict(sorted(data["devices"].items()))
    tmp = devices.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8", newline="\n")
    os.replace(tmp, devices)


def cmd_gen(a) -> int:
    kid = check_kid(a.kid)
    kpath = private_key_path(kid, a.keys_dir)
    data = _load(a.devices)
    if (kpath.exists() or kid in data["devices"]) and not a.rotate:
        print(f"error: {kid} already exists (use --rotate to replace it)", file=sys.stderr)
        return 1
    if kpath.exists():
        kpath.unlink()
    sk = SigningKey.generate()
    write_private_key(kpath, bytes(sk))
    pub = base64.b64encode(bytes(sk.verify_key)).decode()
    data["devices"][kid] = {
        "alg": "ed25519",
        "pubkey": pub,
        "created": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat(),
        "revoked": False,
    }
    _save(a.devices, data)
    print(f"{kid}: public key {pub}")
    print(f"private key written to {kpath} (gitignored, keep it off the repo)")
    return 0


def cmd_list(a) -> int:
    data = _load(a.devices)
    for kid, d in data["devices"].items():
        has_priv = private_key_path(kid, a.keys_dir).exists()
        state = "REVOKED" if d.get("revoked") else "active"
        print(f"{kid:12} {state:8} {d['pubkey']}  private-key-here={'yes' if has_priv else 'no'}")
    return 0


def cmd_nvs(a) -> int:
    """CSV for ESP-IDF nvs_partition_gen.py (namespace 'argonauts')."""
    kid = check_kid(a.kid)
    dep = load_site(a.site)
    sid = device_site(dep).get(kid)
    if sid is None:
        print(f"error: {kid} signs for no machine in {a.site}", file=sys.stderr)
        return 1
    source = site_index(dep)[sid]["source"]
    sk = load_signing_key(kid, a.keys_dir)
    out = Path(a.keys_dir) / f"{kid}.nvs.csv"
    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", newline="\n") as f:
        f.write("key,type,encoding,value\n")
        f.write("argonauts,namespace,,\n")
        f.write(f"kid,data,string,{kid}\n")
        f.write(f"source,data,string,{source}\n")
        f.write(f"seed,data,hex2bin,{bytes(sk).hex()}\n")
    print(f"NVS CSV written to {out} ({kid}: {sid}, source={source}; contains the private seed - "
          "gitignored, delete after flashing)")
    print("flash: see firmware/esp32/sign_packet/README.md, section 'Provisioning'")
    return 0


def cmd_revoke(a) -> int:
    kid = check_kid(a.kid)
    data = _load(a.devices)
    if kid not in data["devices"]:
        print(f"error: unknown kid {kid}", file=sys.stderr)
        return 1
    data["devices"][kid]["revoked"] = True
    _save(a.devices, data)
    print(f"{kid} revoked (restart the gateway to apply)")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--devices", type=Path, default=DEFAULT_DEVICES)
    p.add_argument("--keys-dir", type=Path, default=DEFAULT_KEYS_DIR)
    sub = p.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("gen"); g.add_argument("kid"); g.add_argument("--rotate", action="store_true")
    g.set_defaults(fn=cmd_gen)
    sub.add_parser("list").set_defaults(fn=cmd_list)
    n = sub.add_parser("nvs"); n.add_argument("kid"); n.set_defaults(fn=cmd_nvs)
    n.add_argument("--site", type=Path, default=None, help="deployment file (default SITE_JSON from infra/.env)")
    r = sub.add_parser("revoke"); r.add_argument("kid"); r.set_defaults(fn=cmd_revoke)
    a = p.parse_args(argv)
    if getattr(a, "site", "unset") is None:
        a.site = repo_path(load_env().get("SITE_JSON") or "contract/site.example.json")
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
