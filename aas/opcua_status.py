"""What a running OPC UA server shows: one read-only client pass over its address space
(python -m aas status, scripts/demo.py opcua)."""
from __future__ import annotations

import asyncio
from typing import Any

from asyncua import Client

from . import contract as c3

SAMPLES = [("site1", "tank_hot_1", ("T_top", "T_upper", "T_lower", "T_bot")),
           ("site1", "teg_1", ("V_teg",)), ("site1", "pump_1", ("duty", "flow_rate", "vib_rms")),
           ("site2", "chiller_1", ("T_drive", "P_peltier", "duty", "Q_cold")),
           ("site3", "twin_tank_hot_1", ("T_top", "T_upper", "T_lower", "T_bot"))]


def _fmt(dv) -> str:
    if dv.StatusCode.is_bad():
        return dv.StatusCode.name
    v = dv.Value.Value
    s = f"{v:.3f}" if isinstance(v, float) else str(v)
    return s if dv.StatusCode.is_good() else f"{s} ({dv.StatusCode.name})"


async def status(endpoint: str, timeout: float = 10.0) -> dict[str, Any]:
    dep = c3.load()
    lines, ok = [], True
    async with Client(endpoint, timeout=timeout) as cli:
        idx = await cli.get_namespace_index("urn:argonauts:opcua")
        root = await cli.nodes.objects.get_child(f"{idx}:Argonauts")

        async def dv(path: str):
            node = await root.get_child([f"{idx}:{p}" for p in path.split("/")])
            return await node.read_data_value(raise_on_bad_status=False)

        feed = (await dv("Contract/FeedConnected")).Value.Value
        chash = (await dv("Contract/ContractHash")).Value.Value
        lines.append(f"feed connected {feed}, last message {_fmt(await dv('Contract/LastMessageAt'))}, "
                     f"contract v{(await dv('Contract/Version')).Value.Value} {str(chash)[:16]}")
        ok &= bool(feed)
        for site in dep["sites"]:
            sid = site["id"]
            online = [m["id"] for m in site["machines"] if (await dv(f"{sid}/{m['id']}/Online")).Value.Value]
            lines.append(f"{sid}: {len(online)}/{len(site['machines'])} machines online; Proof root "
                         f"{str(_fmt(await dv(f'{sid}/Proof/LatestRoot')))[:16]} batch "
                         f"{_fmt(await dv(f'{sid}/Proof/LatestBatch'))} state {_fmt(await dv(f'{sid}/Proof/BatchState'))} "
                         f"Hedera seq {_fmt(await dv(f'{sid}/Proof/HederaSeq'))}")
            ok &= len(online) == len(site["machines"])
        for p in c3.pipes(dep):
            k = f"Pipes/{p['id']}/Settlement"
            lines.append(f"{p['id']}: {_fmt(await dv(k + '/Id'))} status {_fmt(await dv(k + '/Status'))} "
                         f"state {_fmt(await dv(k + '/State'))} unmetered {_fmt(await dv(k + '/Unmetered'))} "
                         f"loss {_fmt(await dv(k + '/LossPct'))} %")
        for sid, mid, names in SAMPLES:
            vals = []
            for n in names:
                vals.append(f"{n} {_fmt(await dv(f'{sid}/{mid}/Telemetry/{n}'))}")
            lines.append(f"{mid}: {', '.join(vals)}")
    return {"ok": ok, "lines": lines}


if __name__ == "__main__":
    import sys
    r = asyncio.run(status(sys.argv[1] if len(sys.argv) > 1 else "opc.tcp://127.0.0.1:4840/argonauts"))
    print("\n".join(r["lines"]))
