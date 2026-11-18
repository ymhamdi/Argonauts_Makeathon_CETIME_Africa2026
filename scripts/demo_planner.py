#!/usr/bin/env python3
"""Stand-in planner for the demo, until Haffouz's MPC runs: a fixed plan, sent as the
`planner` NATS user exactly like the MPC will (docs/models.md).

    python scripts/demo_planner.py              # the demo plan every 5 min (decision_period_s)
    python scripts/demo_planner.py --once       # send it once and exit (the keeper keeps it 15 min)
    python scripts/demo_planner.py --set heater_1=0.5 --once   # change one actuator
    python scripts/demo_planner.py --plan jury  # the jury rig: Peltier relay on (chiller 1.0)

It only ASKS: argonauts.<site>.<machine>.setpoint_request, with a reply subject. The
setpoint keeper (python -m argogw.keeper) validates, answers and does the 10 s keep-alive.
Plan: heater 0.72, pumps 0.6, Peltier 0.2 (hot tank ~54 degC, ~200 W down pipe_12).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import ssl
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(Path(__file__).resolve().parent), str(ROOT / "security"), str(ROOT / "security" / "tools")]
import demolib as L  # noqa: E402

L.ensure_venv()
from argosec.siteconfig import load_site, machine_index  # noqa: E402
from rig_model import DEMO_PLAN, JURY_PLAN  # noqa: E402


def parse_set(items: list[str]) -> dict[str, float]:
    out = {}
    for it in items:
        m, _, v = it.partition("=")
        out[m.strip()] = float(v)
    return out


async def send(plan: dict[str, float], site_of: dict[str, str], ttl_s: float, plan_id: str) -> bool:
    import nats

    env = L.ENV
    ctx = ssl.create_default_context(cafile=str(L.ROOT / env["NATS_CA"]))
    nc = await nats.connect(env.get("NATS_URL", "tls://localhost:4222"), tls=ctx, user="planner",
                            password=env.get("NATS_PASS_PLANNER", ""), connect_timeout=10, allow_reconnect=False)
    ok = True
    try:
        for m, v in plan.items():
            body = {"value": v, "ttl_s": ttl_s, "ts": int(time.time() * 1000), "plan_id": plan_id}
            try:
                r = json.loads((await nc.request(f"argonauts.{site_of[m]}.{m}.setpoint_request",
                                                 json.dumps(body).encode(), timeout=3)).data)
            except Exception as e:  # noqa: BLE001 - no keeper
                r = {"ok": False, "reason": f"no answer ({type(e).__name__}): is the keeper running?"}
            ok &= bool(r.get("ok"))
            print(f"{time.strftime('%H:%M:%S')}  {m:10} {v:<5g} -> " + (f"accepted (setpoint_id {r['setpoint_id']})"
                  if r.get("ok") else f"REJECTED {r.get('reason')} {r.get('detail', '')}"), flush=True)
    finally:
        await nc.close()
    return ok


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--every", type=float, help="seconds between plans (default: control.decision_period_s)")
    ap.add_argument("--set", action="append", default=[], metavar="MACHINE=DUTY")
    ap.add_argument("--ttl", type=float, help="ttl_s of each request (default: control.setpoint_request_stale_s)")
    ap.add_argument("--plan", choices=("demo", "jury"), default="demo",
                    help="demo: heater 0.72, pumps 0.6, Peltier 0.2; jury: the prototype (Peltier relay on, 1.0)")
    a = ap.parse_args(argv)
    if not L.ENV.get("NATS_PASS_PLANNER"):
        print("no NATS_PASS_PLANNER in infra/.env: run python infra/gen_auth.py (and restart NATS)", file=sys.stderr)
        return 1
    dep = load_site(L.ROOT / L.ENV.get("SITE_JSON", "contract/site.example.json"))
    site_of = {m: i["site"] for m, i in machine_index(dep).items()}
    changes = parse_set(a.set)
    base = JURY_PLAN if a.plan == "jury" else DEMO_PLAN
    plan = changes if (a.once and changes) else {**base, **changes}   # --once --set: only those
    every = a.every or dep["control"]["decision_period_s"]
    ttl = a.ttl or dep["control"]["setpoint_request_stale_s"]
    while True:
        try:
            ok = asyncio.run(send(plan, site_of, ttl, f"demo-plan-{time.strftime('%H%M%S')}"))
        except Exception as e:  # noqa: BLE001 - NATS down: try again next period
            ok = False
            print(f"{time.strftime('%H:%M:%S')}  NATS: {type(e).__name__}: {e}", flush=True)
        if a.once:
            return 0 if ok else 1
        time.sleep(every if ok else 10)


if __name__ == "__main__":
    sys.exit(main())
