#!/usr/bin/env python3
"""Config check: validate the deployment file (site.json v4: machine types with units, sites, pipes, twin), hash it,
anchor the hash on Hedera, write a Config node.

    python -m argogw.config_check                                   # SITE_JSON from infra/.env
    python -m argogw.config_check contract/site.invalid.example.json       # Demo 5: FAILS (75 degC)
    python -m argogw.config_check contract/site.invalid-pipe.example.json  # FAILS (pipe carrier)
    python -m argogw.config_check contract/site.invalid-units.example.json # FAILS (parameter unit)
    python -m argogw.config_check --no-anchor contract/site.example.json

Exit code 0 = valid (anchoring queued/done), 1 = invalid (nothing anchored).
If Hedera or Neo4j is unreachable the work stays in the gateway outbox and is
retried by the running gateway.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

from argosec.envfile import repo_path
from argosec.keys import Keyring
from argosec.siteconfig import load_site, site_hash, validate_site

from .config import Settings
from .store import Store


def check(site_path: Path, devices_path: Path) -> tuple[dict[str, Any] | None, list[str], str | None]:
    try:
        site = load_site(site_path)
    except (OSError, ValueError) as e:
        return None, [f"cannot read {site_path}: {e}"], None
    kids = Keyring.from_devices_json(devices_path).keys.keys() if devices_path.exists() else None
    errors = validate_site(site, known_kids=kids)
    return site, errors, (site_hash(site) if isinstance(site, dict) else None)


def register(store: Store, site: dict, path: Path, h: str) -> None:
    with store.tx():
        store.upsert_config(hash=h, site=site["deployment"], path=path, valid=True)
        store.enqueue("neo4j_site", site["deployment"])
        store.enqueue("neo4j_config", h)
        store.enqueue("hedera_config", h)


def main(argv=None, *, settings: Settings | None = None, worker_factory=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("site", nargs="?", help="site.json (default SITE_JSON from infra/.env)")
    ap.add_argument("--no-anchor", action="store_true", help="validate + hash only")
    a = ap.parse_args(argv)
    s = settings or Settings.from_env()
    path = repo_path(a.site) if a.site else s.site_path

    site, errors, h = check(path, s.devices_path)
    print(f"site file : {path}")
    if errors:
        print("result    : INVALID")
        for e in errors:
            print(f"  x {e}")
        print("nothing anchored")
        return 1
    print("result    : VALID")
    print(f"sha256    : {h}")
    if a.no_anchor:
        return 0

    store = Store(s.db_path)
    register(store, site, path, h)
    worker = (worker_factory or _default_worker)(store, site, s)
    worker.run_due()
    worker.run_due()  # second pass: Config node again, now with its HederaReceipt
    c = store.config(h)
    if c["state"] == "anchored":
        print(f"hedera    : topic {c['hedera_topic']} seq {c['hedera_seq']} tx {c['hedera_tx']}")
    else:
        err = store.db.execute("SELECT last_error FROM outbox WHERE kind='hedera_config' AND ref=?",
                               (h,)).fetchone()
        print(f"hedera    : queued in outbox, will retry ({err[0] if err and err[0] else 'pending'})")
    return 0


def _default_worker(store: Store, site: dict, s: Settings):
    from .service import build_backends
    from .outbox import OutboxWorker

    anchor, graph = build_backends(s)
    return OutboxWorker(store, anchor, graph, site, s.hedera_network)


if __name__ == "__main__":
    sys.exit(main())
