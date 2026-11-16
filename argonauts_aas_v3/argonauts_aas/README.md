# ARGONAUTS · site.json v3 → AAS → OPC UA

Outil Python pour la partie « config et standards » du projet trigénération.
Chemin des données : **ESP32 → NATS → gateway (vérification) → mapping AAS → OPC UA → UAExpert**.

À partir de `contract/site.json` (**contrat v3**, copie de `contract/site.example.json` de la branche
`mayssam/multi-node`), il produit :

1. un **contrôle** du contrat (types, unités, règles, *link type check*, tuyaux virtuels) → **Démo 5**
2. des **AAS** (Asset Administration Shells, IEC 63278) : 6 *Types* (un par `machine_type`), 16 *Instances*, liées par `derivedFrom`
3. un **envoi vers BaSyx** (serveur AAS, API REST, non testé)
4. un **serveur OPC UA en lecture seule** (asyncua) alimenté par le **flux vérifié** de la gateway (`*.verified`), optionnellement chiffré

## Installation

```bash
python -m venv .venv && source .venv/bin/activate   # Windows : .venv\Scripts\activate
pip install -r requirements.txt
pytest -q                                           # 31 tests (+1 test live ignoré sans NATS)
```

## Utilisation pas à pas

Toutes les commandes se lancent depuis ce dossier : `python -m argonauts_aas <commande>`.

| # | Commande | Ce que ça fait |
|---|----------|----------------|
| 1 | `validate` | Contrôle `contract/site.json` v3 et affiche son `contract_hash` (code retour 0 = OK) |
| 2 | `demo5` | Démo 5 : `site.json` **accepté** ; `examples/v3/site.invalid.example.json` (chiller qui exige 75 °C, `pipe_12` livre 55 °C) **rejeté avec la raison** |
| 3 | `build --out out/aas.json` | Génère les AAS : 6 Types, 16 Instances, 108 sous-modèles |
| 4 | `push --url http://localhost:8081` | Envoie les AAS à BaSyx (`--dry-run` pour voir sans envoyer) |
| 5 | `certs` | Certificats X.509 **de dev** dans `certs/` |
| 6 | `serve --nats tls://localhost:4222 --nats-ca <ca.pem>` | Serveur OPC UA lecture seule sur `opc.tcp://0.0.0.0:4840/argonauts`, valeurs live du flux vérifié |
| 7 | `serve ... --secure` | Idem en Basic256Sha256 SignAndEncrypt (lancer `certs` d'abord) |

Sans `--nats`, le serveur démarre avec l'arbre complet mais **sans valeurs** (statut `BadWaitingForInitialData`) :
plus aucune télémétrie inventée.

## Brancher le flux vérifié (laptop de démo)

1. Dans le repo de Mayssam (`docs/run.md`) : `python scripts\demo.py start` puis `python scripts\demo.py sim`
   → gateway + 3 nœuds simulés, un paquet par machine toutes les 5 s (pas besoin du matériel).
2. Ici :
   ```powershell
   $env:NATS_PASS_AAS = "<mot de passe donné par Mayssam>"   # jamais dans git ni dans le chat
   python -m argonauts_aas serve --nats tls://localhost:4222 --nats-ca ..\smart-provable-trigeneration_IASCHALLENGE_TSYP14\infra\nats\certs\ca.pem
   ```
   ou `--nats-env-file ..\smart-provable-...\infra\.env` (lit `NATS_PASS_AAS`, n'affiche rien). Sans les deux, le mot de passe est demandé.
3. UAExpert : `opc.tcp://<laptop>:4840/argonauts`, *None* (ou Basic256Sha256 avec `--secure`), puis `Objects / Argonauts`.

Utilisateur NATS : `aas`, **lecture seule**. Sujets, site par site (pas de wildcard entre sites, pas de `*.telemetry` brut) :
`argonauts.<site>.*.verified`, `argonauts.<site>.*.record`, `argonauts.<site>.proof.status`,
`argonauts.site1.settlement` / `argonauts.site2.settlement`, `argonauts.site3.settlement_sim`. Formats : `docs/aas-feed.md` et `docs/dashboard-api.md` du repo de Mayssam.

Test live (facultatif) : `ARGONAUTS_LIVE_NATS=tls://localhost:4222 NATS_CA=<ca.pem> NATS_PASS_AAS=... pytest -q -k live`.

## Le contrat `contract/site.json` (v3)

Ne pas le modifier ici : la référence est `contract/site.example.json` du repo de Mayssam (PR + ping de l'équipe).
Le copier tel quel, sinon `contract_hash` ne correspond plus à celui de la gateway (`Provenance/ContractHashMatches` passe à false).

- `machine_types` : 6 types (`heater`, `tank` avec variantes `hot_stratified` / `cold_mixed`, `pump`, `chiller`, `pipe_meter`, `ambient`) ;
  chacun déclare ses paramètres et ses variables avec unité (`docs/variables.md`).
- `sites[]` : `source` (`measured` / `simulated`), `machines`, `links` internes, `ports`.
- `pipes[]` : `pipe_12` (`physical`, site1 → site2) et `pipe_13` (`virtual`, site1 → site3), `expected_loss_pct`.
- Paramètre = `{value, unit, source}` ou `{value, unit, estimated_by: "rls"}`.

| Ancien (v1) | v3 |
|---|---|
| `P_nom_W` | `P_nominal` |
| `UA_W_per_K` | `UA_loss` |
| `volume_L` (L) | `volume_m3` (m³) |
| `T_out_C` | `T_out_nominal` |
| `T_in_min_C` / `T_in_max_C` | `T_in_min` / `T_in_max` (chiller : `T_drive_min`) |
| `COP` | `COP_nominal` |

Instances v3 : site1 `heater_1`, `tank_hot_1`, `pump_1`, `meter_out_1`, `ambient_1` ; site2 `chiller_1`, `tank_cold_1`,
`pump_2`, `meter_in_2`, `ambient_2` ; site3 (jumeau) `twin_heater_1`, `twin_tank_hot_1`, `twin_chiller_1`,
`twin_tank_cold_1`, `meter_in_3`, `ambient_3`. `teg_1`, `chiller_2`, `tank_cold_2`, `chiller_twin_3` n'existent plus.

### Link type check (démo 5)

Pour chaque lien interne et chaque tuyau A → B : A doit sortir le porteur, B l'accepter, et
**chaleur** `T_out(A) ≥ T_in_min(B)`, **froid** `T_out(A) ≤ T_in_max(B)` (les noms viennent des `inputs`/`outputs`
du type : pour `pipe_12`, `tank_hot_1.T_out_nominal` 55 °C ≥ `chiller_1.T_drive_min` 45 °C). Un tuyau qui touche un site
simulé doit être `virtual`. Ce contrôle est léger : la référence reste le config check de la gateway (`argosec.siteconfig`).

## Structure de l'AAS généré (`out/aas.json`)

- **Type** `urn:argonauts:aas:type:<type>` : `TechnicalData` (template : paramètres + unité, variante) et `OperationalData` (template : variables, unité, `kind`, `agg`, `formula`).
- **Instance** `urn:argonauts:aas:instance:<machine>`, `derivedFrom` son Type :

| Sous-modèle | Contenu |
|---|---|
| `Nameplate` | `MachineId`, `MachineType`, `Variant`, `SiteId`, `SiteName`, `Device` (ESP32 signataire), `Source`, `Simulated` (true pour tout site3), `TwinOf`, `Emulates` |
| `TechnicalData` | un `Property` par paramètre, qualifiers `unit` + `source` **ou** `estimated_by` |
| `EnergyModel` | `theta` = paramètres `estimated_by` (`UA_loss`, `COP_nominal`) ; `Identified` = true si la machine en a un ; `Estimator` = `rls` |
| `OperationalData` | une variable par `Property` (valeur vide : le live est en OPC UA), qualifiers `unit`, `kind`, `agg`, `optional`, `formula`, `shared_from`, `opcua_path` |
| `Topology` | `Feeds` / `FedBy` (liens internes) + `Pipes` : `pipe_12` (réel) et `pipe_13` (`Virtual` = true) sur les machines et compteurs de leurs ports, avec `ExpectedLossPct` et `LossTolerancePct` |
| `Provenance` | `HederaNetwork`, `HederaTopic` = `0.0.11444106` (`docs/hedera.md`), `ContractHash`, `SignedBy`, `NatsSubject`, `LatestRoot` (vide dans le fichier : rempli en live) |

`LossTolerancePct` = `expected_loss_pct` + marge de la gateway (5 %) = **10 %**, c'est-à-dire le seuil réellement appliqué
par le settlement (`tolerance_pct` dans les messages) ; `ExpectedLossPct` = 5 % (site.json).

## Serveur OPC UA (`serve`)

```
Objects / Argonauts /
  Contract/      Version, Deployment, ContractHash, HederaTopic, HederaTopicUrl, Feed, FeedConnected, LastMessageAt
  <site>/        Name, Source, Simulated
    Proof/       LatestRoot, LatestBatch, BatchState, HederaSeq, HederaTx, UpdatedAt
    <machine>/   Type, Variant, Device, Simulated, TwinOf, Online
      TechnicalData/  paramètres (EngineeringUnits UNECE + description « source » / « estimated_by »)
      Telemetry/      variables du type (P_heater, T_top, flow, Q_cold, ...)
      Provenance/     Kid, Seq, ContractHash, ContractHashMatches, GatewayVersion, VerifiedAt, Source, HederaTopic, LatestRoot
      Record/         dernière période : Batch, PeriodStart/End, N, SeqFirst/Last, Leaf, kWh_<var>
  Pipes/<pipe>/  From, To, Carrier, Kind, Virtual, ExpectedLossPct, LossTolerancePct
    Settlement/  Id, Status, LossPct, ESentKWh, EReceivedKWh, TolerancePct, PeriodStart, Reason, State
```

- `Telemetry` : **SourceTimestamp = `ts` du board, ServerTimestamp = `verified.at`** (acceptation par la gateway).
  `null` dans le paquet → statut `BadNoData` (capteur absent) ; jamais reçu → `BadWaitingForInitialData`.
- `Online` = paquet vérifié depuis moins de 15 s. `Simulated` = true pour site3 (vérifié veut dire *contrôlé*, pas *mesuré*).
- Capteur partagé : `pump_1/Telemetry/flow_rate` reprend `meter_out_1.flow` (même débitmètre, description le dit).
  `pump_2.flow_rate` est optionnel (pas de débitmètre).
- `Q_drive`, `COP_used`, `Q_cold`, `P_pump` sont décrits comme **estimés** ; `Q_cold` = chiller à absorption **émulé**, pas le froid réel du Peltier.
- `Proof/LatestRoot` = la racine Merkle du dernier batch **ancré** (`proof.status`, `kind: batch`, `state: anchored`) ; un batch `pending`/`retrying` ne la change pas.
- Aucune variable n'est inscriptible (test inclus). Pas d'OPC UA sur le MCU : ce serveur tourne sur le laptop.

## Ancien format v1 (pas encore migré)

Le dashboard web, l'éditeur et la commande `add` lisent encore l'**ancien** format (`contract/legacy/site.v1.json`, valeurs
de travail : volume 5 L, UA 0,8 W/K, `chiller_2`, `teg_1`...) avec `validator.py`, `aas_builder_v1.py` et `opcua_legacy.py`.
Ils restent fonctionnels pour ne rien casser, mais **ne reflètent plus le contrat** : ne pas les montrer comme l'état du système.
Leur serveur OPC UA embarqué écoute sur `4841` pour ne pas gêner le serveur v3 (4840) ; leur AAS va dans `out/legacy/aas_v1.json`.
Le dashboard officiel de l'équipe est celui de Youssef Atig (NATS direct).

### Dashboard web (`dashboard/`)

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

### Dashboard interactif (étape 1 : FastAPI + canvas + OPC UA)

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

**Télémétrie** : l'API lit les valeurs comme **client OPC UA** du serveur embarqué (`--opcua opc.tcp://127.0.0.1:4841/argonauts-v1`), donc UAExpert voit la même chose. Les valeurs restent **simulées** (`SimSource`) tant que NATS n'est pas branché ; si OPC UA tombe, le dashboard affiche « pas de données ». À chaque modification, le serveur OPC UA est **relancé** (coupure d'environ une seconde pour les clients externes).
**Sécurité** : écritures refusées si l'en-tête `Origin` n'est pas l'hôte de la page ; pas d'authentification, donc garder `--host 127.0.0.1`. Le serveur OPC UA reste en lecture seule.
**Pas encore fait** : import/export CSV, annuler/rétablir, sélection multiple.


## Ce qui est testé et ce qui ne l'est pas

Testé (`pytest`, 31 tests) : contrôle v3 (contrat valide, les 3 exemples invalides du repo rejetés, tuyau non virtuel vers site3),
`contract_hash` identique à celui de la gateway, AAS (6 Types, 16 Instances, paramètres renommés, `Identified`, `Simulated`,
tuyaux, provenance, relecture JSON), OPC UA alimenté par les **vrais messages** de `docs/dashboard-api.md` (valeurs, horodatages,
unités, capteur partagé, `null`, machine inconnue ignorée, record, `LatestRoot` seulement quand ancré, settlement), écriture refusée ;
anciens tests v1 (dashboard, éditeur).

Testé à la main le 16 Nov sur la vraie pile (nats-server 2.14.3 TLS + `gen_auth.py` + gateway `--dev --sim`, sans Hedera ni Neo4j) :
16 machines reçues via l'utilisateur `aas`, lues par un client OPC UA. Hedera n'étant pas configuré dans ce test, les batches
restaient `retrying` : le passage à `anchored` n'est testé qu'avec le message réel des docs.

**Non testé** : UAExpert lui-même (client asyncua à la place), `--secure` avec le flux NATS, l'envoi vers BaSyx.

## À faire / limites connues

- **Semantic IDs provisoires** (`urn:argonauts:semantic:<nom>`) : à remplacer par ECLASS / IEC 61360.
- TimeSeries, CarbonFootprint et AssetInterfacesDescription ne sont pas générés ; l'AAS n'est pas exposé en I4AAS dans OPC UA.
- `EnergyModel` reprend les valeurs *a priori* de site.json : quand le RLS de Haffouz affine `UA_loss` / `COP_nominal`, c'est un nouveau site.json (nouveau hash).
- Dashboard / éditeur à migrer en v3 (ou à abandonner au profit du dashboard de Youssef Atig).
- Certificats de dev uniquement. Ne jamais commiter `certs/`, ni un mot de passe NATS.

## Contenu du dossier

```
contract/site.json            contrat v3 (copie de site.example.json, mayssam/multi-node)
contract/legacy/              ancien site.json v1 (dashboard/éditeur)
examples/v3/                  site.invalid*.example.json du repo (démo 5, tuyau, unités)
argonauts_aas/contract_v3.py  lecture + contrôle du contrat v3, contract_hash
argonauts_aas/aas_builder.py  AAS v3 (Types + Instances)
argonauts_aas/opcua_server.py serveur OPC UA v3 (flux vérifié)
argonauts_aas/nats_feed.py    abonné NATS (user aas, lecture seule)
argonauts_aas/*_v1, *legacy*  ancien format (dashboard, éditeur)
tests/test_v3.py              tests v3 ; tests/fixtures/feed_examples.json = messages réels de la gateway
tests/test_legacy_v1.py       anciens tests
```
