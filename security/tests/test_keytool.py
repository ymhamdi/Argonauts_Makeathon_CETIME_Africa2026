import json

import keytool
from argosec.envelope import make_body, sign_envelope, verify_envelope
from argosec.keys import Keyring, load_signing_key


def run(tmp_path, *args):
    return keytool.main(["--devices", str(tmp_path / "devices.json"),
                         "--keys-dir", str(tmp_path / "keys"), *args])


def test_gen_sign_verify_and_no_secret_printed(tmp_path, capsys):
    assert run(tmp_path, "gen", "esp32-01") == 0
    out = capsys.readouterr().out
    seed_b64 = (tmp_path / "keys" / "esp32-01.key").read_text().strip()
    assert seed_b64 not in out
    sk = load_signing_key("esp32-01", tmp_path / "keys")
    ring = Keyring.from_devices_json(tmp_path / "devices.json")
    raw = sign_envelope(make_body("esp32-01", "heater_1", 1, 1, {}), "esp32-01", sk)
    assert verify_envelope(raw, ring).kid == "esp32-01"
    assert "seed" not in json.loads((tmp_path / "devices.json").read_text())["devices"]["esp32-01"]


def test_gen_refuses_overwrite_without_rotate(tmp_path):
    assert run(tmp_path, "gen", "esp32-01") == 0
    before = (tmp_path / "devices.json").read_text()
    assert run(tmp_path, "gen", "esp32-01") == 1
    assert (tmp_path / "devices.json").read_text() == before
    assert run(tmp_path, "gen", "esp32-01", "--rotate") == 0
    assert (tmp_path / "devices.json").read_text() != before


def test_nvs_csv(tmp_path):
    run(tmp_path, "gen", "esp32-02")
    assert run(tmp_path, "nvs", "esp32-02") == 0
    lines = (tmp_path / "keys" / "esp32-02.nvs.csv").read_text().splitlines()
    assert lines[1] == "argonauts,namespace,,"
    assert lines[2] == "kid,data,string,esp32-02"
    assert lines[3].startswith("seed,data,hex2bin,") and len(lines[3].split(",")[3]) == 64


def test_revoke(tmp_path):
    run(tmp_path, "gen", "esp32-01")
    assert run(tmp_path, "revoke", "esp32-01") == 0
    assert "esp32-01" not in Keyring.from_devices_json(tmp_path / "devices.json")
