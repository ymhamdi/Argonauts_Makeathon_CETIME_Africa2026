"""fwnode (the firmware's portable C + the signing component, firmware/tests/sil/fwnode.c) against
the gateway's own checks: every packet the firmware signs verifies with argosec (signature, body
shape, kid == device, consecutive seq) and passes the contract's value checks; setpoints go
through the ESP32's parser and the UART frames to the STM32 and back as acks; the modes and the
local_fallback thermostat bands (docs/uart.md 5.2) are the firmware's.

Builds fwnode with firmware/tests/sil/build.sh (Linux: cc + libsodium-dev; Windows: inside WSL).
Skipped when no such toolchain is there. A throwaway key, never a dev or deployment key.
"""
from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path[:0] = [str(ROOT / "security")]
from argosec.envelope import verify_envelope  # noqa: E402
from argosec.keys import Keyring  # noqa: E402
from argosec.siteconfig import CONTRACT_DIR, check_heartbeat_values, check_values, load_site, machine_index  # noqa: E402
from nacl.signing import SigningKey  # noqa: E402

IDX = machine_index(load_site(CONTRACT_DIR / "site.example.json"))
T0 = 1794900000000


def _wsl(p: Path) -> str:
    s = str(p.resolve())
    return "/mnt/" + s[0].lower() + s[2:].replace("\\", "/") if os.name == "nt" and s[1:2] == ":" else s


@pytest.fixture(scope="module")
def fwnode(tmp_path_factory):
    out = tmp_path_factory.mktemp("fwnode")
    if os.name == "nt":
        if not shutil.which("wsl"):
            pytest.skip("no WSL to build fwnode")
        build = ["wsl", "-e", "sh", _wsl(HERE / "build.sh")]
        env = dict(os.environ, WSLENV="OUT/p", OUT=str(out))
        run = ["wsl", "-e", _wsl(out / "fwnode")]
    else:
        build, env, run = ["sh", str(HERE / "build.sh")], dict(os.environ, OUT=str(out)), [str(out / "fwnode")]
    r = subprocess.run(build, capture_output=True, text=True, env=env)
    if r.returncode != 0:
        pytest.skip("cannot build fwnode (C compiler + libsodium-dev): " + (r.stderr or r.stdout)[-300:])
    key = SigningKey.generate()
    kf = out / "throwaway.key"
    kf.write_text(base64.b64encode(bytes(key)).decode() + "\n")
    return run, kf, key


def drive(fwnode, kid: str, lines: list[str]) -> list[str]:
    run, kf, _ = fwnode
    stdin = "\n".join([f"K {_wsl(kf)}", *lines]) + "\n"
    r = subprocess.run(run + [kid], input=stdin, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    return r.stdout.splitlines()


def node1(t_ms: int, t_top: float = 52.1) -> str:
    #        p_heater cutoff t_top t_upper t_lower t_bot flow t_supply t_return t_amb vib v_teg
    return f"S {t_ms} 165.2 0 {t_top} 51.0 50.2 49.9 1.21 52.0 50.1 24.0 1.4 0.6"


def setpoint(machine: str, value: float, sid: int, **extra) -> str:
    msg = {"v": 1, "machine": machine, "var": "duty", "value": value, "ttl_s": 60, "setpoint_id": sid,
           "plan_id": "p1", "valid_until": T0 + 900_000, "mirror_of": None, "ts": T0, **extra}
    return f"J {machine} {json.dumps(msg)}"


def check_packets(out: list[str], key: SigningKey, kid: str, seq0: int, n: int) -> None:
    ring = Keyring(keys={kid: key.verify_key})
    pkts = [x.split(" ", 2) for x in out if x.startswith("P ")]
    assert len(pkts) == n and f"E {n} ok" in out
    for i, (_, topic, env) in enumerate(pkts):
        v = verify_envelope(env, ring)                         # signature, shape, kid == device
        body = json.loads(json.loads(env)["body"])
        site, machine, kind = topic.split("/")[1:]
        assert body["device"] == kid and body["machine"] == machine and body["seq"] == seq0 + i
        assert body["source"] == "measured" and IDX[machine]["site"] == site
        if kind == "telemetry":
            assert check_values(IDX[machine]["var_specs"], body["values"]) is None, (machine, body["values"])
        else:
            assert check_heartbeat_values(body["values"]) is None
        assert v is not None


def test_node1_boot_setpoint_ack_remote_and_signed_window(fwnode):
    lines = [node1(T0 + i * 1000) for i in range(5)]
    lines += [setpoint("heater_1", 0.72, 9), setpoint("heater_1", 0.5, 10, mirror_of="heater_1"),
              node1(T0 + 5000), f"W {T0 + 5000} 500"]
    out = drive(fwnode, "esp32-01", lines)
    d = [x for x in out if x.startswith("D ")]
    assert d[0] == "D 0.0000 0.3000 boot_safe"                 # duty_boot_safe before any setpoint
    assert "A 9 0 0.7200" in out                               # parsed by the ESP32, applied + acked by the STM32
    assert "R heater_1 mirror" in out                          # a twin setpoint never reaches a real board
    assert d[-1] == "D 0.7200 0.3000 remote"
    check_packets(out, fwnode[2], "esp32-01", 500, 12)         # 6 machines x (telemetry + heartbeat)


def test_node2_window_estimates_signed(fwnode):
    lines = [f"S {T0 + i * 1000} 11.7 1.2 53.76 51.5 22.9" for i in range(5)] + [f"W {T0 + 5000} 7"]
    out = drive(fwnode, "esp32-02", lines)
    check_packets(out, fwnode[2], "esp32-02", 7, 10)
    chiller = next(json.loads(json.loads(x.split(" ", 2)[2])["body"])["values"] for x in out
                   if x.startswith("P argonauts/site2/chiller_1/telemetry"))
    assert chiller["Q_drive"] == 189.2 and chiller["Q_cold"] == 132.4   # docs/uart.md 4.3 worked example


def test_local_fallback_thermostat_in_the_firmware(fwnode):
    """60 s without a setpoint: the heater follows its band (1.0 at <= 50, 0 from 53 degC)."""
    lines = [node1(T0), setpoint("heater_1", 0.3, 1)]
    temps = [51.0] * 61 + [50.0, 51.5, 53.0, 52.0, 49.9]
    lines += [node1(T0 + 1000 * (i + 1), t) for i, t in enumerate(temps)]
    d = [x.split() for x in drive(fwnode, "esp32-01", lines) if x.startswith("D ")]
    assert d[1][3] == "remote" and d[1][1] == "0.3000"
    tail = d[-5:]
    assert [x[3] for x in tail] == ["local_fallback"] * 5
    assert [x[1] for x in tail] == ["1.0000", "1.0000", "0.0000", "0.0000", "1.0000"]
    assert {x[2] for x in tail} == {"0.6000"}                  # the pump's fallback duty
