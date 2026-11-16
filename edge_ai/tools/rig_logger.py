"""Makeathon rig logger: NATS -> per-session CSV (edge_ai/riglog.py does the writing).

The bus is NATS (contract v3: subjects ``argonauts.<site>.<machine>.<kind>``; MQTT is only
how the boards publish, the gateway bridges it to NATS). Two connections in parallel:

* ``--user planner`` (default): ``*.verified`` + heartbeat/status/record/setpoint/proof/
  settlement/alert, per site. Rows from ``*.verified`` get ``verified = 1``.
* ``--raw-user devwatch`` (optional): the raw, unverified ``*.telemetry`` packets and
  ``security.reject``, so nothing is lost if the trust layer fails. ``verified = 0``.
  The planner user is NOT allowed to read raw telemetry (infra/gen_auth.py).

Passwords are read from environment variables only (never from the command line, never
written to disk or logs):

    export NATS_PASS_PLANNER=...            # and, for the raw stream:
    export NATS_PASS_DEVWATCH=...
    python tools/rig_logger.py --url tls://172.20.10.5:4222 --ca ca.pem \
        [--raw-user devwatch] [--out logs] [--duration 3600]

Stop with Ctrl-C: files are flushed and closed. Data is flushed to disk every 2 s.
If the server certificate does not list the IP you connect to, pass ``--tls-hostname``
with a name it does list (see ``openssl x509 -in server.pem -noout -ext subjectAltName``).
"""

from __future__ import annotations

import argparse
import asyncio
import os
import signal
import ssl
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from edge_ai.riglog import RigLogger  # noqa: E402

SITES = ("site1", "site2", "site3")


def verified_subjects(sites=SITES) -> list[str]:
    """What the ``planner`` user may read (infra/gen_auth.py), site by site."""
    subs = []
    for s in sites:
        subs += [f"argonauts.{s}.*.{k}" for k in ("verified", "heartbeat", "record", "status", "setpoint")]
        subs += [f"argonauts.{s}.proof.status", f"argonauts.{s}.alert",
                 f"argonauts.{s}.{'settlement_sim' if s == 'site3' else 'settlement'}"]
    return subs


def raw_subjects(sites=SITES) -> list[str]:
    """What the ``devwatch`` user may read beyond the verified feed: raw packets + rejects."""
    return [x for s in sites for x in (f"argonauts.{s}.*.telemetry", f"argonauts.{s}.security.reject")]


async def _connect(url: str, user: str, password: str, ctx: ssl.SSLContext | None, tls_hostname: str | None,
                   log: RigLogger, name: str):
    import nats

    async def on_error(e):
        log.note(errors=f"{name}: {type(e).__name__}: {e}")
        print(f"[{name}] error: {e}", file=sys.stderr)

    async def on_disc():
        print(f"[{name}] disconnected, reconnecting...", file=sys.stderr)

    async def on_reconn():
        print(f"[{name}] reconnected", file=sys.stderr)

    kw = dict(servers=[url], user=user, password=password, name=f"rig_logger-{name}", error_cb=on_error,
              disconnected_cb=on_disc, reconnected_cb=on_reconn, max_reconnect_attempts=-1, reconnect_time_wait=2)
    if ctx is not None:
        kw["tls"] = ctx
        if tls_hostname:
            kw["tls_hostname"] = tls_hostname
    return await nats.connect(**kw)


async def run(a, connect=None) -> RigLogger:
    connect = connect or _connect
    pw = os.environ.get(a.pass_env)
    if not pw:
        sys.exit(f"set the password in ${a.pass_env} (not on the command line)")
    raw_pw = os.environ.get(a.raw_pass_env) if a.raw_user else None
    if a.raw_user and not raw_pw:
        sys.exit(f"--raw-user given: set its password in ${a.raw_pass_env}")
    ctx = None
    if a.url.startswith("tls://"):
        ctx = ssl.create_default_context(cafile=a.ca)
    sites = tuple(a.sites.split(","))
    log = RigLogger(a.out, meta={"url": a.url, "user": a.user, "raw_user": a.raw_user or None, "sites": sites,
                                 "subjects_verified": verified_subjects(sites),
                                 "subjects_raw": raw_subjects(sites) if a.raw_user else [], "errors": []})
    print(f"logging to {log.dir}")

    async def cb(msg):
        log.handle(msg.subject, msg.data)

    conns = []
    nc = await connect(a.url, a.user, pw, ctx, a.tls_hostname, log, "verified")
    conns.append(nc)
    for s in verified_subjects(sites):
        await nc.subscribe(s, cb=cb)
    if a.raw_user:
        rc = await connect(a.url, a.raw_user, raw_pw, ctx, a.tls_hostname, log, "raw")
        conns.append(rc)
        for s in raw_subjects(sites):
            await rc.subscribe(s, cb=cb)
    else:
        print("no --raw-user: raw *.telemetry NOT logged (only the verified feed)", file=sys.stderr)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:  # Windows
            pass

    async def status():
        while not stop.is_set():
            await asyncio.sleep(10)
            st = log.stats
            print(f"  {st.messages} msgs, {st.value_rows} value rows, by stream {st.by_stream}", flush=True)
            log.flush()

    task = asyncio.create_task(status())
    try:
        await asyncio.wait_for(stop.wait(), timeout=a.duration) if a.duration else await stop.wait()
    except asyncio.TimeoutError:
        pass
    finally:
        task.cancel()
        for c in conns:
            try:
                await c.drain()
            except Exception:  # noqa: BLE001  connection already gone
                pass
        log.close()
        print(f"closed {log.dir}: {log.stats.messages} messages")
    return log


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", required=True, help="e.g. tls://172.20.10.5:4222")
    ap.add_argument("--ca", help="CA certificate (ca.pem) for TLS")
    ap.add_argument("--tls-hostname", help="name to check the server certificate against, if not the URL host")
    ap.add_argument("--user", default="planner")
    ap.add_argument("--pass-env", default="NATS_PASS_PLANNER", help="env var holding --user's password")
    ap.add_argument("--raw-user", help="user allowed to read raw *.telemetry (devwatch)")
    ap.add_argument("--raw-pass-env", default="NATS_PASS_DEVWATCH")
    ap.add_argument("--sites", default=",".join(SITES))
    ap.add_argument("--out", default="logs")
    ap.add_argument("--duration", type=float, default=0, help="seconds, 0 = until Ctrl-C")
    a = ap.parse_args(argv)
    if a.url.startswith("tls://") and not a.ca:
        ap.error("--ca is required for tls://")
    return a


def main(argv=None) -> None:
    asyncio.run(run(parse_args(argv)))


if __name__ == "__main__":
    main()
