#!/usr/bin/env python3
"""Hardware bring-up helper: what each ESP32 sends, checked like the gateway does.

    python scripts/watch_devices.py                 # live table, refreshed every 2 s (Ctrl+C to quit)
    python scripts/watch_devices.py --kid esp32-01  # one board, with its last packet
    python scripts/watch_devices.py --for 30        # watch 30 s, print one summary, exit 0 only if all OK

Per device (esp32-01 / 02 / 03): last message (age, machine, telemetry or heartbeat),
Ed25519 signature OK/FAIL against security/devices.json, last sequence number, gaps
(lost packets) and replays/reordering, and the clock skew of the signed `ts` against
this laptop: |skew| > 2 s means SNTP is not synced (> 5 min and the gateway rejects
everything as clock_skew). Also shows what the gateway rejected for that device.
Subscribes as the read-only `devwatch` NATS user (the only reader of raw *.telemetry
besides the gateway): it never interferes with the gateway.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import demolib as L  # noqa: E402

L.ensure_venv()
from argosec.envelope import EnvelopeError, verify_envelope  # noqa: E402
from argosec.keys import Keyring  # noqa: E402
from argosec.siteconfig import device_machines, load_site  # noqa: E402

SKEW_WARN_MS = 2000
SKEW_REJECT_MS = 300_000


class Device:
    def __init__(self, kid: str, machines: list[str]):
        self.kid, self.machines = kid, machines
        self.n = self.sig_ok = self.sig_fail = self.gaps = self.lost = self.replays = self.reorder = 0
        self.last_seq: int | None = None
        self.seen: set[int] = set()
        self.last_t: float | None = None
        self.last_what = ""
        self.skew_ms: int | None = None
        self.max_skew_ms = 0
        self.rejects: dict[str, int] = {}
        self.last_body = ""
        self.mode: str | None = None

    def packet(self, t: float, subject: str, raw: bytes, ring: Keyring) -> None:
        kind = subject.rsplit(".", 1)[-1]
        self.n += 1
        self.last_t = t
        try:
            v = verify_envelope(raw, ring)
        except EnvelopeError as e:
            self.sig_fail += 1
            self.last_what = f"{subject.split('.')[2]} {kind}: REJECTED {e.reason}"
            return
        self.sig_ok += 1
        b = v.body
        self.last_body = v.body_str
        self.last_what = f"{b['machine']} {kind}"
        if kind == "heartbeat" and "mode" in b["values"]:
            self.mode = b["values"]["mode"]
        self.skew_ms = int(b["ts"] - t * 1000)
        self.max_skew_ms = max(self.max_skew_ms, abs(self.skew_ms))
        seq = b["seq"]
        if seq in self.seen:
            self.replays += 1
        elif self.last_seq is not None and seq < self.last_seq:
            self.reorder += 1
        elif self.last_seq is not None and seq > self.last_seq + 1:
            self.gaps += 1
            self.lost += seq - self.last_seq - 1
        self.seen.add(seq)
        if len(self.seen) > 512:
            self.seen = set(sorted(self.seen)[-256:])
        self.last_seq = seq if self.last_seq is None else max(self.last_seq, seq)

    def problems(self, now: float) -> list[str]:
        p = []
        if self.last_t is None:
            return ["never seen"]
        if now - self.last_t > 15:
            p.append(f"silent {now - self.last_t:.0f} s (gateway: offline)")
        if self.sig_fail:
            p.append(f"{self.sig_fail} bad signatures (wrong key? re-provision NVS)")
        if self.skew_ms is not None and abs(self.skew_ms) > SKEW_REJECT_MS:
            p.append("clock off by > 5 min: SNTP not synced, gateway rejects (clock_skew)")
        elif self.skew_ms is not None and abs(self.skew_ms) > SKEW_WARN_MS:
            p.append(f"clock skew {self.skew_ms / 1000:+.1f} s: check SNTP")
        if self.replays:
            p.append(f"{self.replays} replayed seq (NVS seq counter reset?)")
        return p


def render(devs: dict[str, Device], now: float, detail: str | None) -> str:
    lines = [f"ARGONAUTS devices  {time.strftime('%H:%M:%S')}  (laptop clock; Ctrl+C to quit)", ""]
    lines.append(f"{'device':9} {'last msg':>8}  {'what':30} {'sig ok/FAIL':>11} {'seq':>8} {'gaps(lost)':>10} "
                 f"{'replay':>6} {'skew':>8}  mode")
    for kid, d in devs.items():
        age = f"{now - d.last_t:.0f}s ago" if d.last_t else "never"
        skew = f"{d.skew_ms / 1000:+.2f}s" if d.skew_ms is not None else "-"
        lines.append(f"{kid:9} {age:>8}  {d.last_what[:30]:30} {d.sig_ok:>5}/{d.sig_fail:<5} "
                     f"{d.last_seq if d.last_seq is not None else '-':>8} {f'{d.gaps}({d.lost})':>10} "
                     f"{d.replays + d.reorder:>6} {skew:>8}  {d.mode or '-'}")
        for prob in d.problems(now):
            lines.append(f"{'':9}   ! {prob}")
        if d.rejects:
            lines.append(f"{'':9}   gateway rejected: " + ", ".join(f"{k} x{v}" for k, v in sorted(d.rejects.items())))
    if detail and devs.get(detail) and devs[detail].last_body:
        lines += ["", f"last signed body of {detail}:", devs[detail].last_body]
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--kid", help="only this device (and show its last signed body)")
    ap.add_argument("--for", dest="duration", type=float, help="watch N seconds, print a summary, exit")
    a = ap.parse_args(argv)
    dep = load_site(L.ROOT / L.ENV.get("SITE_JSON", "contract/site.example.json"))
    ring = Keyring.from_devices_json(L.ROOT / L.ENV.get("DEVICES_JSON", "security/devices.json"))
    devs = {kid: Device(kid, ms) for kid, ms in sorted(device_machines(dep).items()) if not a.kid or kid == a.kid}
    obs = L.Observer(tuple(f"argonauts.{s}.{x}" for s in [site["id"] for site in dep["sites"]] for x in
                           ("*.telemetry", "*.heartbeat", "security.reject")), user="devwatch")
    done, start = 0, time.time()
    try:
        while True:
            with obs.cv:
                new = obs.msgs[done:]
                done = len(obs.msgs)
            for t, subj, data in new:
                if subj.endswith("security.reject"):
                    if isinstance(data, dict) and data.get("kid") in devs:
                        r = devs[data["kid"]].rejects
                        r[data.get("reason", "?")] = r.get(data.get("reason", "?"), 0) + 1
                    continue
                kid = data.get("kid") if isinstance(data, dict) else None
                if kid in devs:
                    devs[kid].packet(t, subj, _raw(data), ring)
            now = time.time()
            if a.duration is None:
                os.system("cls" if os.name == "nt" else "clear")
                print(render(devs, now, a.kid), flush=True)
                time.sleep(2)
            elif now - start >= a.duration:
                print(render(devs, now, a.kid))
                bad = [k for k, d in devs.items() if d.problems(now)]
                print(("PASS  all devices healthy" if not bad else f"FAIL  check {', '.join(bad)}"))
                return 0 if not bad else 1
            else:
                time.sleep(0.5)
    except KeyboardInterrupt:
        return 0
    finally:
        obs.close()


def _raw(env: dict) -> bytes:
    """Re-encode the envelope: `body` is a string, so its exact signed bytes are kept."""
    return json.dumps(env).encode()


if __name__ == "__main__":
    sys.exit(main())
