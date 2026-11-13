#!/usr/bin/env python3
"""Demo: site1 over-claims the heat it sent through pipe_12 -> mismatch flag.

Needs NATS + the gateway in dev mode (1-minute periods):

    python -m argogw.main --dev                        # terminal 1
    ARGONAUTS_DEV=1 python security/tools/demo_overclaim.py --overclaim 30   # terminal 2

1. the 3 simulated nodes run honestly until pipe_12 settles "ok" (anchored on Hedera)
2. site1's outlet meter then reports 30 % more flow than really went through the pipe
3. the next period's settlement is a MISMATCH: flagged on argonauts.site1/2.proof.status,
   a settlement_mismatch alert, Neo4j mismatch = true, and nothing anchored as a settlement.

It watches as the read-only `dashboard` NATS user, like the real dashboard would.
Exit 0 when both phases were observed.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import ssl
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]
from argosec.envfile import load_env, repo_path  # noqa: E402
from sim_nodes import Simulator, dev_mode, parser  # noqa: E402

PIPE = "pipe_12"


def fmt(rec: dict) -> str:
    return (f"{rec['id']}  sent {rec['e_sent_kwh']:.4f} kWh  received {rec['e_received_kwh']:.4f} kWh  "
            f"loss {rec['loss_pct']} %  (tolerance {rec['tolerance_pct']} %)  -> {rec['status'].upper()}")


async def watch(args, env, sim: Simulator) -> int:
    import nats

    ctx = ssl.create_default_context(cafile=str(repo_path(env["NATS_CA"])))
    nc = await nats.connect(env.get("NATS_URL", "tls://localhost:4222"), tls=ctx, user="dashboard",
                            password=env["NATS_PASS_DASHBOARD"])
    q: asyncio.Queue = asyncio.Queue()

    async def on_msg(m):
        await q.put((m.subject, json.loads(m.data)))
    for subj in ("argonauts.site1.settlement", "argonauts.site1.alert", "argonauts.site1.proof.status"):
        await nc.subscribe(subj, cb=on_msg)

    stop = threading.Event()
    runner = asyncio.create_task(asyncio.to_thread(sim.run, stop, 0))  # until both phases are seen
    phase, deadline = "honest", time.time() + args.timeout
    seen_ok = seen_mismatch = False
    print(f"phase 1: honest meters, waiting for a {PIPE} settlement ...", flush=True)
    try:
        drain_until = None  # after the mismatch: keep printing the alert / proof status briefly
        while time.time() < deadline and (drain_until is None or time.time() < drain_until):
            try:
                subj, msg = await asyncio.wait_for(q.get(), timeout=1.0)
            except asyncio.TimeoutError:
                continue
            if subj.endswith(".settlement") and msg["settlement"]["pipe"] == PIPE:
                rec = msg["settlement"]
                print(f"  settlement  {fmt(rec)}", flush=True)
                if phase == "honest" and rec["status"] == "ok":
                    seen_ok = True
                    phase = "overclaim"
                    sim.overclaim_pct = args.overclaim
                    print(f"\nphase 2: site1 now over-claims +{args.overclaim:g} % on meter_out_1 ...", flush=True)
                elif phase == "overclaim" and rec["status"] == "mismatch" and not seen_mismatch:
                    seen_mismatch = True
                    drain_until = time.time() + 2.0
            elif subj.endswith(".alert") and msg.get("type") == "settlement_mismatch":
                print(f"  ALERT       {msg['severity'].upper()} {msg['settlement']}: {msg['reason']}", flush=True)
            elif subj.endswith("proof.status") and msg.get("kind") == "settlement" and msg["pipe"] == PIPE:
                print(f"  proof       {msg['id']} state={msg['state']} mismatch={msg['mismatch']}"
                      + (f" hedera #{msg['hedera']['seq']}" if msg.get("hedera") else ""), flush=True)
    finally:
        stop.set()
        await runner
        await nc.close()
    ok = seen_ok and seen_mismatch
    print("\nDEMO " + ("PASSED: honest period settled, over-claim flagged as MISMATCH" if ok
                       else "INCOMPLETE (is the gateway running with --dev?)"))
    return 0 if ok else 1


def main(argv=None) -> int:
    env = load_env()
    ap = parser(env)
    ap.description = __doc__
    ap.add_argument("--timeout", type=float, default=400.0, help="give up after this many seconds")
    args = ap.parse_args(argv)
    if not dev_mode(env):
        print("refusing to run: demo uses simulated nodes, dev mode only (ARGONAUTS_DEV=1)", file=sys.stderr)
        return 2
    if args.overclaim <= 0:
        args.overclaim = 30.0
    over, args.overclaim = args.overclaim, 0.0   # start honest
    sim = Simulator(args, env)
    args.overclaim = over
    return asyncio.run(watch(args, env, sim))


if __name__ == "__main__":
    sys.exit(main())
