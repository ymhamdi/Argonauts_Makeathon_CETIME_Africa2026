"""Command line: python -m aas <command>   (from the repo root)

    validate   contract check (the gateway's own, argosec.siteconfig) + contract_hash
    demo5      demo 5: contract/site.example.json ACCEPTED (and its AAS built),
               contract/site.invalid.example.json (chiller needs 75 degC) REJECTED with the reason
    build      AAS (6+1 Types, one Instance per machine) as JSON, deterministic
    push       to an Eclipse BaSyx AAS server (REST; untested)
    certs      dev X.509 certificates for OPC UA SignAndEncrypt
    serve      read-only OPC UA server fed by the gateway's verified feed (NATS user aas)
    status     what a running OPC UA server shows (feed, proofs, settlements, live values)
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from . import aas_builder, basyx_push, certs
from . import contract as c

DEFAULT_OUT = "gateway/data/aas/aas.json"          # generated, not committed (gateway/data is gitignored)
DEFAULT_ENDPOINT = "opc.tcp://127.0.0.1:4840/argonauts"


def _checked(path: str | None) -> dict | None:
    dep = c.load(path)
    rep = c.validate(dep)
    if not rep.ok:
        print(rep.text())
        return None
    return dep


def cmd_validate(a) -> int:
    dep = c.load(a.config)
    rep = c.validate(dep)
    print(rep.text())
    print(f"contract_hash : {c.contract_hash(dep)}")
    return 0 if rep.ok else 1


def cmd_demo5(a) -> int:
    """Valid contract accepted (and its AAS built), the 75 degC chiller rejected with the reason."""
    ok = True
    for label, path, want in (("VALID", a.config or c.DEFAULT_SITE, True), ("INVALID", a.invalid, False)):
        rep = c.validate(c.load(path))
        print(f"--- {label} ({path})\n{rep.text()}")
        if rep.ok:
            store = aas_builder.build(c.load(path))
            print(f"  AAS: {aas_builder.summary(store)}")
        ok &= rep.ok == want
    print("DEMO 5 " + ("PASSED" if ok else "UNEXPECTED RESULT"))
    return 0 if ok else 1


def cmd_build(a) -> int:
    dep = _checked(a.config)
    if dep is None:
        return 1
    store = aas_builder.build(dep)
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    aas_builder.export_json(store, a.out)
    print(f"AAS written: {a.out}  {aas_builder.summary(store)}  contract {c.contract_hash(dep)[:16]}")
    return 0


def cmd_push(a) -> int:
    dep = _checked(a.config)
    if dep is None:
        return 1
    stats = basyx_push.push(aas_builder.build(dep), a.url, dry_run=a.dry_run)
    print(stats)
    return 0 if stats["failed"] == 0 else 1


def cmd_certs(a) -> int:
    print(f"dev certificates written to {certs.generate(a.dir)}")
    return 0


def cmd_serve(a) -> int:
    dep = _checked(a.config)
    if dep is None:
        return 1
    import logging
    from .nats_feed import NatsFeed, read_password
    from .opcua_server import run_server
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("asyncua").setLevel(logging.WARNING)
    feed = None
    if a.nats:
        pw = read_password("NATS_PASS_AAS", a.nats_env_file)     # read, never printed
        if not pw:
            import getpass
            pw = getpass.getpass(f"NATS password of '{a.nats_user}': ")
        feed = NatsFeed(dep, a.nats, a.nats_user, pw, a.nats_ca)
    print(f"OPC UA (read-only) on {a.endpoint}  secure={a.secure}  "
          f"source={'NATS ' + a.nats + ' (verified feed)' if feed else 'none (no live values)'}", flush=True)
    try:
        asyncio.run(run_server(dep, a.endpoint, a.secure, a.certs, feed=feed))
    except KeyboardInterrupt:
        pass
    return 0


def cmd_status(a) -> int:
    from .opcua_status import status
    try:
        report = asyncio.run(status(a.endpoint, a.timeout))
    except (OSError, asyncio.TimeoutError) as e:
        print(f"OPC UA server not reachable at {a.endpoint}: {type(e).__name__} {e}")
        return 2
    for line in report["lines"]:
        print(line)
    return 0 if report["ok"] else 1


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m aas", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name, fn, help_):
        sp = sub.add_parser(name, help=help_)
        sp.add_argument("--config", default=None, help=f"site.json (default {c.DEFAULT_SITE.name})")
        sp.set_defaults(fn=fn)
        return sp

    add("validate", cmd_validate, "contract check (gateway rules) + contract_hash")
    add("demo5", cmd_demo5, "valid contract accepted, the 75 degC chiller rejected with the reason").add_argument(
        "--invalid", default=str(c.INVALID_SITE))
    add("build", cmd_build, "AAS JSON (deterministic)").add_argument("--out", default=DEFAULT_OUT)
    sp = add("push", cmd_push, "push the AAS to BaSyx")
    sp.add_argument("--url", default="http://localhost:8081")
    sp.add_argument("--dry-run", action="store_true")
    add("certs", cmd_certs, "dev OPC UA certificates").add_argument("--dir", default="gateway/data/aas/certs")
    sp = add("serve", cmd_serve, "read-only OPC UA server")
    sp.add_argument("--endpoint", default=DEFAULT_ENDPOINT)
    sp.add_argument("--secure", action="store_true", help="Basic256Sha256 SignAndEncrypt")
    sp.add_argument("--certs", default="gateway/data/aas/certs")
    sp.add_argument("--nats", default=None, metavar="URL", help="gateway verified feed, e.g. tls://localhost:4222")
    sp.add_argument("--nats-user", default="aas")
    sp.add_argument("--nats-ca", default=None, help="NATS CA (infra/nats/certs/ca.pem)")
    sp.add_argument("--nats-env-file", default=None, help=".env holding NATS_PASS_AAS (else the environment)")
    sp = sub.add_parser("status", help="what a running OPC UA server shows")
    sp.add_argument("--endpoint", default=DEFAULT_ENDPOINT)
    sp.add_argument("--timeout", type=float, default=10.0)
    sp.set_defaults(fn=cmd_status)
    a = p.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
