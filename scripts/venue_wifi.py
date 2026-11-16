#!/usr/bin/env python3
"""New WiFi at the venue: point the TLS certificate at the laptop's new LAN IP.

    python scripts/venue_wifi.py              # detect IP, update infra/.env, new server cert, restart NATS, check
    python scripts/venue_wifi.py --ip 10.0.0.7
    python scripts/venue_wifi.py --dry-run    # only show what would change

1. finds the laptop's IPv4 on the interface that has a default gateway (the WiFi);
2. writes NATS_HOSTS=localhost,nats,127.0.0.1,<ip> into infra/.env (no other line touched,
   nothing secret printed);
3. regenerates the NATS server certificate with that IP in its SAN (infra/gen-certs.sh).
   The CA is kept, so the ESP32s keep trusting the server: no CA re-flash;
4. restarts NATS (container or native process) and checks MQTT/TLS on <ip>:8883 exactly
   like an ESP32 does (CA + IP SAN);
5. prints what to change on each ESP32 and the Windows/venue checks.
"""
from __future__ import annotations

import argparse
import hashlib
import ipaddress
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import demolib as L  # noqa: E402

L.ensure_venv()
ENV_FILE = L.ROOT / "infra" / ".env"
CA = L.ROOT / "infra" / "nats" / "certs" / "ca.pem"
BASE_HOSTS = ["localhost", "nats", "127.0.0.1"]


def detect_ip() -> tuple[str | None, str]:
    """(IPv4, interface description) of the interface with a default gateway."""
    if os.name == "nt":
        ps = ("Get-NetIPConfiguration | Where-Object { $_.IPv4DefaultGateway -ne $null -and "
              "$_.NetAdapter.Status -eq 'Up' } | ForEach-Object { \"$($_.IPv4Address.IPAddress)|$($_.InterfaceAlias)\" }")
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=30)
        cands = []
        for line in r.stdout.splitlines():
            ip, _, alias = line.strip().partition("|")
            try:
                a = ipaddress.IPv4Address(ip.split()[0])
            except (ValueError, IndexError):
                continue
            if a.is_private and not a.is_link_local and "vEthernet" not in alias and "WSL" not in alias:
                cands.append((0 if re.search(r"wi-?fi|wlan|wireless", alias, re.I) else 1, str(a), alias))
        if cands:
            _, ip, alias = sorted(cands)[0]
            return ip, alias
    try:  # fallback: the source address of the default route (no packet is sent)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))
            return s.getsockname()[0], "default route"
    except OSError:
        return None, ""


def wifi_ssid() -> str:
    if os.name != "nt":
        return "?"
    r = subprocess.run(["netsh", "wlan", "show", "interfaces"], capture_output=True, text=True, errors="replace")
    m = re.search(r"^\s*SSID\s*:\s*(.+)$", r.stdout, re.M)
    return m.group(1).strip() if m else "?"


def network_profile(alias: str) -> str:
    if os.name != "nt":
        return "?"
    r = subprocess.run(["powershell", "-NoProfile", "-Command",
                        f"(Get-NetConnectionProfile -InterfaceAlias '{alias}' -ErrorAction SilentlyContinue).NetworkCategory"],
                       capture_output=True, text=True, timeout=30)
    return r.stdout.strip() or "?"


def set_env_line(key: str, value: str) -> str | None:
    """Replace (or append) KEY=value in infra/.env; returns the old value."""
    text = ENV_FILE.read_text(encoding="utf-8")
    m = re.search(rf"^{key}=(.*)$", text, re.M)
    old = m.group(1).strip() if m else None
    text = re.sub(rf"^{key}=.*$", f"{key}={value}", text, flags=re.M) if m else text.rstrip("\n") + f"\n{key}={value}\n"
    tmp = ENV_FILE.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(tmp, ENV_FILE)
    return old


def find_sh() -> str | None:
    for c in (shutil.which("sh"), r"C:\Program Files\Git\bin\sh.exe", r"C:\Program Files\Git\usr\bin\sh.exe"):
        if c and Path(c).exists():
            return c
    return None


def fingerprint(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()[:16] if p.exists() else "-"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ip", help="use this IPv4 instead of detecting it")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    R = L.Results()
    ip, alias = (a.ip, "given") if a.ip else detect_ip()
    if not R.check(ip is not None, "laptop LAN IP", f"{ip} on {alias} (WiFi SSID: {wifi_ssid()})"):
        return 1
    hosts = ",".join(BASE_HOSTS + [ip])
    if a.dry_run:
        print(f"would set NATS_HOSTS={hosts}, regenerate infra/nats/certs/server.pem, restart NATS")
        return 0
    old = set_env_line("NATS_HOSTS", hosts)
    R.check(True, "infra/.env updated", f"NATS_HOSTS: {old} -> {hosts}")
    sh = find_sh()
    ca_before = fingerprint(CA)
    if not R.check(sh is not None, "sh + openssl (Git for Windows)", sh or "install Git for Windows"):
        return 1
    r = subprocess.run([sh, str(L.ROOT / "infra" / "gen-certs.sh")], capture_output=True, text=True,
                       env={**os.environ, "NATS_HOSTS": hosts, "MSYS_NO_PATHCONV": "1"})
    R.check(r.returncode == 0, "server certificate regenerated", f"SAN: {hosts}" if r.returncode == 0 else r.stderr[-300:])
    R.check(fingerprint(CA) == ca_before, "CA unchanged (ESP32s keep trusting the server)", f"ca.pem {fingerprint(CA)}")

    native = L.native_nats_pid()
    if native:
        L.kill("nats-native") or subprocess.run(["taskkill", "/PID", str(native), "/F"], capture_output=True)
        n = L.NATIVE_NATS.parent
        L.spawn("nats-native", [str(L.NATIVE_NATS), "-c", "nats.conf", "-sd", str(n / "jetstream")],
                cwd=L.ROOT / "infra" / "nats")
        time.sleep(2)
        R.check(L.native_nats_pid() is not None, "native NATS restarted with the new certificate")
    else:
        rr = L.compose("restart", "nats")
        for _ in range(30):
            if "healthy" in L.container_health("nats"):
                break
            time.sleep(1)
        R.check(rr.returncode == 0 and "healthy" in L.container_health("nats"), "NATS container restarted")
    if L.pid_of("gateway"):
        R.info("the gateway reconnects to NATS by itself")

    lan_ok = L.tls_port_ok(ip, 8883)
    R.check(lan_ok, f"MQTT/TLS on {ip}:8883 with CA + IP check (what an ESP32 does)",
            "" if lan_ok else "not reachable on the LAN IP: see 'Windows' below")
    prof = network_profile(alias)
    print(f"""
=== ESP32s (esp32-01, esp32-02, esp32-03) ===
  CHANGE   WiFi SSID / password      -> the venue network ({wifi_ssid()})
  CHANGE   MQTT broker URI           -> mqtts://{ip}:8883
  keep     MQTT user / password      -> the kid (esp32-0N) / NATS_PASS_ESP32_0N in infra/.env (unchanged)
  keep     CA certificate            -> infra/nats/certs/ca.pem (unchanged, fingerprint {fingerprint(CA)})
  keep     signing key / seq in NVS  -> unchanged (never re-flash the NVS partition: seq would restart)
  If the broker URI / WiFi are compiled in (menuconfig / #define): rebuild + `idf.py flash app` only
  (NOT the nvs partition). If they are in NVS or a config portal: just set them there and reboot.
  SNTP: if the venue WiFi has NO internet, pool.ntp.org fails -> every packet is rejected as
  clock_skew. Then set the ESP32 SNTP server to {ip} and make this laptop a time server
  (admin PowerShell, once):
    w32tm /config /manualpeerlist:"time.windows.com" /syncfromflags:manual /reliable:yes /update
    reg add HKLM\\SYSTEM\\CurrentControlSet\\Services\\W32Time\\TimeProviders\\NtpServer /v Enabled /t REG_DWORD /d 1 /f
    Restart-Service w32time; New-NetFirewallRule -DisplayName "ARGONAUTS NTP" -Direction Inbound -Protocol UDP -LocalPort 123 -Action Allow
  Check: python scripts/watch_devices.py  (signature OK, seq, gaps, clock skew per board)

=== Windows / venue ===
  network profile of {alias}: {prof}{'  <- Public: inbound connections are blocked unless a rule allows them' if prof == 'Public' else ''}
  firewall (admin PowerShell, once):
    New-NetFirewallRule -DisplayName "ARGONAUTS MQTT 8883" -Direction Inbound -Protocol TCP -LocalPort 8883 -Action Allow -Profile Any
  NATS in Docker (WSL NAT mode) is NOT reachable from the WiFi: use `python scripts/demo.py start --native-nats`
  or WSL mirrored networking (docs/run.md).
  Client isolation: some venue WiFis block device-to-device traffic. If {ip}:8883 is unreachable from a
  phone on the same WiFi, use a phone hotspot or a travel router for the laptop + boards.
""")
    return 0 if R.ok else 1


if __name__ == "__main__":
    sys.exit(main())
