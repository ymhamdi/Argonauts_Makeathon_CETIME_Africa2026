"""Cross-check the ESP32 C signer against the Python verifier.

Build the host binary first (see firmware/esp32/sign_packet/host_test/build.sh), then:
    ARGO_HOST_SIGN=/path/to/host_sign pytest security/tests/test_esp32_host.py
Skipped when ARGO_HOST_SIGN is not set.
"""
import os
import subprocess

import pytest
from nacl.signing import SigningKey

from argosec.envelope import verify_envelope
from argosec.keys import Keyring

BIN = os.environ.get("ARGO_HOST_SIGN")
pytestmark = pytest.mark.skipif(not BIN, reason="ARGO_HOST_SIGN not set (C host binary not built)")


def run(nvs, machine="heater_1", n=3):
    env = dict(os.environ, ARGO_NVS=str(nvs))
    p = subprocess.run([BIN, machine, str(n)], env=env, capture_output=True, text=True, timeout=30)
    assert p.returncode == 0, p.stderr
    return [line for line in p.stdout.splitlines() if line]


def test_c_envelopes_verify_and_seq_survives_reboot(tmp_path):
    sk = SigningKey.generate()
    nvs = tmp_path / "nvs.txt"
    nvs.write_text(f"kid=esp32-07\nsource=measured\nseed={bytes(sk).hex()}\n")
    ring = Keyring({"esp32-07": sk.verify_key})

    first = [verify_envelope(e, ring) for e in run(nvs, n=3)]
    second = [verify_envelope(e, ring) for e in run(nvs, n=2)]  # "reboot"

    seqs = [v.seq for v in first + second]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs), seqs
    assert second[0].seq > first[-1].seq
    assert all(v.kid == "esp32-07" and v.machine == "heater_1" for v in first + second)
    # exotic float formatting and an escaped key survive the round trip
    assert first[0].values == {"P_heater": 301.5, "duty": 0.85, "cutoff_tripped": False}
    assert first[-1].values["cutoff_tripped"] is True
    assert first[-1].values['we"ird\\'] == 0.001
    assert first[0].ts == 1763028000123
    assert all(v.source == "measured" for v in first + second)


def test_c_refuses_missing_or_bad_source(tmp_path):
    sk = SigningKey.generate()
    for line in ("", "source=imagined\n"):
        nvs = tmp_path / "nvs.txt"
        nvs.write_text(f"kid=esp32-07\n{line}seed={bytes(sk).hex()}\n")
        env = dict(os.environ, ARGO_NVS=str(nvs))
        p = subprocess.run([BIN, "heater_1", "1"], env=env, capture_output=True, text=True, timeout=30)
        assert p.returncode != 0 and p.stdout == ""


def test_c_rejects_unprovisioned(tmp_path):
    env = dict(os.environ, ARGO_NVS=str(tmp_path / "missing.txt"))
    p = subprocess.run([BIN, "heater_1", "1"], env=env, capture_output=True, text=True, timeout=30)
    assert p.returncode != 0 and p.stdout == ""
