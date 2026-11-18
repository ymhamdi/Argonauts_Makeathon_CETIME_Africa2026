"""Dashboard HTTP server hardening (argodash.server): static files only from dashboard/web/,
localhost Host names only when served on localhost (DNS rebinding), and no cross-origin
WebSocket (another web page open in the same browser cannot read the live state)."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

DASH = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DASH))

from argosec.siteconfig import load_site  # noqa: E402

from argodash.server import Hub, host_name, same_origin  # noqa: E402
from argodash.state import DashState  # noqa: E402

DEP = load_site(DASH.parent / "contract" / "site.example.json")


class Writer:
    def __init__(self):
        self.out = b""

    def write(self, b: bytes) -> None:
        self.out += b

    async def drain(self) -> None:
        pass

    def close(self) -> None:
        pass


def request(hub: Hub, target: str, host: str = "localhost:8080", **headers) -> tuple[int, bytes]:
    lines = [f"GET {target} HTTP/1.1", f"Host: {host}"] + [f"{k.replace('_', '-')}: {v}" for k, v in headers.items()]
    raw = ("\r\n".join(lines) + "\r\n\r\n").encode()

    async def go():
        r = asyncio.StreamReader()
        r.feed_data(raw)
        r.feed_eof()                              # a WebSocket client that closes right after the hello
        w = Writer()
        await hub.handle(r, w)
        return w.out

    out = asyncio.run(go())
    return int(out.split(b" ", 2)[1]), out


@pytest.fixture
def hub(tmp_path):
    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text("<!doctype html><title>x</title>", encoding="utf-8")
    (tmp_path / "web_private").mkdir()            # a sibling whose name starts with "web"
    (tmp_path / "web_private" / "secret.txt").write_text("not for the browser", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("not for the browser", encoding="utf-8")
    return Hub(DashState(DEP), web, {"version": "test"}, lambda: None)


def test_static_files_only_from_the_web_folder(hub):
    assert request(hub, "/")[0] == 200
    assert request(hub, "/index.html")[0] == 200
    for evil in ("/../web_private/secret.txt", "/..%2fweb_private/secret.txt", "/../secret.txt",
                 "/web/../../secret.txt"):
        code, body = request(hub, evil)
        assert code == 404 and b"not for the browser" not in body, evil


def test_websocket_from_the_dashboard_page_is_accepted(hub):
    ws = {"Upgrade": "websocket", "Connection": "Upgrade", "Sec_WebSocket_Key": "dGhlIHNhbXBsZSBub25jZQ==",
          "Sec_WebSocket_Version": "13"}
    code, out = request(hub, "/ws", Origin="http://localhost:8080", **ws)
    assert code == 101 and b"s3pPLMBiTxaQ9kYGzzhZRbK+xOo=" in out and b'"t":"hello"' in out
    assert request(hub, "/ws", host="127.0.0.1:8080", Origin="http://127.0.0.1:8080", **ws)[0] == 101
    assert request(hub, "/ws", **ws)[0] == 101    # no Origin: not a browser (tools)


@pytest.mark.parametrize("origin", ["http://evil.example", "http://localhost:9999", "null", "file://",
                                    "https://localhost.evil.example:8080"])
def test_cross_origin_websocket_is_refused(hub, origin):
    ws = {"Upgrade": "websocket", "Connection": "Upgrade", "Sec_WebSocket_Key": "dGhlIHNhbXBsZSBub25jZQ=="}
    code, out = request(hub, "/ws", Origin=origin, **ws)
    assert code == 403 and b"hello" not in out


def test_dns_rebinding_host_refused_on_localhost_only(hub):
    code, out = request(hub, "/api/state", host="evil.example:8080")
    assert code == 403 and b"state" not in out
    assert request(hub, "/api/state", host="[::1]:8080")[0] == 200
    hub.loopback_only = False                     # --host 0.0.0.0: opened from another device on the LAN
    assert request(hub, "/api/state", host="192.168.1.20:8080")[0] == 200


def test_host_and_origin_helpers():
    assert host_name("LocalHost:8080") == "localhost" and host_name("[::1]:8080") == "[::1]"
    assert host_name("127.0.0.1") == "127.0.0.1"
    assert same_origin({"host": "localhost:8080", "origin": "http://localhost:8080"})
    assert not same_origin({"host": "localhost:8080", "origin": "http://localhost:8081"})
    assert same_origin({"host": "localhost:8080"})
