"""Minimal .env reader/writer (infra/.env holds every secret; never print values).

Real environment variables win over the file, so docker-compose / CI can override.
"""
from __future__ import annotations

import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ENV = REPO_ROOT / "infra" / ".env"


def parse_env(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
            v = v[1:-1]
        elif " #" in v:
            v = v.split(" #", 1)[0].rstrip()
        out[k] = v
    return out


def load_env(path: str | os.PathLike | None = None) -> dict[str, str]:
    p = Path(path or os.environ.get("ARGONAUTS_ENV_FILE") or DEFAULT_ENV)
    data = parse_env(p.read_text(encoding="utf-8")) if p.exists() else {}
    for k in list(data):
        if k in os.environ:
            data[k] = os.environ[k]
    for k, v in os.environ.items():
        if k.startswith(("NATS_", "HEDERA_", "NEO4J_", "ARGONAUTS_", "GATEWAY_", "SITE_")):
            data.setdefault(k, v)
    return data


def set_env_values(path: str | os.PathLike, updates: dict[str, str]) -> None:
    """Set keys in an .env file in place, keeping comments and order."""
    p = Path(path)
    lines = p.read_text(encoding="utf-8").splitlines() if p.exists() else []
    done = set()
    for i, line in enumerate(lines):
        s = line.strip()
        if s and not s.startswith("#") and "=" in s:
            k = s.split("=", 1)[0].strip()
            if k in updates:
                lines[i] = f"{k}={updates[k]}"
                done.add(k)
    lines += [f"{k}={v}" for k, v in updates.items() if k not in done]
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")


def repo_path(value: str) -> Path:
    """Resolve a path from .env: absolute as-is, relative to the repo root otherwise."""
    p = Path(value)
    return p if p.is_absolute() else REPO_ROOT / p
