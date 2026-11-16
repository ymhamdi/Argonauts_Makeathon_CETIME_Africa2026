"""API FastAPI du dashboard interactif ARGONAUTS.

Flux d'une modification (comme dans le schema du projet) :
  POST /api/machines -> validator.validate -> contract/site.json -> aas_builder -> out/aas.json -> dashboard

Telemetrie : le serveur OPC UA (lecture seule) tourne dans ce processus ; l'API lit les valeurs en CLIENT OPC UA
(pas directement SimSource). Quand site.json change, le serveur OPC UA est relance avec le nouvel espace d'adresses.
Les valeurs restent SIMULEES (SimSource) tant que la gateway NATS n'est pas branchee.
"""
from __future__ import annotations

import asyncio
import copy
import json
import os
import re
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

from asyncua import Client
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from . import aas_builder_v1 as aas_builder, validator
from .dashboard_server import STATIC_DIR, site_payload
from .opcua_legacy import NS_URI, run_server

ID_RE = re.compile(r"^[A-Za-z0-9_\-]{1,48}$")
FALLBACK_TEMPLATES = {"chiller_absorption": ("heat", "cold", {"COP": 0.7, "T_in_min_C": 80.0, "T_out_C": 7.0})}


class ConfigStore:
    """site.json en memoire + sur disque. Toute ecriture est validee ; si rejetee, rien n'est modifie."""

    def __init__(self, path: str | Path, out: str | Path = "out/legacy/aas_v1.json"):
        self.path, self.out = Path(path), Path(out)
        self.layout_path = self.path.with_name("layout.json")
        self.lock = threading.RLock()
        self.cfg = json.loads(self.path.read_text(encoding="utf-8"))
        self.rev = 1
        self.on_change = lambda: None

    def _commit(self, new: dict) -> validator.Report:
        rep = validator.validate(new)
        if not rep.ok:
            raise HTTPException(422, {"errors": rep.errors, "warnings": rep.warnings})
        if self.path.exists():
            self.path.with_name(self.path.stem + ".backup.json").write_text(
                self.path.read_text(encoding="utf-8"), encoding="utf-8")
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(new, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.path)
        self.cfg, self.rev = new, self.rev + 1
        try:
            self.out.parent.mkdir(parents=True, exist_ok=True)
            aas_builder.export_json(aas_builder.build(new), str(self.out))
        except Exception as e:  # l'AAS ne doit pas bloquer l'edition
            print("AAS non regenere :", e)
        self.on_change()
        return rep

    def mutate(self, fn) -> validator.Report:
        with self.lock:
            new = copy.deepcopy(self.cfg)
            fn(new)
            return self._commit(new)

    def templates(self) -> dict:
        t = {k: {"carrier_in": v[0], "carrier_out": v[1], "params": v[2]} for k, v in FALLBACK_TEMPLATES.items()}
        for m in self.cfg.get("machines", []):
            t[m["type"]] = {"carrier_in": m.get("carrier_in"), "carrier_out": m.get("carrier_out"),
                            "params": {k: p["value"] for k, p in m.get("params", {}).items()}}
        return t


def _params(raw: dict | None) -> dict:
    """Accepte {nom: valeur} ou {nom: {value, unit}} ; l'unite vient de PARAM_SPEC si absente."""
    out = {}
    for k, v in (raw or {}).items():
        if isinstance(v, dict):
            out[k] = {"value": v.get("value"), "unit": v.get("unit", validator.PARAM_SPEC.get(k, ("-",))[0])}
        else:
            out[k] = {"value": v, "unit": validator.PARAM_SPEC.get(k, ("-",))[0]}
    return out


def _check_id(i) -> str:
    if not isinstance(i, str) or not ID_RE.match(i):
        raise HTTPException(422, {"errors": [f"id invalide '{i}' (lettres, chiffres, _ et - ; 48 max)"], "warnings": []})
    return i


def _find(items: list, i: str, what: str) -> dict:
    for x in items:
        if x.get("id") == i:
            return x
    raise HTTPException(404, {"errors": [f"{what} '{i}' introuvable"], "warnings": []})


def create_app(config: str | Path = "contract/legacy/site.v1.json", out: str | Path = "out/legacy/aas_v1.json",
               opcua_endpoint: str = "opc.tcp://127.0.0.1:4840/argonauts", opcua: bool = True,
               static_dir: Path | str = STATIC_DIR) -> FastAPI:
    store = ConfigStore(config, out)
    state = {"tele": {}, "t": 0.0, "reload": None, "loop": None, "opc_error": None}

    def on_change():
        if state["loop"] and state["reload"]:
            state["loop"].call_soon_threadsafe(state["reload"].set)

    store.on_change = on_change

    async def supervisor():  # serveur OPC UA ; relance quand la config change
        while True:
            stop, ready = asyncio.Event(), asyncio.Event()
            state["reload"].clear()
            task = asyncio.create_task(run_server(copy.deepcopy(store.cfg), opcua_endpoint, False, "certs", stop, 0.5, ready))
            try:
                await asyncio.wait({task, asyncio.create_task(state["reload"].wait())}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                stop.set()
                try:
                    await asyncio.wait_for(task, 5)
                    state["opc_error"] = None
                except Exception as e:
                    state["opc_error"] = str(e)
                    await asyncio.sleep(2)

    async def poller():  # client OPC UA -> cache de telemetrie
        while True:
            cfg = copy.deepcopy(store.cfg)
            try:
                async with Client(opcua_endpoint, timeout=3) as c:
                    idx = await c.get_namespace_index(NS_URI)
                    names = ("T_C", "Power_W", "Online", "Simulated")
                    nodes = {}
                    for m in cfg["machines"]:
                        path = [f"{idx}:Argonauts", f"{idx}:{m['site']}", f"{idx}:{m['id']}", f"{idx}:Telemetry"]
                        tl = await c.nodes.objects.get_child(path)
                        nodes[m["id"]] = [await tl.get_child(f"{idx}:{n}") for n in names]
                    flat = [n for v in nodes.values() for n in v]
                    rev = store.rev
                    while store.rev == rev:
                        vals = await asyncio.wait_for(c.read_values(flat), 3)
                        state["tele"] = {mid: dict(zip(names, vals[i * 4:(i + 1) * 4])) for i, mid in enumerate(nodes)}
                        state["t"] = time.time()
                        await asyncio.sleep(0.5)
            except Exception:
                state["tele"] = {}  # pas de donnees plutot que des valeurs inventees
                await asyncio.sleep(1)

    @asynccontextmanager
    async def lifespan(app):
        state["loop"], state["reload"] = asyncio.get_running_loop(), asyncio.Event()
        tasks = [asyncio.create_task(f()) for f in ((supervisor, poller) if opcua else ())]
        yield
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    app = FastAPI(title="ARGONAUTS dashboard", lifespan=lifespan)
    app.state.store = store

    @app.middleware("http")
    async def same_origin(request: Request, call_next):
        # lecture : ouverte (comme avant). Ecriture : refusee si l'Origin n'est pas l'hote qui sert la page.
        origin = request.headers.get("origin")
        if request.method not in ("GET", "HEAD") and origin and origin.split("://", 1)[-1] != request.headers.get("host"):
            return JSONResponse({"detail": {"errors": ["origine refusee"], "warnings": []}}, 403)
        resp = await call_next(request)
        if request.method in ("GET", "HEAD"):
            resp.headers["Access-Control-Allow-Origin"] = "*"
        resp.headers["Cache-Control"] = "no-store"
        return resp

    # ------------------------------------------------------------ lecture
    @app.get("/api/health")
    def health():
        return {"ok": True, "opcua": opcua, "opcua_error": state["opc_error"]}

    @app.get("/api/site")
    def get_site():
        return {**site_payload(store.cfg), "rev": store.rev}

    @app.get("/api/telemetry")
    def get_telemetry():
        # transport OPC UA ; valeurs simulees (SimSource) tant que NATS n'est pas branche -> source = "sim"
        return {"t": time.time(), "source": "sim", "transport": "opcua", "rev": store.rev, "machines": state["tele"]}

    @app.get("/api/spec")
    def spec():
        return {"params": {k: {"unit": u, "min": lo, "max": hi} for k, (u, lo, hi) in validator.PARAM_SPEC.items()},
                "carriers": sorted(validator.CARRIERS), "templates": store.templates()}

    @app.get("/api/validate")
    def check():
        r = validator.validate(store.cfg)
        return {"ok": r.ok, "errors": r.errors, "warnings": r.warnings}

    @app.get("/api/layout")
    def get_layout():
        p = store.layout_path
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"sites": {}, "machines": {}}

    @app.put("/api/layout")
    def put_layout(body: dict):
        num = lambda d, keys: {k: float(d[k]) for k in keys if isinstance(d.get(k), (int, float))}
        lay = {"sites": {k: num(v, "xywh") for k, v in (body.get("sites") or {}).items() if isinstance(v, dict)},
               "machines": {k: num(v, "xy") for k, v in (body.get("machines") or {}).items() if isinstance(v, dict)}}
        store.layout_path.write_text(json.dumps(lay, indent=1), encoding="utf-8")
        return lay

    # ------------------------------------------------------------ sites
    @app.post("/api/sites", status_code=201)
    def add_site(body: dict):
        s = {"id": _check_id(body.get("id")), "name": body.get("name") or body["id"], "simulated": bool(body.get("simulated"))}
        store.mutate(lambda c: c["sites"].append(s))
        return s

    @app.patch("/api/sites/{sid}")
    def edit_site(sid: str, body: dict):
        def f(c):
            s = _find(c["sites"], sid, "site")
            for k in ("name", "simulated"):
                if k in body:
                    s[k] = body[k]
        store.mutate(f)
        return _find(store.cfg["sites"], sid, "site")

    @app.delete("/api/sites/{sid}")
    def del_site(sid: str, cascade: bool = False):
        def f(c):
            _find(c["sites"], sid, "site")
            gone = {m["id"] for m in c["machines"] if m["site"] == sid}
            if gone and not cascade:
                raise HTTPException(409, {"errors": [f"site '{sid}' contient {len(gone)} machine(s) : cascade=true pour les supprimer"], "warnings": []})
            c["sites"] = [s for s in c["sites"] if s["id"] != sid]
            c["machines"] = [m for m in c["machines"] if m["id"] not in gone]
            c["links"] = [l for l in c.get("links", []) if l["from"] not in gone and l["to"] not in gone]
        store.mutate(f)
        return {"deleted": sid}

    # ------------------------------------------------------------ machines
    @app.post("/api/machines", status_code=201)
    def add_machine(body: dict):
        tpl = store.templates().get(body.get("type"), {})
        m = {"id": _check_id(body.get("id")), "site": body.get("site"), "type": body.get("type"),
             "carrier_in": body.get("carrier_in", tpl.get("carrier_in")),
             "carrier_out": body.get("carrier_out", tpl.get("carrier_out")),
             "params": _params(body["params"] if "params" in body else tpl.get("params"))}
        store.mutate(lambda c: c["machines"].append(m))
        return m

    @app.patch("/api/machines/{mid}")
    def edit_machine(mid: str, body: dict):
        def f(c):
            m = _find(c["machines"], mid, "machine")
            for k in ("site", "type", "carrier_in", "carrier_out"):
                if k in body:
                    m[k] = body[k]
            if "params" in body:
                m["params"] = _params(body["params"])
        store.mutate(f)
        return _find(store.cfg["machines"], mid, "machine")

    @app.delete("/api/machines/{mid}")
    def del_machine(mid: str):
        removed = []

        def f(c):
            _find(c["machines"], mid, "machine")
            c["machines"] = [m for m in c["machines"] if m["id"] != mid]
            removed.extend(l["id"] for l in c.get("links", []) if mid in (l["from"], l["to"]))
            c["links"] = [l for l in c.get("links", []) if mid not in (l["from"], l["to"])]
        store.mutate(f)
        return {"deleted": mid, "links_deleted": removed}

    # ------------------------------------------------------------ liens
    @app.post("/api/links", status_code=201)
    def add_link(body: dict):
        l = {k: body[k] for k in ("from", "to", "carrier", "kind", "loss_tolerance_pct", "virtual") if k in body}
        l["id"] = _check_id(body.get("id"))
        store.mutate(lambda c: c.setdefault("links", []).append(l))
        return l

    @app.patch("/api/links/{lid}")
    def edit_link(lid: str, body: dict):
        def f(c):
            l = _find(c.get("links", []), lid, "lien")
            l.update({k: v for k, v in body.items() if k in ("from", "to", "carrier", "kind", "loss_tolerance_pct", "virtual")})
        store.mutate(f)
        return _find(store.cfg["links"], lid, "lien")

    @app.delete("/api/links/{lid}")
    def del_link(lid: str):
        def f(c):
            _find(c.get("links", []), lid, "lien")
            c["links"] = [l for l in c["links"] if l["id"] != lid]
        store.mutate(f)
        return {"deleted": lid}

    @app.post("/api/rebuild")
    def rebuild():
        with store.lock:
            aas_builder.export_json(aas_builder.build(store.cfg), str(store.out))
        return {"out": str(store.out), **aas_builder.summary(aas_builder.build(store.cfg))}

    app.mount("/", StaticFiles(directory=str(static_dir), html=True), name="static")
    return app


def serve(config: str, host: str = "127.0.0.1", port: int = 8080, opcua_endpoint: str = "opc.tcp://127.0.0.1:4840/argonauts") -> None:
    import uvicorn
    print(f"Dashboard interactif : http://{host}:{port}/  (editeur : /editor.html)  OPC UA : {opcua_endpoint}")
    uvicorn.run(create_app(config, opcua_endpoint=opcua_endpoint), host=host, port=port, log_level="warning")
