# Runbook de la démo jury (prototype « Smart & Provable Trigeneration »)

Une commande terminal par action. Chaque commande déclenche l'événement, vérifie ce que le
jury doit voir (lignes `PASS` / `FAIL`), écrit une ligne dans la frise du dashboard
(`gateway/data/demo/events.jsonl`) et laisse la pile dans un état connu.

**Rien n'est truqué dans l'affichage.** Les cartes virtuelles (`security/tools/sim_nodes.py
--profile prototype`) mesurent, signent (Ed25519) et publient comme les vraies cartes ; la
passerelle vérifie, le jumeau compare, le règlement et Hedera tournent normalement. Les
injections (fuite, sonde dans la bouilloire, coupure réseau, remplissage, reset) passent par
`gateway/data/demo/control.json`, lu par le simulateur, et n'existent qu'en mode démo
(`ARGONAUTS_DEV=1`). Seul l'acte « falsification » modifie une base, et c'est une **copie**.
`site3` reste badgé **SIMULÉ** ; quand rien n'arrive, le dashboard n'invente rien.

## 1. Avant le jour J (une fois)

* Windows, PowerShell, depuis la racine du dépôt, venv `.venv` installée
  (`pip install -e "./security[tools]" -e ./gateway`), Docker dans WSL, `infra/.env` complet
  (NATS, Hedera testnet, Neo4j).
* Répétition complète à blanc : `python scripts/demo.py jury all` (≈ 10 min, tout doit être
  `PASS`), puis `python scripts/demo.py stop`.
* Navigateur sur `http://localhost:8080`, plein écran (F11). Écrans utiles : **Vue**
  (carte des nœuds), **Preuve**, **Tuyau**, **Alertes**, **IA**.

## 2. Ordre exact le jour J

| # | Commande | Durée typique |
|---|---|---|
| 0 | `python scripts/demo.py jury start` (10 min avant le passage) | 2 à 4 min |
| 1 | `python scripts/demo.py jury act1` | ~45 s |
| 2 | `python scripts/demo.py jury tamper --step` (Entrée entre les 3 étapes) | ~1 min |
| 3 | `python scripts/demo.py jury netcut off` | ~35 s |
| 4 | `python scripts/demo.py jury netcut on` | ~15 s |
| 5 | `python scripts/demo.py jury leak` | ~20 s |
| 6 | `python scripts/demo.py jury reset` | ~25 s |
| 7 | `python scripts/demo.py jury overheat` | ~40 s |
| 8 | `python scripts/demo.py jury reset` | ~25 s |

Le ballon (thermos 1 L, **pas de résistance**) refroidit d'environ 1 °C/min et le Peltier
ne démarre que si `T_drive ≥ 46 °C` : enchaîner l'acte 1 dans les ~6 min qui suivent un
`start` ou un `reset` (qui remet le ballon à 54 °C). En cas d'attente, faire `jury reset`
juste avant l'acte 1.

## 3. Ce que voit le jury, acte par acte

| Commande | Ce que le jury voit (terminal + dashboard) | Phrase clé | Si ça rate |
|---|---|---|---|
| `jury start` | Terminal : NATS/MQTT TLS, Neo4j, Hedera, passerelle, keeper (`ttl_s 30`), planificateur (plan jury), OPC UA, dashboard ; 17 machines en ligne ; **REMOTE** partout ; premier lot ancré + lien **HashScan** ; premier règlement `pipe_12` **OK**. Dashboard (Vue) : 3 nœuds verts, site3 en pointillés « SIMULÉ ». | « Trois nœuds, chacun signe ses mesures ; la preuve part sur Hedera toutes les minutes. » | Docker arrêté : lancer Docker Desktop puis relancer. Pas de lien HashScan : réseau/miroir lent, `python scripts/demo.py status --links`. Relancer `jury start` est sans danger (idempotent). |
| `jury act1` | REMOTE partout ; **Peltier ON** (relais, 17 W) car `T_drive ≥ 46 °C` ; `T_cold` qui baisse ; **Q1 ≈ Q2** (pertes ~5 %) ; dernier règlement OK ; racine ancrée + lien HashScan ; panneau **« Simulation 24 h » (écran IA), badgé « SIMULATION, PAS UNE MESURE »** : −21 % d'électricité MPC vs planning fixe ; état OPC UA identique. Le chauffage affiche sa consigne (LED) mais ~0 W : pas de résistance. | « Chaque valeur est signée par la carte, vérifiée, réglée et ancrée sur Hedera. Les −21 % sont une simulation 24 h, pas une mesure. » | `Peltier ON` en FAIL : ballon trop froid → `jury reset` puis `jury act1`. Règlement absent : attendre 1 min (période dev = 1 min). OPC UA en FAIL : `python scripts/demo.py stop` puis `jury start`. |
| `jury tamper --step` | (a) vérification de la vraie base contre Hedera : **INTACTE** ; (b) dans une **COPIE**, `T_amb` de site1 modifié (ex. 23,58 → 26,94 °C), enregistrement et racine locale recalculés comme un attaquant soigneux ; (c) vérification de la copie : **FALSIFIÉE**. Dashboard, écran **Preuve** : la période modifiée est surlignée « FALSIFIÉ », la vraie base reste INTACTE. | « Même en recalculant tout localement, on ne peut pas réécrire ce qui est ancré sur Hedera. » | « no anchored batch » : attendre 1 à 2 min après `start`. Miroir Hedera injoignable : réessayer (lecture seule). Sans `--step`, pause de 4 s entre étapes (`--pause 8` pour ralentir). |
| `jury netcut off` | Nœud 1 coupé du réseau : **site1 HORS LIGNE** (~15 s) ; sa carte passe en **local_fallback** (~30 s, pompe 0,6) ; **aucune donnée inventée** (dashboard : « dernière valeur il y a … »). | « Sans réseau, la carte se protège seule avec son planning local ; on n'invente aucune mesure. » | OFFLINE absent : vérifier que le simulateur tourne (`demo.py status`). |
| `jury netcut on` | site1 **EN LIGNE** ; premier heartbeat `local_fallback`, puis **REMOTE en ≤ 10 s** ; aucune lecture stockée pendant la coupure, rien de rejeté. | « Au retour, le pilotage reprend au prochain keep-alive ; le trou reste un trou. » | REMOTE trop lent : le keeper tourne-t-il ? `demo.py status` ; sinon `jury reset`. |
| `jury leak` | Capteur de fuite mouillé : nœud 1 en **SAFE** (badge rouge « SAFE · fuite détectée »), alerte **safety_trip** (écran Alertes + frise), pompe et chauffage à 0, **P_peltier 0 W** sur le nœud 2 (plus de débit : verrou débit), `tank_hot_1.leak = true` signé. Verrouillé. | « La sécurité est dans la carte : elle coupe tout et reste verrouillée jusqu'à un reset humain. » | Pas d'alerte : la passerelle tourne-t-elle avec ce code (`demo.py stop` puis `jury start`) ? |
| `jury reset` | Injections effacées ; alerte safety_trip **levée** ; STM32 redémarré (`boot_safe`) puis **REMOTE** partout (vert) ; thermos rempli à **54 °C**. | « Retour à l'état nominal en une commande. » | Un nœud pas REMOTE : relancer `jury reset` ; sinon `jury start`. |
| `jury overheat` | La sonde T_tank plongée dans l'eau de la bouilloire dépasse **55 °C** (`control.T_safe_trip`) : **SAFE · surchauffe du ballon**, alerte safety_trip, P_peltier 0 W ; sonde ressortie : **toujours SAFE** (verrouillé). Le jumeau peut aussi signaler un écart sur T_top (la sonde ne colle plus au modèle) : c'est attendu. | « 55 °C est un seuil de sécurité de la carte, distinct de la borne du MPC (55 °C) et du clamp du chauffage (59 °C). » | « already in SAFE » : `jury reset` d'abord. |
| `jury all` | Répétition à blanc de tout ce qui précède, durées et résumé PASS/FAIL. | – | Lire la première ligne FAIL ; chaque acte se relance seul. |

## 4. Remise à zéro entre les actes

* Après `leak` ou `overheat` : **toujours** `python scripts/demo.py jury reset` (le mode SAFE est
  verrouillé par conception).
* Après `netcut off` : `python scripts/demo.py jury netcut on` (ou `jury reset`, qui rétablit
  aussi le réseau).
* Avant l'acte 1 si le ballon a refroidi (Peltier OFF) : `jury reset` (remplit le thermos à 54 °C).
* En cas de doute : `python scripts/demo.py stop` puis `python scripts/demo.py jury start`.
* Fin de démo : `python scripts/demo.py stop` (`--stack` pour arrêter aussi NATS/Neo4j).

## 5. Avec les vraies cartes

`python scripts/demo.py jury start --real site1,site2 --native-nats` : site1 et site2 ne
sont plus simulés (site3, le jumeau, l'est toujours). Les mêmes commandes n'injectent plus
rien : elles **affichent l'action physique à faire** et vérifient **exactement les mêmes
messages** (heartbeat `{"mode": "safe", "trip": "leak"}`, alerte `safety_trip`, statut
OFFLINE, etc.) :

| Acte | Action physique |
|---|---|
| `leak` | quelques gouttes d'eau sur le capteur du bac |
| `overheat` | plonger la sonde T_tank dans l'eau de la bouilloire, puis la ressortir |
| `netcut off` / `on` | débrancher / rebrancher le WiFi (ou le routeur) de la carte 1 |
| `reset` | sécher le capteur, sonde dans le thermos, remplir le thermos (~54 °C), bouton RESET de la carte 1 |

## 6. Points techniques utiles

* Contrat (`contract/site.example.json`, v4, changement groupé du 18 nov.) : variable
  `tank_hot_1.leak` (bool, optionnelle), `control.T_safe_trip` = 55 °C, mode STM32 `safe`
  (code 3), Peltier 17 W sur relais, thermos 1 L, canette 33 cl. **Contrat modifié :
  prévenir l'équipe avant merge** (nouveau hash ancré sur Hedera).
* TTL de démo : le keeper envoie `ttl_s 30` (`--ttl-s 30`, refusé hors mode dev) ; le
  contrat garde `setpoint_timeout_s` = 60 ; le firmware n'accepte qu'un raccourcissement.
* Chauffage virtuel : `heater_1.duty` est commandé et signé (LED, OLED, dashboard) mais
  n'apporte aucune chaleur, ni dans la physique simulée ni dans le jumeau : aucune fausse
  alerte jumeau en fonctionnement normal (test : 5 min sans alerte).
* Peltier sur relais : consigne ≥ 0,5 → ON (17 W), sinon OFF ; toujours soumis à
  `T_drive ≥ 46 °C` (arrêt < 45 °C) et, sur le prototype, à un débit d'entraînement ≥ 1 L/min.
* Journaux : `gateway/data/demo/*.log` ; état : `python scripts/demo.py status`.
