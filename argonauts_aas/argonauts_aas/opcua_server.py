"""Serveur OPC UA (asyncua) en LECTURE SEULE, espace d'adresses genere depuis site.json.

Arbre :  Objects / Argonauts / <site> / <machine> / {TechnicalData, Telemetry}
  - TechnicalData : parametres du site.json (valeurs fixes, unite dans la description)
  - Telemetry     : T_C, Power_W, Online, Simulated (source simulee ; brancher NATS ici plus tard)

Regles : pas d'OPC UA sur le MCU ; ce serveur tourne sur le laptop et n'expose que des
valeurs deja verifiees par la gateway. Aucune variable n'est inscriptible.
"""
from __future__ import annotations

import asyncio
import math
import time
from pathlib import Path

from asyncua import Server, ua

from .certs import SERVER_URI

NS_URI = "urn:argonauts:opcua"


class SimSource:
    """Telemetrie simulee. Remplacer par un abonne NATS (argonauts.<site>.<machine>.telemetry)."""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.t0 = time.time()

    def read(self, machine: dict, site: dict) -> dict:
        t = time.time() - self.t0
        p = machine.get("params", {})
        t_out = p.get("T_out_C", {}).get("value", 25.0)
        wave = math.sin(t / 20.0)
        temp = t_out - 5.0 + 2.0 * wave
        power = p.get("P_nom_W", {}).get("value", 0.0) * (0.6 + 0.3 * wave)
        return {"T_C": temp, "Power_W": power, "Online": True, "Simulated": bool(site.get("simulated"))}


async def _read_only_var(parent, idx, name, value, vtype, description=None):
    var = await parent.add_variable(idx, name, value, varianttype=vtype)
    await var.set_attr_bit(ua.AttributeIds.AccessLevel, ua.AccessLevel.CurrentRead)
    await var.set_attr_bit(ua.AttributeIds.UserAccessLevel, ua.AccessLevel.CurrentRead)
    await var.write_attribute(ua.AttributeIds.AccessLevel, ua.DataValue(ua.Variant(1, ua.VariantType.Byte)))
    await var.write_attribute(ua.AttributeIds.UserAccessLevel, ua.DataValue(ua.Variant(1, ua.VariantType.Byte)))
    if description:
        await var.write_attribute(ua.AttributeIds.Description,
                                  ua.DataValue(ua.Variant(ua.LocalizedText(description), ua.VariantType.LocalizedText)))
    return var


async def build_address_space(server: Server, cfg: dict) -> dict:
    idx = await server.register_namespace(NS_URI)
    root = await server.nodes.objects.add_object(idx, "Argonauts")
    sites = {s["id"]: s for s in cfg["sites"]}
    site_nodes, telemetry = {}, {}
    for sid, s in sites.items():
        site_nodes[sid] = await root.add_object(idx, sid)
    for m in cfg["machines"]:
        mobj = await site_nodes[m["site"]].add_object(idx, m["id"])
        await _read_only_var(mobj, idx, "Type", m["type"], ua.VariantType.String)
        td = await mobj.add_object(idx, "TechnicalData")
        for name, p in m.get("params", {}).items():
            vt = ua.VariantType.Int32 if name == "layers" else ua.VariantType.Double
            v = int(p["value"]) if name == "layers" else float(p["value"])
            await _read_only_var(td, idx, name, v, vt, description=f"unit: {p['unit']}")
        tl = await mobj.add_object(idx, "Telemetry")
        telemetry[m["id"]] = {
            "T_C": await _read_only_var(tl, idx, "T_C", 0.0, ua.VariantType.Double, "unit: degC"),
            "Power_W": await _read_only_var(tl, idx, "Power_W", 0.0, ua.VariantType.Double, "unit: W"),
            "Online": await _read_only_var(tl, idx, "Online", False, ua.VariantType.Boolean),
            "Simulated": await _read_only_var(tl, idx, "Simulated", False, ua.VariantType.Boolean),
        }
    return telemetry


async def run_server(cfg: dict, endpoint: str = "opc.tcp://0.0.0.0:4840/argonauts",
                     secure: bool = False, certs_dir: str = "certs",
                     stop: asyncio.Event | None = None, tick: float = 1.0,
                     ready: asyncio.Event | None = None) -> None:
    server = Server()
    await server.init()
    server.set_endpoint(endpoint)
    server.set_server_name("ARGONAUTS OPC UA (read-only)")
    await server.set_application_uri(SERVER_URI)
    if secure:
        d = Path(certs_dir)
        cert, key = d / "server_cert.der", d / "server_key.pem"
        if not cert.exists() or not key.exists():
            raise FileNotFoundError("certificats absents : lancer 'python -m argonauts_aas certs'")
        server.set_security_policy([ua.SecurityPolicyType.Basic256Sha256_SignAndEncrypt])
        await server.load_certificate(str(cert))
        await server.load_private_key(str(key))
    else:
        server.set_security_policy([ua.SecurityPolicyType.NoSecurity])
    telemetry = await build_address_space(server, cfg)
    sites = {s["id"]: s for s in cfg["sites"]}
    src = SimSource(cfg)
    stop = stop or asyncio.Event()
    async with server:
        if ready is not None:
            ready.set()
        while not stop.is_set():
            for m in cfg["machines"]:
                vals = src.read(m, sites[m["site"]])
                for k, node in telemetry[m["id"]].items():
                    await node.write_value(ua.DataValue(ua.Variant(vals[k], node_vt(k))))
            try:
                await asyncio.wait_for(stop.wait(), timeout=tick)
            except asyncio.TimeoutError:
                pass


def node_vt(key: str) -> ua.VariantType:
    return ua.VariantType.Boolean if key in ("Online", "Simulated") else ua.VariantType.Double
