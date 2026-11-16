"""Envoi des AAS / sous-modeles vers un serveur BaSyx (API REST AAS Part 2).

ATTENTION : non teste contre un vrai serveur BaSyx dans ce livrable (pas de Docker ici).
Verifier dans la doc BaSyx : tag de l'image, port, chemins /shells et /submodels.
Utiliser --dry-run pour voir ce qui serait envoye.
"""
from __future__ import annotations

import base64
import json

import requests
from basyx.aas import model
from basyx.aas.adapter.json import AASToJsonEncoder


def _b64(identifier: str) -> str:
    return base64.urlsafe_b64encode(identifier.encode()).decode().rstrip("=")


def push(store, base_url: str, dry_run: bool = False, timeout: float = 10.0) -> dict:
    stats = {"created": 0, "updated": 0, "failed": 0, "errors": []}
    # sous-modeles d'abord, puis les shells qui les referencent
    ordered = [o for o in store if isinstance(o, model.Submodel)] + \
              [o for o in store if isinstance(o, model.AssetAdministrationShell)]
    for obj in ordered:
        endpoint = "submodels" if isinstance(obj, model.Submodel) else "shells"
        body = json.loads(json.dumps(obj, cls=AASToJsonEncoder))
        if dry_run:
            print(f"[dry-run] POST {base_url}/{endpoint}  id={obj.id}")
            continue
        try:
            r = requests.post(f"{base_url}/{endpoint}", json=body, timeout=timeout)
            if r.status_code == 409:  # existe deja -> mise a jour
                r = requests.put(f"{base_url}/{endpoint}/{_b64(obj.id)}", json=body, timeout=timeout)
                ok_key = "updated"
            else:
                ok_key = "created"
            if r.status_code in (200, 201, 204):
                stats[ok_key] += 1
            else:
                stats["failed"] += 1
                stats["errors"].append(f"{obj.id}: HTTP {r.status_code} {r.text[:120]}")
        except requests.RequestException as e:
            stats["failed"] += 1
            stats["errors"].append(f"{obj.id}: {e}")
    return stats
