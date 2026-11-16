"""Ligne de commande : python -m argonauts_aas <commande>"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from . import aas_builder, basyx_push, certs, contract_v3, validator

DEFAULT_SITE = "contract/site.json"                 # contrat v3 (Mayssam, mayssam/multi-node)
LEGACY_SITE = "contract/legacy/site.v1.json"        # ancien format : dashboard/editeur/add pas encore migres


def _load(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _check_v3(cfg: dict) -> bool:
    rep = contract_v3.validate(cfg)
    if not rep.ok:
        print(rep.text())
    return rep.ok


def cmd_validate(a) -> int:
    rep = contract_v3.validate(_load(a.config))
    print(rep.text())
    print(f"contract_hash : {contract_v3.contract_hash(_load(a.config))}")
    return 0 if rep.ok else 1


def cmd_demo5(a) -> int:
    """Demo 5 sur le contrat v3 : site.json accepte, chiller qui exige 75 degC sur pipe_12 rejete."""
    for label, path in (("VALIDE", a.config), ("INVALIDE", "examples/v3/site.invalid.example.json")):
        print(f"--- {label} ({path})\n{contract_v3.validate(_load(path)).text()}")
    return 0


def cmd_add(a) -> int:
    """Ajoute des machines/liens (JSON) a site.json SEULEMENT si la config reste valide."""
    base = _load(a.config)
    merged = validator.merge(base, _load(a.patch))
    rep = validator.validate(merged)
    print(rep.text())
    if rep.ok and not a.dry_run:
        Path(a.config).write_text(json.dumps(merged, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"ecrit : {a.config}")
    return 0 if rep.ok else 1


def cmd_build(a) -> int:
    cfg = _load(a.config)
    if not _check_v3(cfg):
        return 1
    store = aas_builder.build(cfg)
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    aas_builder.export_json(store, a.out)
    print(f"AAS exporte : {a.out}  {aas_builder.summary(store)}")
    return 0


def cmd_push(a) -> int:
    cfg = _load(a.config)
    if not _check_v3(cfg):
        return 1
    stats = basyx_push.push(aas_builder.build(cfg), a.url, dry_run=a.dry_run)
    print(stats)
    return 0 if stats["failed"] == 0 else 1


def cmd_certs(a) -> int:
    print(f"certificats de dev ecrits dans {certs.generate(a.dir)}")
    return 0


def cmd_serve(a) -> int:
    cfg = _load(a.config)
    if not _check_v3(cfg):
        return 1
    import logging
    from .opcua_server import run_server
    from .nats_feed import NatsFeed, read_password
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("asyncua").setLevel(logging.WARNING)
    feed = None
    if a.nats:
        pw = read_password("NATS_PASS_AAS", a.nats_env_file)
        if not pw:
            import getpass
            pw = getpass.getpass(f"mot de passe NATS de '{a.nats_user}' : ")
        feed = NatsFeed(cfg, a.nats, a.nats_user, pw, a.nats_ca)
    print(f"OPC UA (lecture seule) sur {a.endpoint}  secure={a.secure}  "
          f"source={'NATS ' + a.nats + ' (flux verifie)' if feed else 'aucune (pas de donnees live)'}  Ctrl+C pour arreter")
    try:
        asyncio.run(run_server(cfg, a.endpoint, a.secure, a.certs, feed=feed))
    except KeyboardInterrupt:
        pass
    return 0


def cmd_dashboard(a) -> int:
    cfg = _load(a.config)
    rep = validator.validate(cfg)
    if not rep.ok:
        print(rep.text())
        return 1
    from .api import serve
    serve(a.config, a.host, a.port, a.opcua)
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="argonauts_aas")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name, fn, help_):
        sp = sub.add_parser(name, help=help_)
        sp.add_argument("--config", default=DEFAULT_SITE)
        sp.set_defaults(fn=fn)
        return sp

    add("validate", cmd_validate, "valide site.json v3 (types, unites, regles, liens, tuyaux) + contract_hash")
    add("demo5", cmd_demo5, "joue la demo 5 (v3) : config valide acceptee, chiller a 75 degC rejete")
    sp = add("add", cmd_add, "[ancien format v1] ajoute un patch JSON si valide")
    sp.set_defaults(config=LEGACY_SITE)
    sp.add_argument("patch")
    sp.add_argument("--dry-run", action="store_true")
    sp = add("build", cmd_build, "genere les AAS (JSON)")
    sp.add_argument("--out", default="out/aas.json")
    sp = add("push", cmd_push, "envoie les AAS vers BaSyx")
    sp.add_argument("--url", default="http://localhost:8081")
    sp.add_argument("--dry-run", action="store_true")
    sp = add("certs", cmd_certs, "genere des certificats OPC UA de dev")
    sp.add_argument("--dir", default="certs")
    sp = add("serve", cmd_serve, "lance le serveur OPC UA lecture seule")
    sp.add_argument("--endpoint", default="opc.tcp://0.0.0.0:4840/argonauts")
    sp.add_argument("--secure", action="store_true", help="Basic256Sha256 SignAndEncrypt")
    sp.add_argument("--certs", default="certs")
    sp.add_argument("--nats", default=None, metavar="URL",
                    help="flux verifie de la gateway, ex. tls://localhost:4222 (sans : pas de donnees live)")
    sp.add_argument("--nats-user", default="aas")
    sp.add_argument("--nats-ca", default=None, help="CA du NATS (infra/nats/certs/ca.pem du repo de Mayssam)")
    sp.add_argument("--nats-env-file", default=None,
                    help="fichier .env contenant NATS_PASS_AAS (sinon variable d'environnement, sinon demande)")

    sp = add("dashboard", cmd_dashboard, "[ancien format v1] dashboard web + editeur sur http://host:port/")
    sp.set_defaults(config=LEGACY_SITE)
    sp.add_argument("--host", default="127.0.0.1")
    sp.add_argument("--port", type=int, default=8080)
    sp.add_argument("--opcua", default="opc.tcp://127.0.0.1:4841/argonauts-v1",
                    help="endpoint du serveur OPC UA embarque (ancien format ; 4840 reste au serveur v3)")

    a = p.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
