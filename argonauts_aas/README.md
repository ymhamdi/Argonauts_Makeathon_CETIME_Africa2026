# ARGONAUTS · site.json + AAS + OPC UA

Outil Python pour la partie « config et standards » du projet trigénération.
Il transforme `contract/site.json` (la config des sites et machines) en :

1. une **validation** (structure, unités, plages, *link type check*) → **Demo 5**
2. des **AAS** (Asset Administration Shells, IEC 63278) : un *Type* par type de machine,
   une *Instance* par machine, liés par `derivedFrom`
3. un **envoi vers BaSyx** (serveur AAS, API REST)
4. un **serveur OPC UA en lecture seule** (asyncua), optionnellement chiffré
5. un **dashboard web de supervision** des machines (hors ligne, sans build)

## Installation

```bash
python -m venv .venv && source .venv/bin/activate   # Windows : .venv\Scripts\activate
pip install -r requirements.txt
pytest -q                                           # 11 tests, tous doivent passer
node --test "dashboard/tests/*.test.js"             # 12 tests du dashboard (Node 20+, facultatif)
```

## Utilisation pas à pas

Toutes les commandes se lancent depuis ce dossier : `python -m argonauts_aas <commande>`.

| # | Commande | Ce que ça fait |
|---|----------|----------------|
| 1 | `validate` | Valide `contract/site.json` (code retour 0 = OK, 1 = rejeté) |
| 2 | `demo5` | Joue la démo 5 : un chiller à 40 °C est **accepté**, un chiller à 75 °C alimenté par un réservoir à 55 °C est **rejeté avec la raison** |
| 3 | `add examples/add_machine_valid.json` | Ajoute des machines/liens à `site.json` **seulement si** le résultat reste valide (`--dry-run` pour tester sans écrire) |
| 4 | `build --out out/aas.json` | Génère les AAS (JSON) : 6 Types, 8 Instances, 46 sous-modèles |
| 5 | `push --url http://localhost:8081` | Envoie les AAS à BaSyx (`--dry-run` pour voir sans envoyer) |
| 6 | `certs` | Génère des certificats X.509 **de dev** dans `certs/` |
| 7 | `serve` | Serveur OPC UA lecture seule sur `opc.tcp://0.0.0.0:4840/argonauts` |
| 8 | `serve --secure` | Idem en Basic256Sha256 SignAndEncrypt (lancer `certs` d'abord) |
| 9 | `dashboard` | Dashboard web sur `http://127.0.0.1:8080/` (`--host`, `--port`) |

Serveur BaSyx : `docker compose up -d` (voir la note de test plus bas).

## Le fichier `contract/site.json`

- `sites` : `id`, `name`, `simulated` (true pour le nœud 3).
- `machines` : `id`, `site`, `type`, `carrier_in`, `carrier_out` (`heat` / `cold` / `elec` / `null`),
  `params` où chaque paramètre est `{ "value": …, "unit": … }`.
- `links` : `id`, `from`, `to`, `carrier`, `kind` (`internal` / `pipe`), `loss_tolerance_pct` (tuyaux),
  `virtual` (obligatoire si le lien touche un site simulé → `settlement_sim`, démo 8).
- `provenance` : topic Hedera et dernière racine Merkle (à remplir avec Mayssam).

Paramètres et unités reconnus :

| Paramètre | Unité | Paramètre | Unité |
|-----------|-------|-----------|-------|
| `volume_L` | L | `COP`, `eta`, `layers`, `SOC_min`, `SOC_max` | - |
| `UA_W_per_K` | W/K | `T_in_min_C`, `T_in_max_C`, `T_out_C` | degC |
| `P_nom_W` | W | `flow_max_L_per_min` | L/min |

### Règle du link type check

Un lien A → B est valide si :
- le porteur de sortie de A, le porteur d'entrée de B et le porteur du lien sont identiques ;
- **chaleur** : `T_out(A) ≥ T_in_min(B)` ;
- **froid** : `T_out(A) ≤ T_in_max(B)` (extension : le froid se lit à l'envers) ;
- **électricité** : pas de test de température.

Exemple rejeté : réservoir à 55 °C vers un chiller qui exige 75 °C.

### Valeurs du rig

Les températures sont **mises à l'échelle** car le thermostat de la résistance coupe à 60 °C :
sortie du réservoir chaud 55 °C, chiller (Peltier) qui exige 45 °C au lieu de 75 °C.
Les autres valeurs (volume 5 L, UA, COP 0,7, puissances) sont des **valeurs de travail** :
à remplacer par les mesures réelles du rig (Ons et Youssef El Mhamdi).

## Structure de l'AAS généré

- **Type** (`urn:argonauts:aas:type:<type>`) : sous-modèle `TechnicalData` en *template* (valeurs vides).
- **Instance** (`urn:argonauts:aas:instance:<machine>`), `derivedFrom` son Type, avec :
  `Nameplate`, `TechnicalData`, `EnergyModel` (θ + version + `Identified=false` tant que les données rig ne sont pas ajustées),
  `Topology` (tuyaux sortants), `Provenance` (topic Hedera, dernière racine, certificat d'étalonnage).
- Chaque propriété porte un **semantic ID** et son **unité** (qualifier `unit`).

## Serveur OPC UA

Arbre : `Objects / Argonauts / <site> / <machine> / {TechnicalData, Telemetry}`.
- `TechnicalData` : paramètres de `site.json`, valeurs fixes.
- `Telemetry` : `T_C`, `Power_W`, `Online`, `Simulated`. La source actuelle est **simulée** (classe `SimSource`) ;
  pour le vrai système, remplacer par un abonnement NATS `argonauts.<site>.<machine>.telemetry` (données déjà vérifiées par la gateway).
- Aucune variable n'est inscriptible (test inclus : l'écriture est refusée).
- Pas d'OPC UA sur le MCU : ce serveur tourne sur le laptop.

## Dashboard web (`dashboard/`)

```bash
python -m argonauts_aas dashboard            # puis ouvrir http://127.0.0.1:8080/  (F11 pour le plein écran)
```

Un seul écran, lecture seule, sans build ni internet (uPlot et la police Barlow sont dans `dashboard/vendor` et `dashboard/fonts`).
Le navigateur ne parle pas OPC UA : la commande `dashboard` sert la page **et** une petite API JSON (stdlib Python, aucune dépendance en plus) :

| Route | Contenu |
|-------|---------|
| `GET /api/site` | sites, machines (paramètres), liens avec le résultat du *link type check* de chaque lien (`ok`, `errors`) |
| `GET /api/telemetry` | `{t, source, machines: {id: {T_C, Power_W, Online, Simulated}}}`, même source que le serveur OPC UA (`SimSource`) |
| `GET /api/health` | `{"ok": true}` |

Tout autre verbe que GET/HEAD répond 405.

**Ce que montre l'écran** : les sites (le nœud simulé en pointillés), une carte par machine (carré plein = machine du rig,
cercle creux = jumeau numérique) avec T et P, les liens (chaleur / froid / électricité, tuyau plus épais, virtuel en pointillés),
un journal d'événements en français, et en bas la machine suivie avec ses courbes température et puissance
(pointillés = consigne `T_out_C` et puissance nominale `P_nom_W`).

**Règle de couleur** : l'état nominal est sans couleur. Ambre = hors plage attendue (|T − `T_out_C`| > 10 °C, ou plus de télémétrie depuis 5 s).
Rouge = hors ligne, surcharge (P > `P_nom_W`), lien coupé (une extrémité hors service) ou lien refusé par le *link type check*.
Bleu = retour à la normale (dans le journal).

Réglages dans `dashboard/config.js`, modifiables dans l'URL : `?theme=dark`, `?follow=chiller_2`, `?pollMs=500`, `?api=http://hote:8080`.
Seuils : `rules.devC`, `rules.overload`, `rules.staleS`.

**Limites** : la télémétrie est **simulée** (le pied de page de l'écran le dit tant que la source est `SimSource`). Pour le vrai système,
remplacer `SimSource` par un abonné NATS dans `dashboard_server.py` et `opcua_server.py` : le dashboard ne change pas.
La page « détail » du dashboard d'origine (tableaux par satellite) n'a pas été portée.

## Dashboard interactif (étape 1 : FastAPI + canvas + OPC UA)

`python -m argonauts_aas dashboard` lance maintenant **FastAPI** (uvicorn) et le serveur OPC UA dans le même processus.
Supervision : `http://127.0.0.1:8080/` · Éditeur : `http://127.0.0.1:8080/editor.html` (sans build ni internet).

Flux d'une modification : éditeur → `POST /api/machines` → `validator.py` → `contract/site.json` (copie dans `site.backup.json`) → `aas_builder.py` → `out/aas.json` → OPC UA relancé → supervision rechargée.
Une modification refusée par le validateur (code 422, raison en français) n'écrit rien.

**Éditeur** : déplacer machines et sites (positions dans `contract/layout.json`), redimensionner un site (poignée en bas à droite), glisser une machine dans un autre site, outil *Lien* (source puis cible), `+ Site`, `+ Machine` (porteurs et paramètres par défaut du type), suppression (touche Suppr ou bouton ; un site supprime ses machines après confirmation). **Clic sur une machine** : valeurs en direct (`T_C`, `Power_W`, `Online`, `Simulated`), paramètres modifiables, chemin OPC UA.

| Route | Rôle |
|-------|------|
| `GET /api/site`, `/api/telemetry`, `/api/health` | inchangées (+ `rev`, `transport`) |
| `GET /api/spec`, `/api/validate`, `GET/PUT /api/layout` | unités et plages, validation, positions |
| `POST/PATCH/DELETE /api/sites`, `/api/machines`, `/api/links` | édition validée |
| `POST /api/rebuild` | régénère `out/aas.json` |

**Télémétrie** : l'API lit les valeurs comme **client OPC UA** du serveur embarqué (`--opcua opc.tcp://127.0.0.1:4840/argonauts`), donc UAExpert voit la même chose. Les valeurs restent **simulées** (`SimSource`) tant que NATS n'est pas branché ; si OPC UA tombe, le dashboard affiche « pas de données ». À chaque modification, le serveur OPC UA est **relancé** (coupure d'environ une seconde pour les clients externes).
**Sécurité** : écritures refusées si l'en-tête `Origin` n'est pas l'hôte de la page ; pas d'authentification, donc garder `--host 127.0.0.1`. Le serveur OPC UA reste en lecture seule.
**Pas encore fait** : import/export CSV, annuler/rétablir, sélection multiple.

## Ce qui est testé et ce qui ne l'est pas

Testé (`pytest`) : validateur, démo 5, export puis relecture de l'AAS, serveur OPC UA en clair et chiffré
avec lecture OK et écriture refusée ; API du dashboard (routes, 404, 405 en écriture, pas de sortie du dossier) et lien refusé signalé ; couche données JS du dashboard (`node --test`).

**Non testé** : l'envoi vers BaSyx (pas de Docker dans l'environnement de génération).
Avant de compter dessus, vérifier dans la doc BaSyx le tag de l'image, le port et les chemins `/shells` et `/submodels`,
puis lancer `push --dry-run`, puis `push`.

## À faire / limites connues

- **Semantic IDs provisoires** (`urn:argonauts:semantic:<nom>`) : à remplacer par des identifiants ECLASS / IEC 61360 validés.
- Les sous-modèles TimeSeries, CarbonFootprint et AssetInterfacesDescription ne sont pas générés.
- Le serveur OPC UA n'expose pas encore l'AAS lui-même (I4AAS) : l'espace d'adresses est construit depuis `site.json`.
- Certificats de dev uniquement. Ne jamais utiliser ces clés en déploiement réel, ni les commiter.
- Hedera, Neo4j et NATS ne sont pas branchés ici : `provenance` est un champ à remplir.
- Vérifier avec Mayssam que le schéma de `contract/` correspond au sien (noms de champs) avant de fusionner.

## Contenu du dossier

```
contract/site.json          config des nœuds 1, 2, 3 (valeurs rig)
examples/                   configs de la démo 5 (valide / invalide)
argonauts_aas/              validator, aas_builder, basyx_push, opcua_server, dashboard_server, certs, cli
dashboard/                  page web de supervision (index.html, app.js, store.js, style.css, config.js, tests/)
tests/test_all.py           11 tests
docker-compose.yml          serveur BaSyx (non testé)
requirements.txt
```
