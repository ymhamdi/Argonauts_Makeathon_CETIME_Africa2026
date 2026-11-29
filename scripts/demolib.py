"""Shared helpers for scripts/demo.py, watch_devices.py, venue_wifi.py, resilience.py.

Background processes (gateway, simulated nodes, WSL keep-alive) are started detached,
log to gateway/data/demo/<name>.log and are tracked by gateway/data/demo/<name>.pid,
so every subcommand is a separate, short command. Secrets are read from infra/.env and
never printed.
"""
from __future__ import annotations

import asyncio
import ctypes
import json
import logging
import os
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "security"), str(ROOT / "gateway"), str(ROOT / "security" / "tools")]
STATE = ROOT / "gateway" / "data" / "demo"
CONTROL = STATE / "control.json"
VENV_PY = ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
def wsl_path(p: Path) -> str:
    """C:\\Users\\x -> /mnt/c/Users/x (how WSL sees a Windows path)."""
    s = str(p).replace("\\", "/")
    return f"/mnt/{s[0].lower()}{s[2:]}" if os.name == "nt" and s[1:2] == ":" else s


INFRA_WSL = wsl_path(ROOT / "infra")
NATIVE_NATS = Path(os.environ.get("LOCALAPPDATA", "")) / "argonauts" / "nats" / "nats-server.exe"

from argosec.envfile import load_env  # noqa: E402

ENV = load_env()
logging.getLogger("asyncio").setLevel(logging.CRITICAL)   # "eof_received() has no effect when using ssl"


def ensure_venv() -> None:
    """Re-run this script with the repo's venv Python (it has nats, paho, neo4j, hiero)."""
    if VENV_PY.exists() and Path(sys.executable).resolve() != VENV_PY.resolve() and not os.environ.get("ARGO_NO_REEXEC"):
        sys.exit(subprocess.call([str(VENV_PY), *sys.argv], env={**os.environ, "ARGO_NO_REEXEC": "1"}))


# ----------------------------------------------------------------------------- output
class Results:
    def __init__(self) -> None:
        self.rows: list[tuple[bool, str, str]] = []

    def check(self, ok: bool, name: str, detail: str = "") -> bool:
        self.rows.append((ok, name, detail))
        print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  {detail}" if detail else ""), flush=True)
        return ok

    def info(self, text: str) -> None:
        print(f"      {text}", flush=True)

    @property
    def ok(self) -> bool:
        return all(r[0] for r in self.rows)


def hashscan_topic(topic: str | None = None) -> str:
    return f"https://hashscan.io/{ENV.get('HEDERA_NETWORK', 'testnet')}/topic/{topic or ENV.get('HEDERA_TOPIC_ID')}"


def hashscan_message(topic: str, seq: int, wait_s: float = 20.0) -> str:
    """HashScan link of a topic message (looked up on the mirror node: proves it is public)."""
    url = f"{ENV.get('HEDERA_MIRROR_URL', 'https://testnet.mirrornode.hedera.com')}/api/v1/topics/{topic}/messages/{seq}"
    deadline = time.time() + wait_s
    while True:
        try:
            with urllib.request.urlopen(url, timeout=10) as r:
                ts = json.loads(r.read())["consensus_timestamp"]
            return f"https://hashscan.io/{ENV.get('HEDERA_NETWORK', 'testnet')}/transaction/{ts}"
        except Exception:  # noqa: BLE001 - mirror lags a few seconds behind consensus
            if time.time() > deadline:
                return f"{hashscan_topic(topic)} (message #{seq}; mirror node not reachable yet)"
            time.sleep(2)


def mirror_reachable(timeout: float = 8.0) -> bool:
    url = f"{ENV.get('HEDERA_MIRROR_URL', 'https://testnet.mirrornode.hedera.com')}/api/v1/topics/{ENV.get('HEDERA_TOPIC_ID')}"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return r.status == 200
    except Exception:  # noqa: BLE001
        return False


# ----------------------------------------------------------------------------- processes
_STILL_ACTIVE = 259


def _pid_alive(pid: int) -> bool:
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    k32 = ctypes.windll.kernel32
    h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    try:
        code = ctypes.c_ulong()
        return bool(k32.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == _STILL_ACTIVE
    finally:
        k32.CloseHandle(h)


def pid_of(name: str) -> int | None:
    f = STATE / f"{name}.pid"
    try:
        pid = int(f.read_text())
    except (OSError, ValueError):
        return None
    return pid if _pid_alive(pid) else None


def spawn(name: str, args: list[str], extra_env: dict[str, str] | None = None, cwd: Path | None = None) -> int:
    """Start a detached background process; output -> gateway/data/demo/<name>.log."""
    STATE.mkdir(parents=True, exist_ok=True)
    log = open(STATE / f"{name}.log", "ab")
    log.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} start {name} =====\n".encode())
    log.flush()
    kw: dict[str, Any] = dict(cwd=str(cwd or ROOT), stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                              env={**os.environ, **(extra_env or {})})
    if os.name == "nt":
        base = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
        try:
            p = subprocess.Popen(args, creationflags=base | 0x01000000, **kw)  # + BREAKAWAY_FROM_JOB
        except OSError:
            p = subprocess.Popen(args, creationflags=base, **kw)
    else:
        p = subprocess.Popen(args, start_new_session=True, **kw)
    (STATE / f"{name}.pid").write_text(str(p.pid))
    return p.pid


def kill(name: str) -> bool:
    pid = pid_of(name)
    if pid is None:
        return False
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
    else:
        os.kill(pid, 9)
    for _ in range(50):
        if not _pid_alive(pid):
            break
        time.sleep(0.1)
    return True


def log_tail(name: str, n: int = 5) -> list[str]:
    try:
        return (STATE / f"{name}.log").read_text(encoding="utf-8", errors="replace").splitlines()[-n:]
    except OSError:
        return []


def wait_log(name: str, needle: str, timeout: float, since: int = 0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if needle in (STATE / f"{name}.log").read_text(encoding="utf-8", errors="replace")[since:]:
                return True
        except OSError:
            pass
        time.sleep(0.5)
    return False


def log_size(name: str) -> int:
    try:
        return len((STATE / f"{name}.log").read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return 0


# ----------------------------------------------------------------------------- control file
def control(**changes: Any) -> dict:
    """Update gateway/data/demo/control.json (read by every running simulated node)."""
    STATE.mkdir(parents=True, exist_ok=True)
    try:
        cur = json.loads(CONTROL.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cur = {}
    cur.update(changes)
    tmp = CONTROL.with_suffix(".tmp")
    tmp.write_text(json.dumps(cur), encoding="utf-8")
    for i in range(40):     # Windows: the rename fails while a reader (a board process) has the file open
        try:
            os.replace(tmp, CONTROL)
            break
        except PermissionError:
            if i == 39:
                raise
            time.sleep(0.05)
    return cur


# ----------------------------------------------------------------------------- docker (WSL)
def wsl_docker_available() -> bool:
    if os.name != "nt":
        return subprocess.run(["docker", "info"], capture_output=True).returncode == 0
    try:
        r = subprocess.run(["wsl.exe", "-e", "docker", "info", "--format", "{{.ServerVersion}}"],
                           capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0


def ensure_wsl_keepalive() -> None:
    """WSL stops the Ubuntu distro (and dockerd with it) when no wsl.exe is attached:
    keep one idle wsl.exe running while the demo stack is up."""
    if os.name == "nt" and pid_of("wsl-keepalive") is None:
        spawn("wsl-keepalive", ["wsl.exe", "-e", "sleep", "infinity"])
        time.sleep(2)


def compose(*args: str, timeout: float = 300) -> subprocess.CompletedProcess:
    """docker compose -f infra/docker-compose.yml ... (inside WSL on Windows). Output is
    returned, never `config` (it would contain the secrets)."""
    assert "config" not in args
    cmd = ["docker", "compose", *args]
    if os.name == "nt":
        cmd = ["wsl.exe", "--cd", INFRA_WSL, "-e", *cmd]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                          cwd=None if os.name == "nt" else str(ROOT / "infra"))


def docker(*args: str, timeout: float = 120) -> subprocess.CompletedProcess:
    cmd = ["docker", *args]
    if os.name == "nt":
        cmd = ["wsl.exe", "-e", *cmd]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def container_health(service: str) -> str:
    r = docker("inspect", "-f", "{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{end}}",
               f"argonauts-{service}-1")
    return r.stdout.strip() if r.returncode == 0 else "absent"


def native_nats_pid() -> int | None:
    if os.name != "nt":
        return None
    r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq nats-server.exe", "/FO", "CSV", "/NH"],
                       capture_output=True, text=True)
    for line in r.stdout.splitlines():
        parts = [x.strip('"') for x in line.split('","')]
        if len(parts) > 1 and parts[0].lower().startswith("nats-server"):
            return int(parts[1])
    return None


# ----------------------------------------------------------------------------- NATS / MQTT
def tls_context() -> ssl.SSLContext:
    ca = ROOT / ENV.get("NATS_CA", "infra/nats/certs/ca.pem")
    return ssl.create_default_context(cafile=str(ca))


def tls_port_ok(host: str, port: int, timeout: float = 5.0) -> bool:
    """TLS handshake + certificate check (CA, hostname/IP SAN) on host:port."""
    try:
        with socket.create_connection((host, port), timeout=timeout) as s:
            with tls_context().wrap_socket(s, server_hostname=host):
                return True
    except OSError:
        return False


class Observer:
    """Read-only NATS subscriber (by default the `dashboard` user): records every message
    so a demo step can wait for what the dashboard would show."""

    def __init__(self, subjects: tuple[str, ...] = ("argonauts.>",), connect_timeout: float = 10.0,
                 user: str = "dashboard"):
        """user: `dashboard` (sees everything except raw *.telemetry) or `devwatch`
        (raw packets: bring-up tools only)."""
        self.subjects = subjects
        self.user = user
        self.msgs: list[tuple[float, str, Any]] = []
        self.cv = threading.Condition()
        self.error: str | None = None
        self._ready = threading.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop: asyncio.Event | None = None
        self._t = threading.Thread(target=lambda: asyncio.run(self._main()), daemon=True)
        self._t.start()
        if not self._ready.wait(connect_timeout) or self.error:
            raise ConnectionError(f"NATS observer: {self.error or 'connect timeout'}")

    async def _main(self) -> None:
        import nats

        self._loop, self._stop = asyncio.get_running_loop(), asyncio.Event()

        async def on_msg(m):
            try:
                data = json.loads(m.data)
            except ValueError:
                data = None
            with self.cv:
                self.msgs.append((time.time(), m.subject, data))
                self.cv.notify_all()
        try:
            nc = await nats.connect(servers=[ENV.get("NATS_URL", "tls://localhost:4222")], tls=tls_context(),
                                    user=self.user, password=ENV.get(f"NATS_PASS_{self.user.upper()}", ""),
                                    name="argonauts-demo", connect_timeout=5, max_reconnect_attempts=-1,
                                    allow_reconnect=True)
            for s in self.subjects:
                await nc.subscribe(s, cb=on_msg)
        except Exception as e:  # noqa: BLE001
            self.error = f"{type(e).__name__}: {e}"
            self._ready.set()
            return
        self._ready.set()
        await self._stop.wait()
        await nc.drain()

    def mark(self) -> int:
        with self.cv:
            return len(self.msgs)

    def find(self, pred: Callable[[str, Any], bool], since: int = 0) -> list[tuple[float, str, Any]]:
        with self.cv:
            return [m for m in self.msgs[since:] if pred(m[1], m[2])]

    def wait(self, pred: Callable[[str, Any], bool], timeout: float, since: int = 0):
        deadline = time.time() + timeout
        with self.cv:
            while True:
                for m in self.msgs[since:]:
                    if pred(m[1], m[2]):
                        return m
                left = deadline - time.time()
                if left <= 0:
                    return None
                self.cv.wait(min(left, 1.0))

    def close(self) -> None:
        if self._loop and self._stop:
            self._loop.call_soon_threadsafe(self._stop.set)
            self._t.join(5)


def body(env: Any) -> dict | None:
    """Parsed body of a signed envelope or of a *.verified message (same `body` string)."""
    try:
        return json.loads(env["body"])
    except (TypeError, KeyError, ValueError):
        return None


def mqtt_client(kid: str):
    import paho.mqtt.client as mqtt

    cli = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"{kid}-demo-{os.getpid()}",
                      protocol=mqtt.MQTTv311, clean_session=True)
    cli.username_pw_set(kid, ENV.get("NATS_PASS_" + kid.upper().replace("-", "_"), ""))
    cli.tls_set_context(tls_context())
    connected = threading.Event()
    cli.on_connect = lambda c, u, f, rc, p=None: connected.set() if rc == 0 else None
    cli.connect(ENV.get("NATS_MQTT_HOST", "localhost"), int(ENV.get("NATS_MQTT_PORT", "8883")), keepalive=30)
    cli.loop_start()
    if not connected.wait(10):
        cli.loop_stop()
        raise ConnectionError(f"MQTT login as {kid} failed")
    return cli


# ----------------------------------------------------------------------------- gateway DB
def gateway_db() -> Path:
    return ROOT / ENV.get("GATEWAY_DB", "gateway/data/argonauts.db")


def db_query(sql: str, args: tuple = ()) -> list:
    import sqlite3

    p = gateway_db()
    if not p.exists():
        return []
    con = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=10)
    con.row_factory = sqlite3.Row
    try:
        return con.execute(sql, args).fetchall()
    finally:
        con.close()
