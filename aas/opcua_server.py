"""Serveur OPC UA (asyncua) en LECTURE SEULE pour le contrat v4, alimente par le flux VERIFIE de la gateway.
Author: Ons Sassi (nouvelle-version); integrated in aas/ for contract v4.

Chemin : ESP32 -> NATS -> gateway (signature, machine, source, unites, horloge, rejeu) -> *.verified
         -> ce serveur (mapping AAS) -> UAExpert.  Jamais les sujets bruts *.telemetry.

Espace d'adresses (ns = urn:argonauts:opcua) :
  Objects/Argonauts/
    Contract/            Version, Deployment, ContractHash, HederaTopic, HederaTopicUrl, Feed, FeedConnected, LastMessageAt
    <site>/              Name, Source, Simulated
      Proof/             LatestRoot, LatestBatch, BatchState, HederaSeq, HederaTx, UpdatedAt   (proof.status, kind batch;
                         "n/a (simulated)" on the twin site: simulated data is never batched)
      <machine>/         Type, Variant, Device, Simulated, TwinOf, Online
        TechnicalData/   parametres de site.json (EngineeringUnits + source / estimated_by)
        Telemetry/       variables du type : SourceTimestamp = ts du board, ServerTimestamp = verified.at
        Provenance/      Kid, Seq, ContractHash, ContractHashMatches, GatewayVersion, VerifiedAt, Source, HederaTopic,
                         LatestRoot, BelowRange (verified.below_range; such a value is Uncertain)
        Record/          derniere periode : Batch, PeriodStart, PeriodEnd, N, SeqFirst, SeqLast, Leaf, kWh_<var>
    Pipes/<pipe>/        From, To, Carrier, Kind, Virtual, ExpectedLossPct, LossTolerancePct
      Settlement/        Id, Status, Unmetered, BelowRangeSent, BelowRangeReceived, LossPct, ESentKWh,
                         EReceivedKWh, TolerancePct, PeriodStart, Reason, State   (settlement v2)

Every node has a valid value from the start: before its first message a node carries a
placeholder value with status BadWaitingForInitialData (never BadInternalError).

Aucune variable n'est inscriptible. Pas d'OPC UA sur le MCU : ce serveur tourne sur le laptop.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path

from asyncua import Server, ua

from . import contract as c3
from .certs import SERVER_URI

NS_URI = "urn:argonauts:opcua"
ONLINE_TIMEOUT_S = 15.0   # comme la gateway (heartbeat_timeout_s)
log = logging.getLogger("aas.opcua")

# unite du contrat -> (code UNECE Rec 20, affichage)
UNECE = {
    "degC": ("CEL", "°C"), "W": ("WTT", "W"), "L/min": ("L2", "L/min"), "m3": ("MTQ", "m³"),
    "W/K": ("D52", "W/K"), "ratio": ("C62", "1"), "J/(kg*K)": ("B11", "J/(kg·K)"), "kg/L": ("B35", "kg/L"),
    "%": ("P1", "%"), "kWh": ("KWH", "kWh"), "m/s2": ("MSK", "m/s²"), "V": ("VLT", "V"),
}
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)   # placeholder of a DateTime that has no value yet
NA_SIM = "n/a (simulated)"                         # twin site: no batches, no Hedera proof


def eu_information(unit: str) -> ua.EUInformation | None:
    if unit not in UNECE:
        return None
    code, disp = UNECE[unit]
    uid = 0
    for ch in code:
        uid = (uid << 8) | ord(ch)
    return ua.EUInformation(NamespaceUri="http://www.opcfoundation.org/UA/units/un/cefact", UnitId=uid,
                            DisplayName=ua.LocalizedText(disp), Description=ua.LocalizedText(unit))


def _ms(ts_ms) -> datetime | None:
    return datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc) if isinstance(ts_ms, (int, float)) else None


VT = {bool: ua.VariantType.Boolean, float: ua.VariantType.Double, int: ua.VariantType.Int64,
      str: ua.VariantType.String, datetime: ua.VariantType.DateTime}


class AddressSpace:
    """Construit l'arbre OPC UA et applique les messages NATS verifies (methode dispatch)."""

    def __init__(self, server: Server, dep: dict):
        self.server, self.dep = server, dep
        self.hash = c3.contract_hash(dep)
        self.machines = c3.machine_index(dep)
        self.sites = {s["id"]: s for s in dep["sites"]}
        self.vars: dict[str, dict[str, object]] = {}      # cle -> {nom: node}
        self.var_unit: dict[tuple[str, str], str] = {}
        self.shared_to: dict[tuple[str, str], list[tuple[str, str]]] = {}   # (meter, flow) -> [(pump_1, flow_rate)]
        self.last_seen: dict[str, float] = {}
        self.stats = {"verified": 0, "record": 0, "proof": 0, "settlement": 0, "ignored": 0}

    # --- construction -------------------------------------------------------------------------------
    async def _var(self, parent, name, value, vtype, desc=None, unit=None):
        var = await parent.add_variable(self.idx, name, value, varianttype=vtype)
        for attr in (ua.AttributeIds.AccessLevel, ua.AttributeIds.UserAccessLevel):
            await var.write_attribute(attr, ua.DataValue(ua.Variant(ua.AccessLevel.CurrentRead.mask,
                                                                    ua.VariantType.Byte)))
        if desc:
            await var.write_attribute(ua.AttributeIds.Description, ua.DataValue(
                ua.Variant(ua.LocalizedText(desc), ua.VariantType.LocalizedText)))
        eu = eu_information(unit) if unit else None
        if eu is not None:
            await var.add_property(ua.NodeId(f"eu.{var.nodeid.Identifier}", self.idx),
                                   ua.QualifiedName("EngineeringUnits", 0), eu,
                                   datatype=ua.NodeId(ua.ObjectIds.EUInformation))
        return var

    async def _group(self, parent, key, name, fields: dict):
        """fields : nom -> (valeur initiale, VariantType, description, unite). A None start value
        gets a typed placeholder (DateTime: 1970-01-01) with status BadWaitingForInitialData, so a
        client always reads a valid DataValue (no BadInternalError on an empty DateTime)."""
        obj = await parent.add_object(self.idx, name)
        self.vars[key] = {}
        for fname, (val, vt, desc, unit) in fields.items():
            placeholder = val is None
            if placeholder:
                val = EPOCH if vt == ua.VariantType.DateTime else ("" if vt == ua.VariantType.String else 0)
            node = self.vars[key][fname] = await self._var(obj, fname, val, vt, desc, unit)
            if placeholder:
                await node.write_value(ua.DataValue(ua.Variant(val, vt), StatusCode=ua.StatusCode(
                    ua.StatusCodes.BadWaitingForInitialData)))
        return obj

    async def build(self, feed_label: str) -> None:
        S, B, D, I, T = (ua.VariantType.String, ua.VariantType.Boolean, ua.VariantType.Double,
                         ua.VariantType.Int64, ua.VariantType.DateTime)
        self.idx = await self.server.register_namespace(NS_URI)
        root = await self.server.nodes.objects.add_object(self.idx, "Argonauts")
        await self._group(root, "contract", "Contract", {
            "Version": (int(self.dep.get("version", 0)), I, None, None),
            "Deployment": (self.dep.get("deployment", ""), S, None, None),
            "ContractHash": (self.hash, S, "sha256 of canonical site.json (= verified.contract_hash)", None),
            "HederaTopic": (c3.HEDERA_TOPIC, S, f"Hedera {c3.HEDERA_NETWORK} topic", None),
            "HederaTopicUrl": (c3.HASHSCAN_TOPIC, S, None, None),
            "Feed": (feed_label, S, "where live values come from", None),
            "FeedConnected": (False, B, None, None),
            "LastMessageAt": (None, T, None, None),
        })
        for site in self.dep["sites"]:
            sid = site["id"]
            sobj = await self._group(root, f"site:{sid}", sid, {
                "Name": (site.get("name", ""), S, None, None),
                "Source": (site.get("source", ""), S, "measured | simulated", None),
                "Simulated": (site.get("source") == "simulated", B, None, None),
            })
            sim = site.get("source") == "simulated"
            na = NA_SIM if sim else ""
            await self._group(sobj, f"proof:{sid}", "Proof", {
                "LatestRoot": (na, S, "Merkle root of the latest anchored batch (proof.status)"
                               + ("; the twin site is never batched" if sim else ""), None),
                "LatestBatch": (na, S, None, None),
                "BatchState": (na, S, "pending | retrying | anchored | flagged", None),
                "HederaSeq": (0, I, None, None),
                "HederaTx": (na, S, None, None),
                "UpdatedAt": (EPOCH if sim else None, T, None, None),
                "WarmingUp": (False, B, "a board of this site was in boot_safe in that period (start-up)", None),
            })
            if sim:   # never updated: say so instead of waiting forever
                for n in ("HederaSeq", "UpdatedAt"):
                    node = self.vars[f"proof:{sid}"][n]
                    await node.write_value(ua.DataValue(ua.Variant(0 if n == "HederaSeq" else EPOCH,
                                                                   I if n == "HederaSeq" else T),
                                                        StatusCode=ua.StatusCode(ua.StatusCodes.BadNotSupported)))
            for m in site["machines"]:
                await self._machine(sobj, self.machines[m["id"]])
        pobj = await root.add_object(self.idx, "Pipes")
        for p in c3.pipes(self.dep):
            po = await self._group(pobj, f"pipe:{p['id']}", p["id"], {
                "From": (p["from"], S, f"{p['from_port']['machine']} / meter {p['from_port']['meter']}", None),
                "To": (p["to"], S, f"{p['to_port']['machine']} / meter {p['to_port']['meter']}", None),
                "Carrier": (p["carrier"], S, None, None),
                "Kind": (p["kind"], S, "physical | virtual", None),
                "Virtual": (p["virtual"], B, "virtual = twin only (settlement_sim), never in real totals", None),
                "ExpectedLossPct": (p["expected_loss_pct"], D, None, "%"),
                "LossTolerancePct": (p["loss_tolerance_pct"], D, "expected_loss_pct + margin", "%"),
            })
            await self._group(po, f"settle:{p['id']}", "Settlement", {
                "Id": ("", S, None, None), "Status": ("", S, "ok | mismatch | unmetered | warming_up", None),
                "Unmetered": (False, B, "a meter read below its flowmeter range (YF-S201 < 1.0 L/min): "
                              "energy not trusted, never anchored, not a mismatch", None),
                "WarmingUp": (False, B, "a board of either end was in boot_safe (start-up): not a metering "
                              "result, never anchored", None),
                "BelowRangeSent": (0, I, "readings of the sending meter below its range", None),
                "BelowRangeReceived": (0, I, "readings of the receiving meter below its range", None),
                "LossPct": (0.0, D, None, "%"), "ESentKWh": (0.0, D, None, "kWh"),
                "EReceivedKWh": (0.0, D, None, "kWh"), "TolerancePct": (0.0, D, None, "%"),
                "PeriodStart": (None, T, None, None), "Reason": ("", S, None, None),
                "State": ("", S, "pending | retrying | anchored | flagged | unmetered | warming_up", None),
            })

    async def _machine(self, sobj, m: c3.Machine) -> None:
        S, B, D, I, T = (ua.VariantType.String, ua.VariantType.Boolean, ua.VariantType.Double,
                         ua.VariantType.Int64, ua.VariantType.DateTime)
        mobj = await self._group(sobj, f"m:{m.id}", m.id, {
            "Type": (m.type, S, None, None), "Variant": (m.variant or "", S, None, None),
            "Device": (m.device or "", S, "ESP32 that signs this machine", None),
            "Simulated": (m.simulated, B, "site3 = digital twin: values are predictions", None),
            "TwinOf": (m.twin_of or "", S, None, None),
            "Online": (False, B, f"verified packet in the last {ONLINE_TIMEOUT_S:.0f} s", None),
        })
        td = {}
        for n, p in m.params.items():
            origin = f"estimated_by: {p['estimated_by']}" if "estimated_by" in p else f"source: {p.get('source')}"
            if p.get("to_measure"):
                origin += "; to measure on the rig (placeholder)"
            td[n] = (float(p["value"]), D, f"unit: {p['unit']}; {origin}", p["unit"])
        await self._group(mobj, f"td:{m.id}", "TechnicalData", td)
        tel, kwh = {}, {}
        for v in c3.machine_variables(self.dep, m):
            vt = B if v["unit"] == "bool" else D
            bits = [f"unit: {v['unit']}", f"kind: {v['kind']}"]
            if v.get("optional"):
                bits.append("optional")
            if v.get("formula"):
                bits.append(f"formula: {v['formula']}")
            if v.get("shared_from"):
                bits.append(f"shared sensor: {v['shared_from']} (same physical sensor, not a 2nd measurement)")
                src_m, src_v = v["shared_from"].split(".", 1)
                self.shared_to.setdefault((src_m, src_v), []).append((m.id, v["name"]))
            if v["name"] == "Q_cold":
                bits.append("emulated absorption chiller (software COP law), not the Peltier's real cooling")
            if m.simulated:
                bits.append("simulated (twin prediction)")
            tel[v["name"]] = (False if vt == B else 0.0, vt, "; ".join(bits), None if v["unit"] == "bool" else v["unit"])
            self.var_unit[(m.id, v["name"])] = v["unit"]
            if v["unit"] == "W":
                kwh["kWh_" + v["name"]] = (0.0, D, f"energy of {v['name']} over the period", "kWh")
        await self._group(mobj, f"tel:{m.id}", "Telemetry", tel)
        # pas de valeur tant que rien n'est arrive
        for node in self.vars[f"tel:{m.id}"].values():
            await node.write_value(ua.DataValue(StatusCode=ua.StatusCode(ua.StatusCodes.BadWaitingForInitialData)))
        await self._group(mobj, f"prov:{m.id}", "Provenance", {
            "Kid": ("", S, "device key id that signed the last packet", None),
            "Seq": (0, I, None, None),
            "ContractHash": ("", S, "contract the gateway checked it against", None),
            "ContractHashMatches": (False, B, "verified.contract_hash == hash of the site.json loaded here", None),
            "GatewayVersion": ("", S, None, None),
            "VerifiedAt": (None, T, None, None),
            "Source": ("", S, "measured | simulated", None),
            "HederaTopic": (c3.HEDERA_TOPIC, S, None, None),
            "LatestRoot": (NA_SIM if m.simulated else "", S, "latest anchored Merkle root of this site", None),
            "BelowRange": ("", S, "verified.below_range of the last packet (e.g. flow under the YF-S201 range)", None),
        })
        await self._group(mobj, f"rec:{m.id}", "Record", {
            "Batch": ("", S, None, None), "PeriodStart": (None, T, None, None), "PeriodEnd": (None, T, None, None),
            "N": (0, I, None, None), "SeqFirst": (0, I, None, None), "SeqLast": (0, I, None, None),
            "Leaf": ("", S, "Merkle leaf of this record", None),
            "Estimated": ("", S, "variables the gateway estimated (record v3, e.g. P_pump = P_nominal * duty)", None),
            "WarmingUp": (False, B, "the site's board was in boot_safe in this period", None), **kwh,
        })

    # --- mise a jour ----------------------------------------------------------------------------------
    async def _set(self, key: str, name: str, value, src_ts: datetime | None = None,
                   srv_ts: datetime | None = None, uncertain: bool = False) -> None:
        node = self.vars.get(key, {}).get(name)
        if node is None:
            return
        srv_ts = srv_ts or datetime.now(timezone.utc)
        if value is None:
            dv = ua.DataValue(StatusCode=ua.StatusCode(ua.StatusCodes.BadNoData),
                              SourceTimestamp=src_ts, ServerTimestamp=srv_ts)
        else:
            vt = await node.read_data_type_as_variant_type()
            if vt == ua.VariantType.Double:
                value = float(value)
            elif vt == ua.VariantType.Int64:
                value = int(value)
            status = ua.StatusCode(ua.StatusCodes.UncertainSensorNotAccurate if uncertain else ua.StatusCodes.Good)
            dv = ua.DataValue(ua.Variant(value, vt), StatusCode=status, SourceTimestamp=src_ts, ServerTimestamp=srv_ts)
        await node.write_value(dv)

    async def on_verified(self, msg: dict) -> None:
        mid = msg.get("machine")
        m = self.machines.get(mid)
        if m is None or msg.get("site") != m.site["id"]:
            self.stats["ignored"] += 1
            return
        values = json.loads(msg["body"]).get("values", {})
        src, srv = _ms(msg.get("ts")), _ms(msg.get("verified", {}).get("at"))
        below = set(msg.get("verified", {}).get("below_range") or ())
        for name, val in values.items():
            if (mid, name) not in self.var_unit:
                continue
            await self._set(f"tel:{mid}", name, val, src, srv, uncertain=name in below)
            # shared sensors: pump_1.flow_rate = meter_out_1.flow, chiller_1.T_drive = meter_in_2.T_supply (v4)
            for tm, tv in self.shared_to.get((mid, name), []):
                await self._set(f"tel:{tm}", tv, val, src, srv, uncertain=name in below)
        ver = msg.get("verified", {})
        await self._set(f"prov:{mid}", "BelowRange", ",".join(sorted(below)))
        await self._set(f"prov:{mid}", "Kid", msg.get("kid", ""))
        await self._set(f"prov:{mid}", "Seq", msg.get("seq", 0))
        await self._set(f"prov:{mid}", "ContractHash", ver.get("contract_hash", ""))
        await self._set(f"prov:{mid}", "ContractHashMatches", ver.get("contract_hash") == self.hash)
        await self._set(f"prov:{mid}", "GatewayVersion", ver.get("gateway_version", ""))
        await self._set(f"prov:{mid}", "VerifiedAt", srv)
        await self._set(f"prov:{mid}", "Source", msg.get("source", ""))
        self.last_seen[mid] = time.time()
        await self._set(f"m:{mid}", "Online", True)
        self.stats["verified"] += 1

    async def on_record(self, msg: dict) -> None:
        rec = msg.get("record", {})
        mid = rec.get("machine")
        if mid not in self.machines:
            self.stats["ignored"] += 1
            return
        k = f"rec:{mid}"
        await self._set(k, "Batch", msg.get("batch", ""))
        await self._set(k, "PeriodStart", _ms(rec.get("period_start", 0) * 1000))
        await self._set(k, "PeriodEnd", _ms(rec.get("period_end", 0) * 1000))
        for f, src in (("N", "n"), ("SeqFirst", "seq_first"), ("SeqLast", "seq_last")):
            await self._set(k, f, rec.get(src, 0))
        await self._set(k, "Leaf", msg.get("leaf", ""))
        await self._set(k, "Estimated", ",".join(sorted(rec.get("estimated", {}))))
        await self._set(k, "WarmingUp", bool(msg.get("warming_up")))
        for var, e in rec.get("kwh", {}).items():
            await self._set(k, "kWh_" + var, e)
        self.stats["record"] += 1

    async def on_proof(self, site: str, msg: dict) -> None:
        now = datetime.now(timezone.utc)
        if msg.get("kind") == "batch" and self.sites.get(site, {}).get("source") == "simulated":
            self.stats["ignored"] += 1      # never happens (twin data is not batched): keep "n/a"
            return
        if msg.get("kind") == "batch":
            k = f"proof:{site}"
            h = msg.get("hedera") or {}
            await self._set(k, "LatestBatch", msg.get("batch", ""))
            await self._set(k, "WarmingUp", bool(msg.get("warming_up")))
            await self._set(k, "BatchState", msg.get("state", ""))
            await self._set(k, "UpdatedAt", now)
            if msg.get("state") == "anchored":       # LatestRoot = la derniere racine ANCREE sur Hedera
                await self._set(k, "LatestRoot", msg.get("root", ""))
                await self._set(k, "HederaSeq", h.get("seq", 0))
                await self._set(k, "HederaTx", h.get("tx", ""))
                for m in self.machines.values():
                    if m.site["id"] == site:
                        await self._set(f"prov:{m.id}", "LatestRoot", msg.get("root", ""))
        elif msg.get("kind") == "settlement" and msg.get("pipe"):
            k = f"settle:{msg['pipe']}"
            await self._set(k, "State", msg.get("state", ""))
            if msg.get("status"):
                await self._set(k, "Status", msg["status"])
            await self._set(k, "Unmetered", bool(msg.get("unmetered", msg.get("status") == "unmetered")))
            await self._set(k, "WarmingUp", bool(msg.get("warming_up", msg.get("status") == "warming_up")))
        self.stats["proof"] += 1

    async def on_settlement(self, msg: dict) -> None:
        s = msg.get("settlement", {})
        k = f"settle:{s.get('pipe')}"
        if k not in self.vars:
            self.stats["ignored"] += 1
            return
        for f, src in (("Id", "id"), ("Status", "status"), ("LossPct", "loss_pct"), ("ESentKWh", "e_sent_kwh"),
                       ("EReceivedKWh", "e_received_kwh"), ("TolerancePct", "tolerance_pct")):
            await self._set(k, f, s.get(src))
        await self._set(k, "PeriodStart", _ms(s.get("period_start", 0) * 1000))
        await self._set(k, "Reason", s.get("reason") or "")
        await self._set(k, "State", msg.get("state", ""))
        await self._set(k, "Unmetered", s.get("status") == "unmetered")
        await self._set(k, "WarmingUp", s.get("status") == "warming_up")
        await self._set(k, "BelowRangeSent", (s.get("sent") or {}).get("below_range", 0))
        await self._set(k, "BelowRangeReceived", (s.get("received") or {}).get("below_range", 0))
        self.stats["settlement"] += 1

    async def dispatch(self, subject: str, data: bytes) -> None:
        """argonauts.<site>.<machine>.verified | .record | <site>.proof.status | <site>.settlement[_sim]"""
        parts = subject.split(".")
        try:
            msg = json.loads(data)
            if len(parts) == 4 and parts[3] == "verified":
                await self.on_verified(msg)
            elif len(parts) == 4 and parts[3] == "record":
                await self.on_record(msg)
            elif parts[2:] == ["proof", "status"]:
                await self.on_proof(parts[1], msg)
            elif len(parts) == 3 and parts[2] in ("settlement", "settlement_sim"):
                await self.on_settlement(msg)
            else:
                self.stats["ignored"] += 1
                return
        except (ValueError, KeyError, TypeError) as e:
            log.warning("message ignore sur %s : %s", subject, e)
            self.stats["ignored"] += 1
            return
        await self._set("contract", "LastMessageAt", datetime.now(timezone.utc))

    async def tick(self) -> None:
        now = time.time()
        for mid, t in list(self.last_seen.items()):
            if now - t > ONLINE_TIMEOUT_S:
                await self._set(f"m:{mid}", "Online", False)
                del self.last_seen[mid]


async def make_server(endpoint: str, secure: bool, certs_dir: str) -> Server:
    server = Server()
    await server.init()
    server.set_endpoint(endpoint)
    server.set_server_name("ARGONAUTS OPC UA (contract v4, read-only, verified feed)")
    # ServerTimestamp = verified.at (heure d'acceptation par la gateway), pas l'heure d'ecriture locale
    server.set_force_server_timestamp(False)
    await server.set_application_uri(SERVER_URI)
    if secure:
        d = Path(certs_dir)
        cert, key = d / "server_cert.der", d / "server_key.pem"
        if not cert.exists() or not key.exists():
            raise FileNotFoundError("no certificates: run 'python -m aas certs'")
        server.set_security_policy([ua.SecurityPolicyType.Basic256Sha256_SignAndEncrypt])
        await server.load_certificate(str(cert))
        await server.load_private_key(str(key))
    else:
        server.set_security_policy([ua.SecurityPolicyType.NoSecurity])
    return server


async def run_server(dep: dict, endpoint: str = "opc.tcp://0.0.0.0:4840/argonauts", secure: bool = False,
                     certs_dir: str = "certs", feed=None, stop: asyncio.Event | None = None,
                     ready: asyncio.Event | None = None, on_ready=None) -> None:
    """feed : objet avec `label` et `async run(space, stop)` (NatsFeed), ou None (pas de donnees live)."""
    server = await make_server(endpoint, secure, certs_dir)
    space = AddressSpace(server, dep)
    await space.build(feed.label if feed else "none")
    stop = stop or asyncio.Event()
    async with server:
        if on_ready:
            on_ready(space)
        if ready is not None:
            ready.set()
        tasks = [asyncio.create_task(feed.run(space, stop))] if feed else []
        try:
            while not stop.is_set():
                await space.tick()
                for t in tasks:
                    if t.done() and t.exception():
                        raise t.exception()
                try:
                    await asyncio.wait_for(stop.wait(), timeout=1.0)
                except asyncio.TimeoutError:
                    pass
        finally:
            stop.set()
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
