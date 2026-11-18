"""docs/dashboard-api.md must match what the gateway really publishes (same fields)."""
import json
import random
import re
import sys
from pathlib import Path

from argogw.keeper import REQUEST_KEYS, SetpointKeeper
from argogw.service import Gateway
from gwfakes import FakeAnchor, FakeGraph

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "security" / "tools"))
import sim_nodes  # noqa: E402

DOC = (ROOT / "docs" / "dashboard-api.md").read_text(encoding="utf-8")
T0 = 1794600000.0


def doc_examples():
    return [json.loads(b) for b in re.findall(r"```json\n(.*?)\n```", DOC, re.S)]


def key_of(d):
    if "verified" in d and "body" in d:
        return "verified"
    if "setpoint_id" in d and "mirror_of" in d:
        return "setpoint"
    if "ok" in d:
        return "setpoint_reply"
    if "value" in d and set(d) <= REQUEST_KEYS:
        return "setpoint_request"
    if "settlement" in d and isinstance(d["settlement"], dict):
        return "settlement"
    if "record" in d:
        return "record"
    if d.get("kind") in ("batch", "settlement"):
        return f"proof:{d['kind']}"
    if d.get("type") in ("settlement_mismatch", "twin_divergence", "twin_drift", "safety_trip"):
        return d["type"]
    if "body" in d:
        return "envelope"
    if "online" in d:
        return "status"
    if "reason" in d and "subject" in d:
        return "reject"
    raise AssertionError(f"unknown example {d}")


def published(settings, devices):
    gw = Gateway(settings, FakeAnchor(), FakeGraph(), now=T0)
    out = []
    sim = sim_nodes.PlantSim(rng=random.Random(5), t0=T0 - 5, plan=sim_nodes.DEMO_PLAN)
    gw.outbox_step(T0)
    for period, (over, offset) in enumerate([(0.0, 0.0), (30.0, 4.0), (0.0, 4.0)]):   # 2 min biased: twin_drift too
        sim.overclaim_pct, sim.twin_offset = over, offset
        for i in range(0, 60, 5):
            t = T0 + 60 * period + i
            vals = sim.window(t)
            for m, info in gw.machines.items():
                subj = f"argonauts.{info['site']}.{m}"
                env = devices.env(info["device"], m, t, vals[m])
                out.append(json.loads(env))
                out += [json.loads(p) for _, p in gw.on_message(f"{subj}.telemetry", env, now=t)]
                hb = {"mode": "remote"} if info["source"] == "measured" else None   # STM32 control mode
                out += [json.loads(p) for _, p in gw.on_message(f"{subj}.heartbeat",
                                                                devices.env(info["device"], m, t, hb), now=t)]
        out += [json.loads(p) for _, p in gw.tick(T0 + 60 * period + 66)]
        out += [json.loads(p) for _, p in gw.outbox_step(T0 + 60 * period + 67)]
    # setpoint path: what scripts/demo_planner.py sends, what the keeper answers and publishes
    keeper = SetpointKeeper(gw.dep)
    request = {"value": 0.72, "ttl_s": 900, "ts": int(T0 * 1000), "plan_id": "demo-plan-102820"}
    reply, pubs = keeper.request("argonauts.site1.heater_1.setpoint_request", json.dumps(request).encode(),
                                 int(T0 * 1000))
    out += [request, reply] + [json.loads(p) for _, p in pubs]
    # a safety trip: node 1's STM32 reports mode safe (leak) in its heartbeat
    out += [json.loads(p) for _, p in gw.on_message("argonauts.site1.heater_1.heartbeat", devices.env(
        "esp32-01", "heater_1", T0 + 125, {"mode": "safe", "trip": "leak"}), now=T0 + 125)
            if json.loads(p).get("type") == "safety_trip"]
    e = devices.env("esp32-01", "heater_1", T0 + 130, {"P_heater": 290.0})
    gw.on_message("argonauts.site1.heater_1.telemetry", e, now=T0 + 130)
    out += [json.loads(p) for _, p in gw.on_message("argonauts.site1.heater_1.telemetry", e, now=T0 + 130)]
    return out


def test_every_doc_example_has_exactly_the_published_fields(settings, devices):
    real: dict[str, set] = {}
    for msg in published(settings, devices):
        real.setdefault(key_of(msg), set(msg))
        if key_of(msg) in ("settlement", "record"):
            inner = msg["settlement" if "settlement" in msg else "record"]
            real.setdefault(key_of(msg) + ":inner", set(inner))
    examples = doc_examples()
    assert len(examples) == 15
    seen = set()
    for ex in examples:
        k = key_of(ex)
        seen.add(k)
        assert set(ex) == real[k], k
        if k in ("settlement", "record"):
            inner = ex["settlement" if k == "settlement" else "record"]
            assert set(inner) == real[k + ":inner"], k
    assert seen == set(k for k in real if ":" not in k or k.startswith("proof:")), seen


def test_doc_examples_use_the_contract_variables():
    """Variable names in the doc examples are those of the machine's type (units contract)."""
    from argosec.siteconfig import CONTRACT_DIR, check_heartbeat_values, check_values, load_site, machine_index
    idx = machine_index(load_site(CONTRACT_DIR / "site.example.json"))
    seen = 0
    envelopes = [ex for ex in doc_examples() if "body" in ex]
    assert [json.loads(e["body"])["values"].get("mode") for e in envelopes] == [None, "remote"]  # telemetry, heartbeat
    for ex in doc_examples():
        if "body" in ex:
            body = json.loads(ex["body"])
            check = check_heartbeat_values(body["values"]) if "mode" in body["values"] else \
                check_values(idx[body["machine"]]["var_specs"], body["values"])
            assert check is None
            seen += 1
        if "record" in ex:
            rec = ex["record"]
            for part in ("avg", "min", "max", "kwh"):
                assert set(rec[part]) <= set(idx[rec["machine"]]["variables"]), part
            assert set(rec["kwh"]) == set(idx[rec["machine"]]["power_vars"])
            seen += 1
        if ex.get("type") == "twin_divergence":
            assert idx[ex["machine"]]["variables"][ex["variable"]] == ex["unit"]
            seen += 1
    assert seen == 4
