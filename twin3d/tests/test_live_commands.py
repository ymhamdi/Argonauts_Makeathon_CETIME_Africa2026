"""The operator console's live commands act on the stack through its own mechanisms (headless): the
keeper stops -> the boards fall back 60 s later; operator setpoints go through the keeper and are applied
by the STM32 (the MPC suspended), then the MPC takes over again; a tampered packet is rejected every time;
the process cold load changes the real plant only (the twin is not told)."""

from conftest import T0

from twin3d.scenarios import Scenario
from twin3d.sources.inprocess import InProcessRun


def test_live_commands_drive_the_stack(cm):
    run = InProcessRun(cm, Scenario(id="live", hours=1.0, seed=7, t0=T0, policy="mpc"))
    spec, dev = cm.spec, {e.site: e.device for e in cm.entities.values() if e.source != "simulated"}
    seen: dict[str, list] = {"fallback": [], "remote_after": [], "manual": [], "mpc_after": [], "rejected": []}
    base_ua = run.plant.rig.p.UA_cold
    for s in run.run():
        t = s.t_rel
        if t == 300:
            run.command("keeper_stop", True)
        if t == 900:
            run.command("keeper_stop", None)
        if t == 1200:
            run.command("manual", {spec.heater: 0.3, spec.chiller: 0.0})
        if t == 1800:
            run.command("manual", None)
        if t in (2000, 2100):
            run.command("tamper", True)
        if t == 2400:
            run.command("cold_load", 2.0)
        if 420 <= t <= 890:
            seen["fallback"].append(s.modes[dev["site1"]] == s.modes[dev["site2"]] == "local_fallback")
        if 960 <= t <= 1190:
            seen["remote_after"].append(s.modes[dev["site1"]] == "remote")
        if 1210 <= t <= 1790:
            seen["manual"].append((s.plan.policy, s.duties[spec.heater], s.keeper["requests"][spec.heater]["value"]))
        if 2110 <= t <= 2390:
            seen["rejected"].append(s.proof.packets_rejected)
        if t >= 2100 + 300 and s.plan:
            seen["mpc_after"].append(s.plan.policy)
    assert seen["fallback"] and all(seen["fallback"])            # 60 s after the last keep-alive, both boards
    assert seen["remote_after"] and all(seen["remote_after"])
    assert {pol for pol, _, _ in seen["manual"]} == {"operator"}
    assert all(abs(req - 0.3) < 1e-9 for _, _, req in seen["manual"])          # through the keeper
    assert any(abs(duty - 0.3) < 1e-9 for _, duty, _ in seen["manual"])          # applied by the STM32
    assert seen["mpc_after"] and set(seen["mpc_after"]) == {"mpc"}             # the MPC takes over again
    assert seen["rejected"] and min(seen["rejected"]) >= 2                     # rejected every time (bad_sig)
    assert abs(run.plant.rig.p.UA_cold - 2.0 * base_ua) < 1e-12               # the real plant's load changed
    assert abs(run.plant.twin.p.UA_cold - 2.0 * base_ua) > 1e-9                # the twin is not told
    assert any("keeper_stop" in text for _, text in run.command_log)
