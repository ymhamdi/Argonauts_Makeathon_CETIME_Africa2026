import base64
import json

import pytest
from nacl.signing import SigningKey

from argosec.envelope import EnvelopeError, make_body, sign_envelope, verify_envelope
from argosec.keys import Keyring


@pytest.fixture
def k1():
    return SigningKey.generate()


@pytest.fixture
def ring(k1):
    return Keyring({"esp32-01": k1.verify_key})


def env(k, kid="esp32-01", device=None, seq=1, values=None):
    body = make_body(device or kid, "heater_1", seq, 1763028000123, values or {"P_heater": 301.5, "duty": 0.85})
    return sign_envelope(body, kid, k)


def reason(raw, ring):
    with pytest.raises(EnvelopeError) as e:
        verify_envelope(raw, ring)
    return e.value.reason


def test_sign_verify_roundtrip(k1, ring):
    v = verify_envelope(env(k1), ring)
    assert v.kid == "esp32-01" and v.machine == "heater_1" and v.seq == 1
    assert v.values == {"P_heater": 301.5, "duty": 0.85}


def test_signature_is_over_exact_body_bytes(k1, ring):
    # Body with odd float formatting / key order still verifies: we never re-serialise.
    body = '{"values":{"duty":8.5e-1,"P_heater":301.50000},"source":"measured","ts":1763028000123,"seq":7,"machine":"heater_1","device":"esp32-01"}'
    v = verify_envelope(sign_envelope(body, "esp32-01", k1), ring)
    assert v.body_str == body and v.values["duty"] == 0.85


def test_wrong_key_rejected(ring):
    other = SigningKey.generate()
    assert reason(env(other), ring) == "bad_sig"


def test_unknown_kid_rejected(k1, ring):
    assert reason(env(k1, kid="esp32-99"), ring) == "unknown_kid"


def test_tampered_body_rejected(k1, ring):
    e = json.loads(env(k1))
    e["body"] = e["body"].replace("301.5", "999.9")
    assert reason(json.dumps(e), ring) == "bad_sig"


def test_kid_must_match_device(k1, ring):
    assert reason(env(k1, device="esp32-02"), ring) == "kid_mismatch"


@pytest.mark.parametrize("raw", [b"not json", b"[]", b'{"v":2}', b'{"v":1,"kid":1,"body":"x","sig":"y"}'])
def test_malformed(raw, ring):
    assert reason(raw, ring) == "malformed"


def test_garbage_sig(k1, ring):
    e = json.loads(env(k1))
    e["sig"] = "!!notbase64!!"
    assert reason(json.dumps(e), ring) == "bad_sig"
    e["sig"] = base64.b64encode(b"short").decode()
    assert reason(json.dumps(e), ring) == "bad_sig"


def test_nan_value_rejected_even_if_signed(k1, ring):
    body = '{"device":"esp32-01","machine":"heater_1","seq":1,"ts":1,"source":"measured","values":{"P_heater":NaN}}'
    assert reason(sign_envelope(body, "esp32-01", k1), ring) == "malformed"


def test_revoked_key_not_in_keyring(tmp_path, k1):
    p = tmp_path / "devices.json"
    pub = base64.b64encode(bytes(k1.verify_key)).decode()
    p.write_text(json.dumps({"version": 1, "devices": {"esp32-01": {"pubkey": pub, "revoked": True}}}))
    assert reason(env(k1), Keyring.from_devices_json(p)) == "unknown_kid"


def test_bool_values_accepted_long_strings_not(k1, ring):
    """Bools (cutoff_tripped) and short strings (heartbeat mode) pass the envelope; which
    names/types a machine may send is the gateway's check (check_values / heartbeat)."""
    v = verify_envelope(env(k1, values={"cutoff_tripped": True, "P_heater": None}), ring)
    assert v.values == {"cutoff_tripped": True, "P_heater": None}
    assert verify_envelope(env(k1, values={"mode": "local_fallback"}), ring).values == {"mode": "local_fallback"}
    assert reason(env(k1, values={"mode": "x" * 33}), ring) == "malformed"
    assert reason(env(k1, values={"P_heater": [301]}), ring) == "malformed"
