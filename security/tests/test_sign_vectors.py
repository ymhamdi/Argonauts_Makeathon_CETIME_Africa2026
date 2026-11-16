"""C <-> Python signing test vectors (firmware/esp32/sign_packet/test_vectors).

Python side always; C side when the host binary is built:
    sh firmware/esp32/sign_packet/host_test/build.sh
    ARGO_HOST_VECTORS=firmware/esp32/sign_packet/host_test/host_vectors pytest security/tests/test_sign_vectors.py
"""
import base64
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from nacl.signing import SigningKey, VerifyKey

from argosec.envelope import make_body, sign_envelope, verify_envelope
from argosec.keys import Keyring
from argosec.siteconfig import CONTRACT_DIR, check_heartbeat_values, check_values, load_site, machine_index

VEC_DIR = Path(__file__).resolve().parents[2] / "firmware" / "esp32" / "sign_packet" / "test_vectors"
DATA = json.loads((VEC_DIR / "vectors.json").read_text(encoding="utf-8"))
VECTORS = DATA["vectors"]
IDS = [v["name"] for v in VECTORS]


@pytest.mark.parametrize("v", VECTORS, ids=IDS)
def test_python_reproduces_every_vector(v):
    sk = SigningKey(bytes.fromhex(v["seed_hex"]))
    assert base64.b64encode(bytes(sk.verify_key)).decode() == v["pubkey_b64"]
    if v["python_make_body"]:
        assert make_body(v["kid"], v["machine"], v["seq"], v["ts"], json.loads(v["values_json"]),
                         v["source"]) == v["body"]
    # same body bytes -> same signature -> same envelope bytes
    assert sk.sign(v["body"].encode()).signature == base64.b64decode(v["sig_b64"])
    assert sign_envelope(v["body"], v["kid"], sk).decode() == v["envelope"]
    ok = verify_envelope(v["envelope"], Keyring({v["kid"]: VerifyKey(base64.b64decode(v["pubkey_b64"]))}))
    assert ok.source == v["source"] and ok.seq == v["seq"]


def test_vectors_cover_the_contract():
    assert {v["source"] for v in VECTORS} == {"measured", "simulated"}
    idx = machine_index(load_site(CONTRACT_DIR / "site.example.json"))
    for v in VECTORS:  # every vector is a reading the gateway accepts (names, units, kid binding)
        m = idx[v["machine"]]
        assert m["device"] == v["kid"] and m["source"] == v["source"], v["name"]
        values = json.loads(v["values_json"])
        check = check_heartbeat_values(values) if v["name"].startswith("heartbeat") else \
            check_values(m["var_specs"], values)
        assert check is None, v["name"]
    assert any("true" in v["values_json"] for v in VECTORS) and any("false" in v["values_json"] for v in VECTORS)
    assert any(v["seq"] > 2**32 for v in VECTORS) and any(v["values_json"] == '{"mode":"remote"}' for v in VECTORS)
    assert any(not v["python_make_body"] for v in VECTORS)  # C float formatting, same signature
    real = json.loads((Path(__file__).resolve().parents[1] / "devices.json").read_text())["devices"]
    assert not {v["pubkey_b64"] for v in VECTORS} & {d["pubkey"] for d in real.values()}  # test-only keys


def test_generated_files_up_to_date():
    gen = VEC_DIR / "gen_vectors.py"
    p = subprocess.run([sys.executable, str(gen), "--check"], capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stderr


BIN = os.environ.get("ARGO_HOST_VECTORS")


@pytest.mark.skipif(not BIN, reason="ARGO_HOST_VECTORS not set (C host binary not built)")
def test_c_produces_identical_envelopes():
    p = subprocess.run([BIN], capture_output=True, text=True, timeout=30)
    assert p.returncode == 0, p.stdout + p.stderr
    envs = [line[4:] for line in p.stdout.splitlines() if line.startswith("ENV ")]
    assert envs == [v["envelope"] for v in VECTORS]
    assert f"{len(VECTORS)}/{len(VECTORS)} vectors match" in p.stdout
