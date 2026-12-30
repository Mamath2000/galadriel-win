---
title: Développement
description: Lancement local, commandes make, structure du code et conventions de Galadriel
sidebar_position: 10
---

# Développement

Back **FastAPI** (`server/`), front **React + Vite + TypeScript** (`frontend/`).

## Lancement local

```bash
make install                              # venv Python (server/.venv) + npm ci ; vérifie exiftool
make dev                                  # console http://localhost:5174, Galadriel http://localhost:5173 ; Ctrl-C arrête tout
# dans la console : créer le gestionnaire, puis une instance (« essai ») et son propriétaire
echo 'INSTANCE := essai' >> .env.local    # instance visée par make demo / scan / db-*
make demo                                 # 3 scans fictifs dans data/inbox/essai (ou ses propres scans)
```

Les données sont sous `data/` (`DATA` dans `.env.local` pour une autre racine), voir
[Configuration](configuration.md#répertoires).

L'API écoute sur le port 8000 et l'interface sur le 5173 (voir [Configuration](configuration.md#ports)).

Le journal de `make dev` ne montre que les écritures et les demandes refusées ou en erreur ; `make dev TRACE=1` les montre toutes.

## Commandes

`make help` liste tout.

| Commande | Effet |
|---|---|
| `make dev` / `make start` / `make stop` | Développement : Galadriel et la console (API + Vite) / API seule comme en production / arrêt |
| `make dev-syncthing` | Syncthing d'essai sur les données de dev, à lancer à côté de `make dev` (Docker ; Ctrl-C l'arrête) : dans la console, écran Syncthing, donner `http://localhost:8384` et la clé de son interface |
| `make dev-syncthing-stop` | Arrête le Syncthing d'essai ; sa configuration et sa clé sont gardées |
| `make logs [N=100]` | Suit le journal de `make start` |
| `make fmt` / `make lint` / `make test` | ruff format ; ruff + `tsc` ; pytest, un processus par cœur, 8 au plus (`make test PYTEST_PARALLEL=` : un seul) |
| `make check` | Tout : `make check-server` (ruff + pytest) et `make check-front` (`tsc` + build). La CI lance à chaque push ce qui a changé, et tout, Windows compris, pour une release |
| `make audit` | Vulnérabilités connues : `npm audit` (dépendances livrées du front, bloquant en sévérité élevée) et `pip-audit` (back) ; la CI le lance avec un scan de secrets (gitleaks) |
| `make build` / `make docker-build` | Build des deux interfaces (`dist/`, `dist-console/`) / image locale `galadriel:latest` |
| `make docker-release` / `-minor` / `-major` | Release dev : version +1, build amd64 et push Docker Hub, tag git, voir [Release](#release) |
| `make docker-promote` | Prod : l'image `X.Y.Z-dev` devient `X.Y.Z` et `latest`, release GitHub |
| `make publish` | Met à jour un serveur : récupère l'image, fixe sa version dans le `.env` et relance la stack (`TAG=X.Y.Z-dev` pour une autre version), voir [Mettre à jour un serveur](#mettre-à-jour-un-serveur) |
| `make docker-direct` / `docker-prune` / `hardened-pin` | Contournement de Docker Hub par ssh / nettoyage du disque / empreinte d'une image publiée |
| `make account-reset ACCOUNT=…` / `manager-reset MANAGER=…` | Mot de passe perdu d'un compte / d'un gestionnaire : en donne un temporaire, voir [Comptes](comptes.md#console) |
| `make db-upgrade` / `make db-check [SCHEMA=…]` | Applique les migrations des trois bases / vérifie modèles et migrations |
| `make db-revision SCHEMA=core\|geo\|instance MSG="…"` / `make db-reset` | Génère une migration / recrée la base de l'instance `INSTANCE` |
| `make db-export` / `make db-import IN=…` / `make db-rebuild` | Voir [Base de données](base-de-donnees.md#sauvegarde-et-reconstruction) |
| `make scan [THUMBS=0]` | Indexe la bibliothèque, voir [Bibliothèque et scan](bibliotheque.md) |
| `make geonames-import [COUNTRIES=FR] [REFRESH=1]` | Importe les lieux GeoNames (coordonnées GPS des lieux), voir [Lieux GeoNames](atelier.md#lieux-geonames) |
| `make captures [ONLY="explorer carte"]` | Refait les captures de la documentation, voir [Captures d'écran](#captures-décran) |
| `make bench [PHOTOS=50000]` | Temps de réponse de l'API sur une bibliothèque fictive, voir [Temps de réponse](bibliotheque.md#temps-de-réponse) |

## Structure

| Chemin | Contenu |
|---|---|
| `server/app/main.py` | Application frontale : connexion, sessions, liens reçus par e-mail, ouverture d'un lien secret, interface |
| `server/app/hub.py`, `instance_app.py` | Ouverture des instances et aiguillage des requêtes ; application d'une instance (toutes les routes de sa photothèque), voir [Architecture](architecture.md#une-application-par-instance) |
| `server/app/service.py` | Boîte d'arrivée, aperçus, export |
| `server/app/images.py`, `dng.py` | Chargement des images et RAW, détection des bords, redressement |
| `server/app/metadata.py` | Écriture des métadonnées (exiftool) |
| `server/app/instance.py`, `registry.py` | Objet `Instance` et arborescence `InstancePaths` ; registre des instances dans la base commune |
| `server/app/auth/` | Comptes, garde et droits ; `sessions.py` : mots de passe, sessions et connexion, communs aux comptes et aux gestionnaires |
| `server/app/mail/` | E-mails : file (`queue.py`), textes (`templates.py`), liens à usage unique (`links.py`), réglages (`config.py`), envoi par la console (`sender.py`), voir [Architecture](architecture.md#e-mails) |
| `server/app/console/` | Console : application web (`app.py`), gestionnaires (`managers.py`), actions sur les instances (`hosting.py`), écran E-mails (`mails.py`), ligne de commande `python -m app.console` |
| `server/app/db/` | Trois bases : commune (`core.py`), GeoNames (`geo.py`), instance (`models.py`, requêtes, sauvegarde) ; un arbre Alembic par base (`migrations/<schéma>/`), commandes `python -m app.db` |
| `server/app/library/` | Scanner : parcours, règle de date (`dates.py`), exiftool en `-stay_open`, miniatures, tâche de fond de l'API, `python -m app.library scan` |
| `server/app/atelier/` | Fichiers de l'atelier : JSON par photo, `plan.json`, groupes (`groups.py`), ouverture (`inbox.py`), exécution du plan (`execute.py`), routes `/api/atelier` (`api.py`) |
| `tools/bench_library.py` | Banc d'essai de l'API (`make bench`) |
| `tools/captures/` | Captures d'écran : photos fictives (`scenes.py`), Galadriel de démonstration (`demo.py`), prises de vue (`shoot.py`) |
| `server/tests/` | Tests pytest (les tests d'export sont ignorés sans exiftool) ; `test_isolation.py` : étanchéité de toutes les routes entre deux instances |
| `frontend/src/App.tsx`, `router.ts`, `theme.css` | Socle de l'interface : barre du haut, navigation (routage par `#/…`), thème sombre |
| `frontend/src/Menu.tsx`, `SidePanel.tsx`, `menu.css` | [Menu de gauche](interface.md#menu), et panneau réglable des écrans Dossiers, Chronologie et Personnes |
| `frontend/console.html`, `src/console/` | Interface de la console, construite à part (`vite build --mode console`), palette dans `console.css` |
| `frontend/src/library/` | Consultation : Explorer (décennies, années, mois), chronologie (`Timeline.tsx`), recherche, pages dossier et tag, grille de photos à défilement continu, client de l'API |
| `frontend/src/atelier/` | Atelier : écrans Lots, Trier, Retoucher, Groupes et ordre d'un groupe, outil de recadrage (`CropTool.tsx`), client de l'API |

## Captures d'écran

`make captures` refait les images de `docs/img/`, sans aucune donnée réelle : les photos sont dessinées, la famille est inventée.
Le moteur de GalWin, le site et la console sont les vrais, lancés le temps des captures dans un dossier temporaire et sur
des ports libres. Seuls sont simulés la fenêtre de GalWin (le pont avec le PC) et la reconnaissance des visages et des doublons.

```bash
server/.venv/bin/python -m pip install playwright            # une fois
server/.venv/bin/python -m playwright install chromium       # une fois
make captures                                                # toutes, en une minute environ
make captures ONLY="explorer carte"                          # certaines seulement
```

Sous Windows, avec le Chrome ou le Edge déjà installé, après la construction du front :
`.venv\Scripts\python tools\captures\shoot.py --browser chrome`.

- Ajouter un écran : une ligne dans `captures()` (`shoot.py`), et sa mise en scène dans `demo.py` au besoin.
- La commande échoue si une page a une erreur, ou si un chemin ou un nom de la machine est à l'écran.
- La carte demande Internet (fond OpenStreetMap).
- Les dates changent à chaque fois, donc toutes les images aussi : ne refaire que celles des écrans modifiés.

## Release

Même principe que homelab-manager. Les images sont publiées sur **Docker Hub** (`mathmath350/galadriel`) en deux temps :
chaque release part sur le canal **dev** (tags `dev`, `X.Y.Z-dev` et le hash du commit) ; seule la **promotion** publie la
prod (`X.Y.Z` et `latest`). La version vit dans `server/pyproject.toml` (source unique) ; la release l'aligne sur
`frontend/package.json`.

```bash
docker login
make docker-release         # X.Y.Z → X.Y.Z+1
make docker-release-minor   # X.Y.Z → X.Y+1.0
make docker-release-major   # X.Y.Z → X+1.0.0
make publish                # serveur : récupère l'image, fixe sa version dans le .env et relance la stack
make docker-promote         # prod : X.Y.Z-dev → X.Y.Z + latest (PROMOTE_VERSION=X.Y.Z pour une autre version dev)
```

Une release lance d'abord `make check`. Elle refuse un arbre de travail non commité, ou l'absence de connexion à Docker Hub.
Ensuite elle :
1. met à jour la version (`server/pyproject.toml`, `frontend/package.json` et son verrou) et la commite (« 🔖 Release X.Y.Z ») ;
2. construit l'image **amd64** (`PLATFORMS=linux/amd64,linux/arm64` pour y ajouter ARM, en émulation, bien plus lent), avec SBOM et provenance, et la pousse sous `dev`, `X.Y.Z-dev` et le hash du commit ;
3. crée le tag git `vX.Y.Z` puis pousse le commit et le tag.

Le tag déclenche le workflow `galwin.yml`, qui construit l'[installeur de GalWin](galwin.md#paquet-windows) et le joint à
une **préversion** GitHub `vX.Y.Z` (une dizaine de minutes).

`make docker-promote` (après confirmation, `YES=1` pour s'en passer) republie l'image `X.Y.Z-dev` **telle quelle, sans
rebuild**, sous `X.Y.Z` et `latest`, puis fait de la préversion la release GitHub `vX.Y.Z`, que GalWin propose alors comme mise à jour : les notes sont la section « Non publié » du
`CHANGELOG.md`, renommée en version et commitée. Une version déjà en prod est refusée.

### Mettre à jour un serveur

`make publish` met à jour, par ssh, un serveur [déjà installé](installation.md) : il récupère l'image `X.Y.Z-dev` de la version
courante (`server/pyproject.toml`), la fixe dans le `.env` du serveur (`GALADRIEL_TAG=X.Y.Z-dev`), puis relance la stack. Il
montre le tag en place et le nouveau avant de demander confirmation ; si l'image n'existe pas, rien n'est modifié.

Retour arrière, ou autre version : `make publish TAG=X.Y.Z-dev`. Le compose n'est jamais modifié : sa ligne `image:` doit
utiliser `${GALADRIEL_TAG:-dev}`, sans empreinte (`@sha256:…`), sinon la commande s'arrête sans rien changer. Un `docker compose
pull` lancé sur le serveur reste sur la version fixée.

Le serveur est propre à chacun : rien n'est réglé par défaut, tout va dans `.env.local` (gitignoré).

```make
DEPLOY_SSH := serveur                  # hôte ssh
DEPLOY_DIR := /chemin/du/compose       # dossier du compose sur le serveur
DEPLOY_COMPOSE := docker-compose.yml   # facultatif : nom du fichier compose
```

`make docker-direct` contourne Docker Hub : build amd64 sans identifiants, image transférée par ssh, service recréé.
Rien n'est publié. Par défaut seul `galadriel` est recréé ; avec la console :
`DEPLOY_SERVICE="galadriel console" make docker-direct`.

## Conventions

- Les coins de recadrage sont **normalisés (0..1)**, dans l'ordre haut gauche, haut droite, bas droite, bas gauche ;
  l'image entière = pas de coins.
- Le nom de groupe vient de l'utilisateur : toujours le passer par `service.safe_group` (pas de `..`).
- Les photos sont identifiées par un hash de leur chemin relatif, jamais par un chemin fourni par le client.
- Base : types génériques SQLAlchemy, énumérations en `VARCHAR` + `CHECK` (pas de type `ENUM` natif), aucune fonction
  de date propre à un moteur. Les tests compilent le schéma et les requêtes pour PostgreSQL.
