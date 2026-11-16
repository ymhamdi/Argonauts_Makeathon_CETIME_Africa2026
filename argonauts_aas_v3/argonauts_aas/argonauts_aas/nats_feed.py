"""Abonne NATS au flux VERIFIE de la gateway (user `aas`, lecture seule) -> AddressSpace.dispatch.

Sujets (docs/aas-feed.md), site par site (pas de wildcard entre sites, refuse par NATS) :
  argonauts.<site>.*.verified     valeurs live, deja verifiees (signature, machine, source, unites, rejeu)
  argonauts.<site>.*.record       resume de periode (avg/min/max, kWh, feuille Merkle)
  argonauts.<site>.proof.status   etat de preuve (batch : racine Merkle + transaction Hedera)
  argonauts.<site>.settlement     (sites mesures) / settlement_sim (site simule)
Jamais les sujets bruts *.telemetry.

Mot de passe : jamais dans git ni dans le code. Variable d'environnement NATS_PASS_AAS, ou
--nats-env-file vers le infra/.env du laptop de demo (lu, jamais affiche).
"""
from __future__ import annotations

import asyncio
import logging
import os
import ssl
from pathlib import Path

log = logging.getLogger("argonauts_aas.nats")


def subjects(dep: dict) -> list[str]:
    out = []
    for s in dep["sites"]:
        sid = s["id"]
        settle = "settlement" if s.get("source") == "measured" else "settlement_sim"
        out += [f"argonauts.{sid}.*.verified", f"argonauts.{sid}.*.record",
                f"argonauts.{sid}.proof.status", f"argonauts.{sid}.{settle}"]
    return out


def read_password(env_var: str = "NATS_PASS_AAS", env_file: str | None = None) -> str:
    if os.environ.get(env_var):
        return os.environ[env_var]
    if env_file:
        for line in Path(env_file).read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line.startswith(env_var + "="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


class NatsFeed:
    def __init__(self, dep: dict, url: str, user: str = "aas", password: str = "", ca: str | None = None):
        self.dep, self.url, self.user, self._password, self.ca = dep, url, user, password, ca
        self.label = f"nats {url} user={user} (verified)"

    def _tls(self):
        if not self.url.startswith("tls://"):
            return None
        ctx = ssl.create_default_context(cafile=self.ca) if self.ca else ssl.create_default_context()
        return ctx

    async def run(self, space, stop: asyncio.Event) -> None:
        import nats  # nats-py

        async def on_disc():
            log.warning("NATS deconnecte")
            await space._set("contract", "FeedConnected", False)

        async def on_reconn():
            log.info("NATS reconnecte")
            await space._set("contract", "FeedConnected", True)

        async def on_err(e):
            log.warning("NATS : %s", e)

        nc = await nats.connect(self.url, user=self.user, password=self._password, tls=self._tls(),
                                name="argonauts-aas-opcua", max_reconnect_attempts=-1, reconnect_time_wait=2,
                                disconnected_cb=on_disc, reconnected_cb=on_reconn, error_cb=on_err)
        await space._set("contract", "FeedConnected", True)

        async def cb(m):
            await space.dispatch(m.subject, m.data)

        subs = [await nc.subscribe(s, cb=cb) for s in subjects(self.dep)]
        log.info("abonne a %d sujets (%s)", len(subs), ", ".join(subjects(self.dep)))
        try:
            await stop.wait()
        finally:
            await nc.drain()
