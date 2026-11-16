"""Serveur HTTP du dashboard : fichiers statiques (dashboard/) + API JSON en LECTURE SEULE.

Le navigateur ne parle pas OPC UA ; ce serveur (stdlib uniquement, aucune dependance en plus) fait le pont :

  GET /api/site       topologie : sites, machines (params), liens + resultat du link type check par lien
  GET /api/telemetry  {t, source, machines: {<id>: {T_C, Power_W, Online, Simulated}}}
  GET /api/health     {"ok": true}

La telemetrie vient de la meme source que le serveur OPC UA (SimSource). Pour le vrai systeme, remplacer
SimSource par un abonne NATS (argonauts.<site>.<machine>.telemetry) : le dashboard ne change pas.
Aucune route n'ecrit quoi que ce soit (GET/HEAD seulement).
"""
from __future__ import annotations

import json
import mimetypes
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

from . import validator
from .opcua_server import SimSource

STATIC_DIR = Path(__file__).resolve().parents[1] / "dashboard"


def site_payload(cfg: dict) -> dict:
    """Topologie pour le dashboard. Chaque lien porte `ok` et `errors` (link type check isole du lien)."""
    links = []
    for link in cfg.get("links", []):
        rep = validator.validate({**cfg, "links": [link]})
        prefix = f"lien '{link.get('id', '?')}'"
        errs = [e for e in rep.errors if e.startswith(prefix)]
        links.append({**link, "ok": not errs, "errors": errs})
    return {
        "project": cfg.get("project", ""),
        "sites": cfg.get("sites", []),
        "machines": cfg.get("machines", []),
        "links": links,
        "provenance": cfg.get("provenance", {}),
    }


def telemetry_payload(cfg: dict, src: SimSource, now: float | None = None) -> dict:
    sites = {s["id"]: s for s in cfg["sites"]}
    return {
        "t": time.time() if now is None else now,
        "source": "sim",
        "machines": {m["id"]: src.read(m, sites[m["site"]]) for m in cfg["machines"]},
    }


def make_server(cfg: dict, host: str = "127.0.0.1", port: int = 8080,
                static_dir: Path | str = STATIC_DIR) -> ThreadingHTTPServer:
    root = Path(static_dir).resolve()
    src = SimSource(cfg)
    site_json = json.dumps(site_payload(cfg)).encode("utf-8")  # la config est fixe pendant la vie du serveur

    class Handler(BaseHTTPRequestHandler):
        server_version = "ArgonautsDashboard/1"

        def log_message(self, fmt, *args):  # silencieux : le dashboard interroge chaque seconde
            pass

        def _send(self, code: int, body: bytes, ctype: str, cache: str = "no-store") -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            self.send_header("Access-Control-Allow-Origin", "*")  # lecture seule : un dashboard servi ailleurs peut lire
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, obj) -> None:
            body = obj if isinstance(obj, bytes) else json.dumps(obj).encode("utf-8")
            self._send(200, body, "application/json; charset=utf-8")

        def _static(self, path: str) -> None:
            rel = unquote(path).lstrip("/")
            target = (root / rel).resolve()
            if target.is_dir():
                target = target / "index.html"
            try:
                target.relative_to(root)  # refuse ../ et les liens hors du dossier
            except ValueError:
                return self._send(404, b"not found", "text/plain")
            if not target.is_file():
                return self._send(404, b"not found", "text/plain")
            ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
                ctype += "; charset=utf-8"
            self._send(200, target.read_bytes(), ctype, cache="no-cache")

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path == "/api/site":
                self._json(site_json)
            elif path == "/api/telemetry":
                self._json(telemetry_payload(cfg, src))
            elif path == "/api/health":
                self._json({"ok": True})
            elif path.startswith("/api/"):
                self._send(404, b"not found", "text/plain")
            else:
                self._static(path)

        do_HEAD = do_GET

        def _refuse(self) -> None:
            self._send(405, b"read-only", "text/plain")

        do_POST = do_PUT = do_DELETE = do_PATCH = _refuse

    return ThreadingHTTPServer((host, port), Handler)


def serve(cfg: dict, host: str = "127.0.0.1", port: int = 8080) -> None:
    httpd = make_server(cfg, host, port)
    print(f"Dashboard : http://{host}:{httpd.server_address[1]}/   (Ctrl+C pour arreter)")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
