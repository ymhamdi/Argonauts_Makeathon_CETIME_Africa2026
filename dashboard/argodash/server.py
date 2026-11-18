"""HTTP + WebSocket server for the dashboard (standard library only, no new dependency).

GET /            the page (dashboard/web/)
GET /ws          WebSocket: {"t": "hello", contract, state, series, aas} on connect, then
                 {"t": "state", ...} (at most every 0.5 s when something changed) and
                 {"t": "pts", points: [[key, ts, values], ...]} for the charts
GET /api/state   the same state as JSON (debugging, screenshots)

Read-only: the browser never sends anything that reaches NATS, and it never receives a
password (the NATS password stays in this process).

Served on localhost by default. Then the Host header must be a loopback name (another name
pointing at 127.0.0.1 is DNS rebinding: a web page reading the dashboard as same-origin), and a
WebSocket upgrade with an Origin must come from the dashboard's own origin (Origin = Host), so
no other web page open in the laptop's browser can read the live state. Static files are served
from dashboard/web/ only (resolved path inside it, not a name prefix).
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import mimetypes
import struct
import time
from pathlib import Path
from urllib.parse import urlsplit

from .state import DashState

log = logging.getLogger("argodash")
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
STATIC_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                ".css": "text/css; charset=utf-8", ".woff2": "font/woff2", ".svg": "image/svg+xml",
                ".png": "image/png", ".txt": "text/plain; charset=utf-8", ".md": "text/plain; charset=utf-8"}
LOOPBACK_NAMES = {"localhost", "127.0.0.1", "[::1]"}


def host_name(host: str) -> str:
    """'localhost:8080' -> 'localhost', '[::1]:8080' -> '[::1]' (lower case)."""
    h = host.strip().lower()
    if h.startswith("["):
        return h[:h.find("]") + 1] if "]" in h else h
    return h.rsplit(":", 1)[0] if h.count(":") == 1 else h


def same_origin(hdr: dict) -> bool:
    """No Origin: not a browser (allowed). Else it must be http(s)://<the request's Host>."""
    origin = hdr.get("origin")
    if origin is None:
        return True
    u = urlsplit(origin)
    return u.scheme in ("http", "https") and bool(u.netloc) and u.netloc.lower() == hdr.get("host", "").strip().lower()


def contract_view(dep: dict, env: dict[str, str]) -> dict:
    """What the browser needs from site.json: sites, machines (type, variables with unit and
    kind, params, shared sensors, twin_of), pipes, the 55 degC bound, thresholds."""
    from argosec.siteconfig import machine_index, site_hash

    idx = machine_index(dep)
    machines = {}
    for m, i in idx.items():
        machines[m] = {"site": i["site"], "type": i["type"], "variant": i["variant"], "device": i["device"],
                       "twin_of": i["twin_of"], "shared": i["shared"], "meter": i["meter"],
                       "params": i["params"],
                       "variables": {v: {"unit": s["unit"], "kind": s.get("kind"), "optional": s.get("optional", False),
                                         "formula": s.get("formula")}
                                     for v, s in i["var_specs"].items()}}
    return {"version": dep.get("version"), "deployment": dep.get("deployment"), "hash": site_hash(dep),
            "sites": [{k: s.get(k) for k in ("id", "name", "source", "hardware", "divergence_thresholds",
                                              "drift_cusum")} for s in dep["sites"]],
            "machines": machines, "pipes": dep.get("pipes", []), "control": {k: v for k, v in dep.get("control", {}).items()
                                                                            if k != "description"},
            "hedera": {"topic": env.get("HEDERA_TOPIC_ID"), "network": env.get("HEDERA_NETWORK", "testnet")}}


class Hub:
    def __init__(self, state: DashState, web: Path, contract: dict, aas_loader, loopback_only: bool = True):
        self.state = state
        self.web = web.resolve()
        self.loopback_only = loopback_only          # False with --host 0.0.0.0 (LAN): any Host accepted
        self.contract = contract
        self.aas_loader = aas_loader
        self.clients: set[asyncio.StreamWriter] = set()
        self.dirty = asyncio.Event()

    def changed(self) -> None:
        self.dirty.set()

    # ------------------------------------------------------------------ push loop
    async def pusher(self) -> None:
        last_version = -1
        last_tick = 0.0
        while True:
            try:
                await asyncio.wait_for(self.dirty.wait(), timeout=1.0)
            except asyncio.TimeoutError:
                pass
            self.dirty.clear()
            pts = self.state.take_points()
            if pts and self.clients:
                await self.broadcast({"t": "pts", "points": [[k, t, v] for k, t, v in pts]})
            now = time.time()
            # the state also every 2 s even if unchanged: online/offline is a function of time
            if self.clients and (self.state.version != last_version or now - last_tick > 2):
                last_version, last_tick = self.state.version, now
                await self.broadcast({"t": "state", "state": self.state.summary()})
            await asyncio.sleep(0.5)

    async def broadcast(self, msg: dict) -> None:
        frame = ws_frame(json.dumps(msg, separators=(",", ":"), default=str).encode())
        for w in list(self.clients):
            try:
                w.write(frame)
                await asyncio.wait_for(w.drain(), 5)
            except (ConnectionError, asyncio.TimeoutError, RuntimeError):
                self.clients.discard(w)
                w.close()

    # ------------------------------------------------------------------ HTTP
    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 10)
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError, ConnectionError):
            writer.close()
            return
        lines = head.decode("latin-1").split("\r\n")
        try:
            method, target, _ = lines[0].split(" ", 2)
        except ValueError:
            writer.close()
            return
        hdr = {k.strip().lower(): v.strip() for k, _, v in (ln.partition(":") for ln in lines[1:] if ln)}
        path = target.split("?", 1)[0]
        if method != "GET":
            return await self.respond(writer, 405, b"read-only", "text/plain")
        if self.loopback_only and host_name(hdr.get("host", "")) not in LOOPBACK_NAMES:
            return await self.respond(writer, 403, b"localhost only", "text/plain")
        if path == "/ws" and hdr.get("upgrade", "").lower() == "websocket":
            if not same_origin(hdr):
                return await self.respond(writer, 403, b"cross-origin WebSocket refused", "text/plain")
            return await self.websocket(reader, writer, hdr)
        if path == "/api/state":
            body = json.dumps({"state": self.state.summary(), "contract": self.contract}, default=str).encode()
            return await self.respond(writer, 200, body, "application/json")
        if path == "/api/series":
            body = json.dumps(self.state.series_snapshot()).encode()
            return await self.respond(writer, 200, body, "application/json")
        rel = "index.html" if path in ("/", "") else path.lstrip("/")
        f = (self.web / rel).resolve()
        if not f.is_relative_to(self.web) or not f.is_file() or f.suffix not in STATIC_TYPES:
            return await self.respond(writer, 404, b"not found", "text/plain")
        await self.respond(writer, 200, f.read_bytes(), STATIC_TYPES.get(f.suffix) or mimetypes.guess_type(f.name)[0])

    async def respond(self, writer, code: int, body: bytes, ctype: str) -> None:
        reason = {200: "OK", 403: "Forbidden", 404: "Not Found", 405: "Method Not Allowed"}.get(code, "")
        writer.write(f"HTTP/1.1 {code} {reason}\r\nContent-Type: {ctype}\r\nContent-Length: {len(body)}\r\n"
                     f"Cache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\n"
                     f"Content-Security-Policy: default-src 'self'; connect-src 'self' ws: wss:; "
                     f"style-src 'self' 'unsafe-inline'; img-src 'self' data:\r\n"
                     f"Connection: close\r\n\r\n".encode() + body)
        try:
            await writer.drain()
        except ConnectionError:
            pass
        writer.close()

    # ------------------------------------------------------------------ WebSocket (RFC 6455, server -> browser)
    async def websocket(self, reader, writer, hdr: dict) -> None:
        key = hdr.get("sec-websocket-key", "")
        accept = base64.b64encode(hashlib.sha1((key + WS_GUID).encode()).digest()).decode()
        writer.write(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                      f"Sec-WebSocket-Accept: {accept}\r\n\r\n").encode())
        hello = {"t": "hello", "contract": self.contract, "state": self.state.summary(),
                 "series": self.state.series_snapshot(), "aas": self.aas_loader()}
        writer.write(ws_frame(json.dumps(hello, separators=(",", ":"), default=str).encode()))
        await writer.drain()
        self.clients.add(writer)
        try:
            while True:                                # we only read to answer ping / close
                op, payload = await read_frame(reader)
                if op == 0x8:
                    writer.write(ws_frame(b"", 0x8))
                    break
                if op == 0x9:
                    writer.write(ws_frame(payload, 0xA))
                    await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError, ValueError):
            pass
        finally:
            self.clients.discard(writer)
            writer.close()


def ws_frame(payload: bytes, opcode: int = 0x1) -> bytes:
    n = len(payload)
    if n < 126:
        head = struct.pack("!BB", 0x80 | opcode, n)
    elif n < 65536:
        head = struct.pack("!BBH", 0x80 | opcode, 126, n)
    else:
        head = struct.pack("!BBQ", 0x80 | opcode, 127, n)
    return head + payload


async def read_frame(reader: asyncio.StreamReader) -> tuple[int, bytes]:
    b1, b2 = await reader.readexactly(2)
    op, masked, n = b1 & 0x0F, b2 & 0x80, b2 & 0x7F
    if n == 126:
        n = struct.unpack("!H", await reader.readexactly(2))[0]
    elif n == 127:
        n = struct.unpack("!Q", await reader.readexactly(8))[0]
    if n > 1 << 20:
        raise ValueError("frame too large")
    mask = await reader.readexactly(4) if masked else b"\0\0\0\0"
    data = bytearray(await reader.readexactly(n))
    for i in range(n):
        data[i] ^= mask[i % 4]
    return op, bytes(data)
