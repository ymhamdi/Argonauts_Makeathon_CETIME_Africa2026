#!/usr/bin/env python3
"""Generate infra/nats/auth.conf (gitignored) from site.json + infra/.env.

* one NATS user per ESP32 kid (MQTT connections only), allowed to publish ONLY the
  telemetry/heartbeat of the machines site.json assigns to it (all in its own site)
  and to subscribe ONLY to their setpoints
* gateway / controller / planner / aas / dashboard users (aas and dashboard are read-only):
  - controller = the setpoint keeper (python -m argogw.keeper): reads setpoint_request,
    publishes setpoint (+ replies to the planner's requests)
  - planner = Haffouz's MPC / fixed schedule: may publish ONLY setpoint_request, for the
    actuators of the measured sites, and read what it needs to decide; plus its health alerts
    (edge_ai/health.py descaling: the chiller's drive exchanger) on argonauts.<site>.alert of
    the measured sites that have a chiller, nothing else
  - aas = Ons's AAS / OPC UA adapter: read-only (verified telemetry, records,
    proof.status, settlements), denied every publish
  - devwatch = bring-up tools (scripts/watch_devices.py, demo checks): read-only, the
    ONLY reader of raw *.telemetry besides the gateway
* raw *.telemetry is read only by the gateway and devwatch; everyone else reads
  *.verified, which only the gateway may publish (packets that passed every check)
* empty NATS_PASS_* entries in infra/.env are filled with random passwords; auth.conf
  only contains bcrypt hashes. Passwords are never printed.

    python infra/gen_auth.py [--site contract/site.example.json]
"""
from __future__ import annotations

import argparse
import os
import secrets
import shutil
import sys
from pathlib import Path

import bcrypt

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "security"))
from argosec.envfile import load_env, repo_path, set_env_values  # noqa: E402
from argosec.siteconfig import device_machines, load_site, validate_site  # noqa: E402

ENV_FILE = HERE / ".env"
ENV_EXAMPLE = HERE / ".env.example"
AUTH_FILE = HERE / "nats" / "auth.conf"
SERVICE_USERS = ("gateway", "controller", "planner", "aas", "dashboard", "devwatch")


def env_key(user: str) -> str:
    return "NATS_PASS_" + user.upper().replace("-", "_")


def permissions(dep: dict) -> dict[str, dict]:
    """user -> {types, pub, sub}. Pure function (tested).

    Subjects are argonauts.<site>.<machine>.<kind>; every list is explicit per site, so a
    device can only ever touch its own site's machines."""
    sites = [s["id"] for s in dep["sites"]]
    source = {s["id"]: s["source"] for s in dep["sites"]}
    settle = {s: ("settlement" if source[s] == "measured" else "settlement_sim") for s in sites}
    machine_site = device_site_of_machine(dep)
    measured = [s for s in sites if source[s] == "measured"]
    actuators = [(machine_site[m["id"]], m["id"]) for s in dep["sites"] if s["id"] in measured
                 for m in s["machines"] if "duty" in _type_variables(dep, m)]
    # the planner's health monitor (edge_ai/health.py) watches the chiller's drive exchanger: it may
    # raise / clear its alert on those sites only (planner --publish-alerts)
    health_sites = sorted({machine_site[m["id"]] for s in dep["sites"] if s["id"] in measured
                           for m in s["machines"] if m["type"] == "chiller"})
    users: dict[str, dict] = {
        "gateway": {
            "types": ["STANDARD"],
            "pub": [f"argonauts.{s}.{x}" for s in sites
                    for x in ("*.verified", "*.record", "*.status", "proof.status", "security.reject", settle[s],
                              "alert")],
            "sub": [f"argonauts.{s}.*.{k}" for s in sites for k in ("telemetry", "heartbeat")],
        },
        "controller": {          # the setpoint keeper
            "types": ["STANDARD"],
            "pub": [f"argonauts.{s}.*.setpoint" for s in sites],
            "sub": [f"argonauts.{s}.*.setpoint_request" for s in sites],
            "allow_responses": True,   # answers the planner's requests (accepted / reason)
        },
        "planner": {             # MPC / fixed schedule: asks, the keeper keeps the boards fed
            "types": ["STANDARD"],
            "pub": [f"argonauts.{s}.{m}.setpoint_request" for s, m in actuators]
                   + [f"argonauts.{s}.alert" for s in health_sites],
            "sub": [f"argonauts.{s}.{x}" for s in sites
                    for x in ("*.verified", "*.heartbeat", "*.record", "*.status", "*.setpoint", "proof.status",
                              settle[s], "alert")] + ["_INBOX.>"],
        },
        "aas": {                 # Ons's AAS / OPC UA adapter: read-only, narrower than the dashboard
            "types": ["STANDARD"],
            "pub": [],           # explicit deny of everything
            "sub": [f"argonauts.{s}.{x}" for s in sites for x in ("*.verified", "*.record", "proof.status", settle[s])],
        },
        "dashboard": {
            "types": ["STANDARD", "WEBSOCKET"],
            "pub": [],          # read-only: explicit deny of everything below
            "sub": ["argonauts.>"],
            "sub_deny": ["argonauts.*.*.telemetry"],   # raw packets: read *.verified instead
        },
        "devwatch": {            # scripts/watch_devices.py + demo checks: what the boards really send
            "types": ["STANDARD"],
            "pub": [],
            "sub": [f"argonauts.{s}.{x}" for s in sites
                    for x in ("*.telemetry", "*.heartbeat", "*.verified", "*.status", "security.reject")],
        },
    }
    by_id = {m["id"]: m for s in dep["sites"] for m in s["machines"]}
    for kid, machines in device_machines(dep).items():
        # a twin board also reads the verified telemetry of the real ACTUATORS it mirrors: their
        # applied duty is its input when no plan reaches it (local_fallback); nothing else
        mirrored = [by_id[m]["twin_of"] for m in machines
                    if by_id[m].get("twin_of") and "duty" in _type_variables(dep, by_id[by_id[m]["twin_of"]])]
        users[kid] = {
            "types": ["MQTT"],
            "pub": [f"argonauts.{machine_site[m]}.{m}.{k}" for m in machines for k in ("telemetry", "heartbeat")],
            "sub": [f"argonauts.{machine_site[m]}.{m}.setpoint" for m in machines]
                   + [f"argonauts.{machine_site[r]}.{r}.verified" for r in mirrored],
        }
    return users


def _type_variables(dep: dict, machine: dict) -> set[str]:
    t = dep["machine_types"][machine["type"]]
    variables = t.get("variables") or t.get("variants", {}).get(machine.get("variant"), {}).get("variables", [])
    return {v["name"] for v in variables}


def device_site_of_machine(dep: dict) -> dict[str, str]:
    return {m["id"]: s["id"] for s in dep["sites"] for m in s["machines"]}


def _q(items: list[str]) -> str:
    return "[" + ", ".join(f'"{i}"' for i in items) + "]"


def render(perms: dict[str, dict], hashes: dict[str, str]) -> str:
    out = ["# GENERATED by infra/gen_auth.py - do not edit, do not commit (bcrypt hashes only)",
           "authorization {", "  users: ["]
    for user, p in perms.items():
        pub = f"publish: {{ allow: {_q(p['pub'])} }}" if p["pub"] else 'publish: { deny: [">"] }'
        out += [
            "    {",
            f'      user: "{user}"',
            f'      password: "{hashes[user]}"',
            f"      allowed_connection_types: {_q(p['types'])}",
            "      permissions: {",
            f"        {pub}",
            f"        subscribe: {{ allow: {_q(p['sub'])}"
            + (f", deny: {_q(p['sub_deny'])}" if p.get("sub_deny") else "") + " }",
            *(["        allow_responses: true"] if p.get("allow_responses") else []),
            "      }",
            "    }",
        ]
    out += ["  ]", "}", ""]
    return "\n".join(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--site", help="site.json (default: SITE_JSON from .env)")
    ap.add_argument("--env", type=Path, default=ENV_FILE)
    ap.add_argument("--out", type=Path, default=AUTH_FILE)
    a = ap.parse_args(argv)

    if not a.env.exists():
        shutil.copyfile(ENV_EXAMPLE, a.env)
        os.chmod(a.env, 0o600)
        print(f"created {a.env} from .env.example")
    env = load_env(a.env)
    site_path = repo_path(a.site or env.get("SITE_JSON") or "contract/site.example.json")
    site = load_site(site_path)
    errs = validate_site(site)
    if errs:
        print("site.json is invalid, refusing to generate permissions:", *errs, sep="\n  ", file=sys.stderr)
        return 1

    perms = permissions(site)
    new = {}
    for user in perms:
        if not env.get(env_key(user)):
            new[env_key(user)] = secrets.token_urlsafe(24)
    if not env.get("NEO4J_PASSWORD"):
        new["NEO4J_PASSWORD"] = secrets.token_urlsafe(24)
    if new:
        set_env_values(a.env, new)
        env.update(new)
    hashes = {u: bcrypt.hashpw(env[env_key(u)].encode(), bcrypt.gensalt(11)).decode() for u in perms}

    a.out.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(a.out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
        f.write(render(perms, hashes))
    print(f"wrote {a.out} for {site['deployment']}: {', '.join(s['id'] for s in site['sites'])} ({site_path.name})")
    for user, p in perms.items():
        state = "new password in .env" if env_key(user) in new else "password from .env"
        print(f"  {user:11} {','.join(p['types']):18} pub={len(p['pub'])} sub={len(p['sub'])}  ({state})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
