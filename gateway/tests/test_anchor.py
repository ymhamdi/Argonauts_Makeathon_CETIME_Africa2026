import pytest
from hiero_sdk_python import PrivateKey

from argogw.aggregator import anchor_message
from argogw.anchor import MAX_MESSAGE, load_ecdsa_key


@pytest.fixture(scope="module")
def ecdsa():
    return PrivateKey.generate_ecdsa()


def pub(k):
    return k.public_key().to_string()


def test_raw_hex_and_0x_parsed_as_ecdsa(ecdsa):
    raw = ecdsa.to_string_ecdsa_raw()
    assert pub(load_ecdsa_key(raw)) == pub(ecdsa)
    assert pub(load_ecdsa_key("0x" + raw)) == pub(ecdsa)
    assert pub(load_ecdsa_key(f"  {raw}\n")) == pub(ecdsa)
    # the generic SDK parser would silently produce a DIFFERENT (Ed25519) key here
    with pytest.warns(UserWarning, match="Ed25519"):
        assert PrivateKey.from_string(raw).public_key().to_string() != pub(ecdsa)


def test_der_accepted(ecdsa):
    assert pub(load_ecdsa_key(ecdsa.to_string_der())) == pub(ecdsa)


def test_ed25519_der_rejected():
    ed = PrivateKey.generate_ed25519()
    with pytest.raises(ValueError, match="not an ECDSA"):
        load_ecdsa_key(ed.to_string_der())


def test_errors_do_not_echo_the_key():
    secret = "zz" + "ab" * 40
    with pytest.raises(ValueError) as e:
        load_ecdsa_key(secret)
    assert secret not in str(e.value)


def test_anchor_message_fits_one_chunk():
    b = {"site": "site1", "batch_id": "site1:1763028000", "period_start": 1763028000,
         "period_end": 1763028900, "n": 5, "root": "ab" * 32, "prev_root": "cd" * 32}
    assert len(anchor_message(b)) < MAX_MESSAGE
