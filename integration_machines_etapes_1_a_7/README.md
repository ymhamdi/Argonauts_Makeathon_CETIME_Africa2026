# Projet d'intégration des machines de trigénération — étapes 1 à 7

## Objectif

Ce dossier rassemble les livrables des étapes 1 à 6 et une interface locale Flask pour l'étape 7. L'utilisateur peut sélectionner une famille de machines, charger un modèle JSON, compléter sa configuration ou importer un JSON existant, lancer les validations puis intégrer la machine dans l'installation locale.

> **Limite importante :** ce projet gère des configurations JSON et des contrôles de cohérence. Il ne se connecte pas à des équipements industriels réels, à un automate PLC, à OPC UA ou à Modbus. La validation logicielle ne remplace pas la validation d'un ingénieur qualifié.

## Contenu

```text
integration_machines_etapes_1_a_7/
├── README.md
├── etape1_modelisation/
│   └── etape1_familles_machines_trigeneration.json
├── etape2_attributs/
│   └── etape2_attributs_generiques_et_specifiques.json
├── etape3_templates/
│   └── etape3_templates_json_par_famille.json
├── etape4_validation/
│   ├── etape4_schema_validation_machine.json
│   ├── validate_asset.py
│   └── exemple_configuration_pompe_etape4.json
├── etape5_compatibilite/
│   ├── etape5_regles_compatibilite_physique.json
│   ├── validate_plant.py
│   └── exemple_plant_compatibilite_etape5.json
├── etape6_integration/
│   ├── integrate_asset.py
│   ├── integrate_asset_original.py
│   ├── installation_existante_etape6.json
│   └── nouvelle_pompe_etape6.json
├── etape7_interface/
│   ├── app.py
│   ├── requirements.txt
│   ├── etape3_templates_json_par_famille.json
│   ├── etape4_schema_validation_machine.json
│   ├── etape5_regles_compatibilite_physique.json
│   ├── templates/index.html
│   ├── static/style.css
│   └── data/installation.json
└── tests/
    └── test_smoke.py
```

## Étapes 1 à 3 — Modélisation

- Étape 1 recense les huit familles prises en charge : chaudière, cogénération, groupe froid à absorption, groupe froid électrique, échangeur thermique, pompe, stockage thermique et tour de refroidissement.
- Étape 2 définit les champs communs et les champs techniques propres à chaque famille. Les valeurs inconnues doivent rester `null`; ne pas inventer de caractéristiques.
- Étape 3 fournit un modèle JSON réutilisable pour chaque famille et liste les champs techniques obligatoires.

Les fichiers JSON sont conservés dans leurs dossiers respectifs et sont également fournis à l'interface de l'étape 7 sous forme de modèles.

## Étape 4 — Validation d'une machine

Le schéma JSON vérifie la structure d'une machine, les champs obligatoires, les types, les formats et les familles reconnues.

Commande depuis le dossier du projet :

```powershell
cd etape4_validation
python validate_asset.py exemple_configuration_pompe_etape4.json
```

## Étape 5 — Compatibilité physique de l'installation

Les règles portent notamment sur les puissances/capacités positives, les rendements, le COP, les limites constructeur configurées et les connexions entre équipements (existence des équipements, vecteur énergétique, température et capacité).

Commande :

```powershell
cd etape5_compatibilite
python validate_plant.py exemple_plant_compatibilite_etape5.json
```

Les limites min/max de `etape5_regles_compatibilite_physique.json` sont volontairement laissées vides lorsqu'aucune fiche constructeur ou donnée d'ingénierie n'a été fournie. Il faut les renseigner à partir de sources techniques fiables.

## Étape 6 — Intégration contrôlée en ligne de commande

Le script `integrate_asset.py` lit l'installation et la nouvelle machine, applique le schéma et les contrôles physiques, vérifie l'identifiant et le site, puis contrôle les connexions existantes. Il écrit un nouveau fichier de sortie et ne remplace pas le fichier d'entrée.

Exemple :

```powershell
cd etape6_integration
python integrate_asset.py installation_existante_etape6.json nouvelle_pompe_etape6.json installation_acceptee.json
```

Le script `integrate_asset_original.py` conserve également le script reçu pour l'étape 6, avec ses chemins de dépendances adaptés à l'organisation de cette archive.

## Étape 7 — Ouvrir l'interface sur Windows

### Prérequis

- Windows 10 ou Windows 11
- Python 3.10 ou plus récent
- Une connexion Internet au moment de l'installation des dépendances Python

### Installation et démarrage

1. Extraire `integration_machines_etapes_1_a_7.zip`.
2. Ouvrir PowerShell dans le dossier extrait.
3. Installer les dépendances :

```powershell
cd etape7_interface
py -m venv .venv
.\.venv\Scripts\Activate.ps1
py -m pip install --upgrade pip
py -m pip install -r requirements.txt
```

Si PowerShell bloque l'activation de l'environnement virtuel, exécuter cette commande dans la fenêtre PowerShell courante, puis réessayer l'activation :

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
```

4. Démarrer Flask :

```powershell
py app.py
```

5. Ouvrir le navigateur à l'adresse :

```text
http://127.0.0.1:5000
```

Laisser la fenêtre PowerShell ouverte pendant l'utilisation. Pour arrêter le serveur, revenir dans cette fenêtre et appuyer sur `Ctrl+C`.

### Ajouter une machine

1. Dans « Créer depuis une famille de machines », sélectionner une famille puis cliquer sur « Charger le modèle ».
2. Compléter les champs communs (`asset_id`, `asset_name`, `site_id`, `last_updated`, etc.) et les champs techniques obligatoires indiqués par l'interface. Les valeurs techniques inconnues restent `null`.
3. Ou importer directement un fichier JSON déjà préparé.
4. Si la machine doit être reliée à d'autres équipements, saisir les nouvelles connexions dans le champ dédié sous forme de tableau JSON. Sinon, laisser `[]`.
5. Cliquer sur « Valider ». Lire et corriger tous les messages d'erreur.
6. Cliquer sur « Intégrer la machine » seulement après validation réussie.
7. Vérifier que la machine apparaît dans la liste. L'installation mise à jour est enregistrée dans `etape7_interface/data/installation.json`.

### Réinitialiser les données de démonstration

Arrêter Flask (`Ctrl+C`), puis remplacer `etape7_interface/data/installation.json` par une copie de `etape6_integration/installation_existante_etape6.json`. Redémarrer Flask.

**Attention :** cette opération remplace les données locales actuelles de démonstration. Faire une copie de sauvegarde avant.

## Tests

Après l'installation des dépendances depuis `etape7_interface` :

```powershell
py -m pip install -r requirements.txt
cd ..
py -m unittest discover -s tests -v
```

Les scripts des étapes 4, 5 et 6 peuvent aussi être testés avec les commandes indiquées plus haut.

## Notes techniques et limites

- L'interface accepte les configurations JSON selon le schéma de l'étape 4.
- Elle applique les contrôles physiques de l'étape 5, vérifie l'unicité de l'identifiant et la cohérence du `site_id`, puis revalide les connexions de l'installation.
- Les connexions ajoutées via l'interface doivent respecter la structure définie dans les règles de l'étape 5.
- Le stockage est un fichier JSON local. Il ne s'agit pas d'une base de données multi-utilisateur.
- Le serveur est configuré pour une utilisation locale (`127.0.0.1`) et le mode debug est désactivé.
- Les protocoles mentionnés dans les attributs (`OPC UA`, `Modbus`) sont des métadonnées de configuration dans ce prototype, pas des communications actives.
