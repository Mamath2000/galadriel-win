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
make instance-create ID=essai OWNER=moi   # pas d'instance par défaut : en créer une (mot de passe affiché une fois)
echo 'INSTANCE := essai' >> .env.local    # instance visée par make demo / scan / db-*
make demo                                 # 3 scans fictifs dans data/instances/essai/inbox (ou ses propres scans)
make dev                                  # API (rechargement auto) + interface ; Ctrl-C arrête tout
```

Les données sont sous `data/` (`DATA` dans `.env.local` pour une autre racine), voir
[Configuration](configuration.md#répertoires).

L'API écoute sur le port 8000 et l'interface sur le 5173 (voir [Configuration](configuration.md#ports)).

## Commandes

`make help` liste tout.

| Commande | Effet |
|---|---|
| `make dev` / `make start` / `make stop` | Développement (API + Vite) / API seule comme en production / arrêt |
| `make console` | Console web de gestion des instances (API 8010 + Vite 5174) ; premier gestionnaire : à la première ouverture, ou `make manager-create MANAGER=…`, voir [Comptes](comptes.md#console) |
| `make logs [N=100]` | Suit le journal de `make start` |
| `make fmt` / `make lint` / `make test` | ruff format ; ruff + `tsc` ; pytest |
| `make check` | lint + tests + build : ce que lance la CI |
| `make audit` | Vulnérabilités connues : `npm audit` (dépendances livrées du front, bloquant en sévérité élevée) et `pip-audit` (back) ; la CI le lance avec un scan de secrets (gitleaks) |
| `make build` / `make docker-build` | Build des deux interfaces (`dist/`, `dist-console/`) / image locale `galadriel:latest` |
| `make docker-release` / `-minor` / `-major` | Release dev : version +1, build multi-architecture et push Docker Hub, tag git, voir [Release](#release) |
| `make docker-promote` | Prod : l'image `X.Y.Z-dev` devient `X.Y.Z` et `latest`, release GitHub |
| `make publish` | Unraid : récupère la dernière image `dev` et relance la stack |
| `make geonames-import-unraid [COUNTRIES=FR] [REFRESH=1]` | Unraid : importe les lieux GeoNames dans le conteneur, voir [Lieux GeoNames](atelier.md#lieux-geonames) |
| `make docker-direct` / `docker-prune` / `hardened-pin` | Contournement de Docker Hub par ssh / nettoyage du disque / empreinte d'une image publiée |
| `make instance-create ID=… OWNER=…` / `instance-list` / `account-reset ACCOUNT=…` | Console en ligne de commande : créer une instance et son propriétaire / lister / mot de passe temporaire, voir [Comptes](comptes.md#console) |
| `make db-upgrade` / `make db-check [SCHEMA=…]` | Applique les migrations des trois bases / vérifie modèles et migrations |
| `make db-revision SCHEMA=core\|geo\|instance MSG="…"` / `make db-reset` | Génère une migration / recrée la base de l'instance `INSTANCE` |
| `make db-export` / `make db-import IN=…` / `make db-rebuild` | Voir [Base de données](base-de-donnees.md#sauvegarde-et-reconstruction) |
| `make scan [THUMBS=0]` | Indexe la bibliothèque, voir [Bibliothèque et scan](bibliotheque.md) |
| `make geonames-import [COUNTRIES=FR] [REFRESH=1]` | Importe les lieux GeoNames (coordonnées GPS des lieux), voir [Lieux GeoNames](atelier.md#lieux-geonames) |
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
| `server/tests/` | Tests pytest (les tests d'export sont ignorés sans exiftool) ; `test_isolation.py` : étanchéité de toutes les routes entre deux instances |
| `frontend/src/App.tsx`, `router.ts`, `theme.css` | Socle de l'interface : barre du haut, navigation (routage par `#/…`), colonne Bibliothèque, thème sombre |
| `frontend/console.html`, `src/console/` | Interface de la console, construite à part (`vite build --mode console`), palette dans `console.css` |
| `frontend/src/library/` | Consultation : Explorer (décennies, années, mois), chronologie (`Timeline.tsx`), recherche, pages dossier et tag, grille de photos à défilement continu, client de l'API |
| `frontend/src/atelier/` | Atelier : écrans Lots, Trier, Retoucher, Groupes et ordre d'un groupe, outil de recadrage (`CropTool.tsx`), client de l'API |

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
make publish                # Unraid : récupère la dernière image dev et relance la stack
make docker-promote         # prod : X.Y.Z-dev → X.Y.Z + latest (PROMOTE_VERSION=X.Y.Z pour une autre version dev)
```

Une release lance d'abord `make check`. Elle refuse un arbre de travail non commité, ou l'absence de connexion à Docker Hub.
Ensuite elle :
1. met à jour la version (`server/pyproject.toml`, `frontend/package.json` et son verrou) et la commite (« 🔖 Release X.Y.Z ») ;
2. construit l'image **amd64 + arm64**, avec SBOM et provenance, et la pousse sous `dev`, `X.Y.Z-dev` et le hash du commit ;
3. crée le tag git `vX.Y.Z` puis pousse le commit et le tag.

`make docker-promote` (après confirmation, `YES=1` pour s'en passer) republie l'image `X.Y.Z-dev` **telle quelle, sans
rebuild**, sous `X.Y.Z` et `latest`, puis crée la release GitHub `vX.Y.Z` : les notes sont la section « Non publié » du
`CHANGELOG.md`, renommée en version et commitée. Une version déjà en prod est refusée.

### Serveur Unraid

`compose.unraid.yml` est le compose de référence du serveur de test : à copier sur Unraid sous le nom `docker-compose.yml`
(voir [Installation](installation.md#unraid)). Il suit le tag **`mathmath350/galadriel:dev`** : `make publish` récupère
la dernière image `dev` (`docker compose pull`) et relance la stack, sans modifier le compose. Une ligne `image:` épinglée
par empreinte (`:dev@sha256:…`) le fait échouer sans rien changer : la retirer pour suivre `dev`. Retour arrière :
remplacer `:dev` par une version publiée (`:X.Y.Z-dev`) dans le compose du serveur, puis `docker compose up -d`.

Réglages, à mettre dans `.env.local` (gitignoré) :

```make
override UNRAID_SSH := unraid                       # hôte ssh
override UNRAID_DIR := /mnt/user/appdata/galadriel  # dossier du compose sur le serveur
override UNRAID_COMPOSE := docker-compose.yml       # nom du fichier compose
```

`make docker-direct` contourne Docker Hub : build amd64 sans identifiants, image transférée par ssh, service recréé.
Rien n'est publié. Par défaut seul `galadriel` est recréé ; avec la console dans le compose du serveur :
`UNRAID_SERVICE="galadriel console" make docker-direct`.

## Conventions

- Les coins de recadrage sont **normalisés (0..1)**, dans l'ordre haut gauche, haut droite, bas droite, bas gauche ;
  l'image entière = pas de coins.
- Le nom de groupe vient de l'utilisateur : toujours le passer par `service.safe_group` (pas de `..`).
- Les photos sont identifiées par un hash de leur chemin relatif, jamais par un chemin fourni par le client.
- Base : types génériques SQLAlchemy, énumérations en `VARCHAR` + `CHECK` (pas de type `ENUM` natif), aucune fonction
  de date propre à un moteur. Les tests compilent le schéma et les requêtes pour PostgreSQL.
