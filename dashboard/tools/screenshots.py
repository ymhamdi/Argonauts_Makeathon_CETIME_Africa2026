#!/usr/bin/env python3
"""Screenshots of the running dashboard, one PNG per screen, with headless Edge or Chrome
(DevTools protocol, standard library only).

    python dashboard/tools/screenshots.py --out docs/runs/2026-11-17 [--screens vue,preuve] [--size 1920x1080]

The page is loaded, given --wait seconds to receive the live data over its WebSocket,
then captured. The dashboard must be running (python scripts/demo.py dashboard start).
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

BROWSERS = [r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            "msedge", "google-chrome", "chromium", "chrome"]
SCREENS = ["vue", "preuve", "tuyau", "alertes", "ia", "jumeau", "machines", "site"]


def browser() -> str:
    for b in BROWSERS:
        if Path(b).exists() or shutil.which(b):
            return b if Path(b).exists() else shutil.which(b)
    sys.exit("no Edge / Chrome found")


class CDP:
    """Minimal WebSocket client (masked frames) for the DevTools protocol."""

    def __init__(self, ws_url: str):
        host_port, path = ws_url.removeprefix("ws://").split("/", 1)
        host, port = host_port.split(":")
        self.s = socket.create_connection((host, int(port)), timeout=30)
        key = base64.b64encode(os.urandom(16)).decode()
        self.s.sendall((f"GET /{path} HTTP/1.1\r\nHost: {host_port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                        f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            buf += self.s.recv(4096)
        self.rest = buf.split(b"\r\n\r\n", 1)[1]
        self.n = 0

    def _recv(self, n: int) -> bytes:
        while len(self.rest) < n:
            chunk = self.s.recv(1 << 16)
            if not chunk:
                raise ConnectionError("closed")
            self.rest += chunk
        out, self.rest = self.rest[:n], self.rest[n:]
        return out

    def _frame(self) -> bytes:
        data = b""
        while True:
            b1, b2 = self._recv(2)
            n = b2 & 0x7F
            if n == 126:
                n = struct.unpack("!H", self._recv(2))[0]
            elif n == 127:
                n = struct.unpack("!Q", self._recv(8))[0]
            data += self._recv(n)
            if b1 & 0x80:
                return data

    def call(self, method: str, **params):
        self.n += 1
        payload = json.dumps({"id": self.n, "method": method, "params": params}).encode()
        mask = os.urandom(4)
        n = len(payload)
        head = struct.pack("!B", 0x81) + (struct.pack("!B", 0x80 | n) if n < 126 else struct.pack("!BH", 0x80 | 126, n))
        self.s.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))
        while True:
            msg = json.loads(self._frame())
            if msg.get("id") == self.n:
                if "error" in msg:
                    raise RuntimeError(msg["error"])
                return msg.get("result", {})


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default="http://localhost:8080/")
    ap.add_argument("--out", required=True)
    ap.add_argument("--screens", default=",".join(SCREENS))
    ap.add_argument("--size", default="1920x1080")
    ap.add_argument("--wait", type=float, default=6.0)
    ap.add_argument("--prefix", default="")
    a = ap.parse_args(argv)
    w, h = (int(x) for x in a.size.split("x"))
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    port = 9300 + os.getpid() % 500
    prof = tempfile.mkdtemp(prefix="argodash-shot-")
    p = subprocess.Popen([browser(), "--headless=new", "--disable-gpu", "--hide-scrollbars", f"--remote-debugging-port={port}",
                          f"--user-data-dir={prof}", f"--window-size={w},{h}", "about:blank"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(50):
            try:
                tabs = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=2).read())
                page = next(t for t in tabs if t.get("type") == "page")
                break
            except Exception:  # noqa: BLE001 - browser still starting
                time.sleep(0.3)
        else:
            sys.exit("browser did not start")
        c = CDP(page["webSocketDebuggerUrl"])
        c.call("Emulation.setDeviceMetricsOverride", width=w, height=h, deviceScaleFactor=1, mobile=False)
        for name in a.screens.split(","):
            c.call("Page.navigate", url=f"{a.url.split('#')[0]}#{name}")
            time.sleep(a.wait)
            png = base64.b64decode(c.call("Page.captureScreenshot", format="png")["data"])
            f = out / f"{a.prefix}{name}.png"
            f.write_bytes(png)
            print(f"{f} ({len(png) // 1024} KB)")
            c.call("Page.navigate", url="about:blank")
    finally:
        p.terminate()
        try:
            p.wait(10)
        except subprocess.TimeoutExpired:
            p.kill()
        shutil.rmtree(prof, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
