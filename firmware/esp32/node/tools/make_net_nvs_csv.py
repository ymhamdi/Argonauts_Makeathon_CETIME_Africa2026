#!/usr/bin/env python3
"""NVS CSV for an ESP32 node's network settings (namespace "net"), merged with the signing
identity that security/keytool.py nvs <kid> writes (namespace "argonauts"), so ONE NVS image
holds both. Output in security/keys/ (gitignored, like the key): never commit it, delete it
after flashing. Nothing secret is printed.

    python security/keytool.py nvs esp32-01                         # kid, source, seed
    python firmware/esp32/node/tools/make_net_nvs_csv.py esp32-01 --ssid ARGONAUTS --broker 192.168.1.20
        # WiFi password: asked (no echo) or $ARGO_WIFI_PASS; MQTT password: NATS_PASS_ESP32_01 of infra/.env;
        # CA: infra/nats/certs/ca.pem
    python $IDF_PATH/components/nvs_flash/nvs_partition_generator/nvs_partition_gen.py \\
           generate security/keys/esp32-01-all.nvs.csv security/keys/esp32-01-nvs.bin 0x6000
    esptool.py --port COM5 write_flash 0x9000 security/keys/esp32-01-nvs.bin
    # then delete security/keys/esp32-01*.csv and *.bin
"""
from __future__ import annotations

import argparse
import getpass
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]


def env_value(env_file: Path, key: str) -> str | None:
    if not env_file.exists():
        return None
    for line in env_file.read_text(encoding="utf-8").splitlines():
        if line.strip().startswith(key + "="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    return None


def csv_escape(v: str) -> str:
    if any(c in v for c in ',"\n'):
        return '"' + v.replace('"', '""') + '"'
    return v


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("kid", choices=("esp32-01", "esp32-02"))
    ap.add_argument("--ssid", required=True)
    ap.add_argument("--broker", required=True, help="laptop IP or host name (mqtts://<it>:8883)")
    ap.add_argument("--port", type=int, default=8883)
    ap.add_argument("--ca", type=Path, default=ROOT / "infra" / "nats" / "certs" / "ca.pem")
    ap.add_argument("--env", type=Path, default=ROOT / "infra" / ".env")
    ap.add_argument("--ntp", default="", help="SNTP server (default on the board: pool.ntp.org)")
    ap.add_argument("--cop", default="", help="chiller COP_nominal for esp32-02 (default 0.7)")
    ap.add_argument("--keys-dir", type=Path, default=ROOT / "security" / "keys")
    a = ap.parse_args()

    mqtt_key = "NATS_PASS_" + a.kid.upper().replace("-", "_")
    mqtt_pass = env_value(a.env, mqtt_key)
    if not mqtt_pass:
        print(f"{mqtt_key} not found in {a.env} (run infra/gen_auth.py on the laptop)", file=sys.stderr)
        return 1
    if not a.ca.exists():
        print(f"CA certificate {a.ca} missing (run infra/gen-certs.sh)", file=sys.stderr)
        return 1
    ca = a.ca.read_text(encoding="utf-8").strip() + "\n"
    if len(ca) >= 2048:
        print("CA certificate too long for the board's buffer (2048)", file=sys.stderr)
        return 1
    wifi_pass = os.environ.get("ARGO_WIFI_PASS") or getpass.getpass("WiFi password: ")
    rows = [("net", "namespace", "", ""),
            ("wifi_ssid", "data", "string", a.ssid), ("wifi_pass", "data", "string", wifi_pass),
            ("mqtt_uri", "data", "string", f"mqtts://{a.broker}:{a.port}"),
            ("mqtt_pass", "data", "string", mqtt_pass),
            ("ca_pem", "file", "string", str(a.ca.resolve()))]  # multi-line PEM: read from the file by nvs_partition_gen
    if a.ntp:
        rows.append(("ntp", "data", "string", a.ntp))
    if a.cop:
        rows.append(("cop", "data", "string", a.cop))

    a.keys_dir.mkdir(parents=True, exist_ok=True)
    ident = a.keys_dir / f"{a.kid}.nvs.csv"
    out = a.keys_dir / f"{a.kid}-all.nvs.csv"
    lines = ident.read_text(encoding="utf-8").splitlines() if ident.exists() else ["key,type,encoding,value"]
    if not ident.exists():
        print(f"note: {ident.name} not found: the image will have no signing key (run keytool.py nvs {a.kid})")
    lines += [",".join(csv_escape(x) for x in r) for r in rows]
    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    print(f"wrote {out} (namespaces: {'argonauts + ' if ident.exists() else ''}net; secrets not shown). "
          "Build the NVS image, flash it, then delete the CSV.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
