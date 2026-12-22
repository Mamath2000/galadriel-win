# Makefile pour Galadriel — `make` ou `make help` liste les commandes
.PHONY: help install dev start stop logs demo lint fmt test build check audit clean version \
        docker-build docker-prune hardened-pin docker-release docker-release-minor docker-release-major docker-promote docker-direct publish geonames-import-unraid \
        db-upgrade db-check db-revision db-reset db-export db-import db-rebuild scan bench geonames-import \
        console instance-create instance-list account-reset manager-create manager-reset
.DEFAULT_GOAL := help

# Source unique de la version : server/pyproject.toml (aligné par les releases sur frontend/package.json)
VERSION := $(shell sed -n 's/^version = "\(.*\)"/\1/p' server/pyproject.toml | head -1)
# Réglages propres à cette machine (gitignoré) : ports figés par `override` et instance des commandes, ex. :
#   override PORT := 8000
#   override WEB_PORT := 5173
#   override CONSOLE_PORT := 8010
#   override CONSOLE_WEB_PORT := 5174
#   INSTANCE := essai
-include .env.local
# Ne jamais passer les ports en ligne de commande : les fixer dans .env.local.
PORT     ?= 8000
WEB_PORT ?= 5173
# Console « Gestion des instances » : API et interface Vite, à part de celles de Galadriel
CONSOLE_PORT     ?= 8010
CONSOLE_WEB_PORT ?= 5174
LOG      ?= info
# Compte SMTP de la console (homelab#458), hors du dépôt : à saisir avec `make env-set FILE=galadriel-smtp VARS="…"` du
# hub (docs/configuration.md#e-mails). Absent : pas d'e-mail, mots de passe temporaires affichés.
SMTP_ENV ?= $(HOME)/.config/homelab-galadriel-smtp.env
# Adresse de Galadriel mise dans les liens des e-mails envoyés en développement
PUBLIC_URL ?= http://localhost:$(WEB_PORT)
# Racine des données (docs/architecture.md) : console/core.db, shared/geonames/, instances/<id>/
DATA     ?= $(CURDIR)/data
# Instance visée par demo, scan et db-* (Galadriel, lui, les sert toutes) : `make instance-create`, puis .env.local
INSTANCE ?=
INSTANCE_DIR = $(DATA)/instances/$(INSTANCE)
LOG_FILE ?= $(DATA)/galadriel.log
VENV     := $(CURDIR)/server/.venv
PY       := $(VENV)/bin/python
RUN_ENV  = export GALADRIEL_DATA=$(DATA) GALADRIEL_API=http://127.0.0.1:$(PORT);
NEED_INSTANCE = @[ -n "$(INSTANCE)" ] || { echo "INSTANCE non renseignée : make instance-create ID=… OWNER=…, puis INSTANCE := <id> dans .env.local"; exit 1; }

help: ## Affiche cette aide
	@grep -hE '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[32m%-22s\033[0m %s\n", $$1, $$2}'

version: ## Affiche la version courante
	@echo $(VERSION)

# --- Installation et développement -------------------------------------------

install: ## Installe les dépendances (venv Python server/.venv, npm ci du front) et vérifie exiftool
	@command -v exiftool >/dev/null || { echo "exiftool manquant : sudo apt install libimage-exiftool-perl"; exit 1; }
	@command -v python3 >/dev/null || { echo "python3 manquant (>= 3.11)"; exit 1; }
	@python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' || { echo "Python >= 3.11 requis"; exit 1; }
	python3 -m venv $(VENV)
	$(PY) -m pip install --quiet --upgrade pip
	$(PY) -m pip install --quiet -e 'server[dev]'
	cd frontend && npm ci

dev: ## Lance l'API (rechargement auto) + l'interface Vite ; Ctrl-C arrête tout
	@[ -x $(PY) ] || { echo "Dépendances absentes : make install"; exit 1; }
	@echo "api : http://localhost:$(PORT)   ·   interface : http://localhost:$(WEB_PORT)   ·   instances : $(DATA)/instances/<id>/"
	@$(RUN_ENV) trap 'trap - INT TERM; kill 0' INT TERM; \
		(cd server && $(PY) -m uvicorn app.main:create_app --factory --reload --host 0.0.0.0 --port $(PORT) --log-level $(LOG)) & \
		(cd frontend && npm run dev -- --host 0.0.0.0 --port $(WEB_PORT) --strictPort) & \
		wait

console: ## Lance la console web de gestion des instances (API + Vite) ; Ctrl-C arrête tout. Premier gestionnaire : make manager-create
	@[ -x $(PY) ] || { echo "Dépendances absentes : make install"; exit 1; }
	@echo "console : http://localhost:$(CONSOLE_WEB_PORT)   ·   api : http://localhost:$(CONSOLE_PORT)"
	@if [ -r "$(SMTP_ENV)" ]; then set -a; . "$(SMTP_ENV)"; set +a; else echo "e-mails : non réglés ($(SMTP_ENV) absent)"; fi; \
		export GALADRIEL_PUBLIC_URL=$(PUBLIC_URL); \
		export GALADRIEL_DATA=$(DATA) GALADRIEL_API=http://127.0.0.1:$(CONSOLE_PORT); trap 'trap - INT TERM; kill 0' INT TERM; \
		(cd server && $(PY) -m uvicorn app.console.app:create_app --factory --reload --host 0.0.0.0 --port $(CONSOLE_PORT) --log-level $(LOG)) & \
		(cd frontend && npm run dev:console -- --host 0.0.0.0 --port $(CONSOLE_WEB_PORT) --strictPort) & \
		wait

start: build ## Build du front puis API seule comme en production (interface servie sur le port de l'API)
	@$(RUN_ENV) export GALADRIEL_STATIC=$(CURDIR)/frontend/dist; \
		cd server && $(PY) -m uvicorn app.main:create_app --factory --host 0.0.0.0 --port $(PORT) --log-level $(LOG) 2>&1 | tee -a $(LOG_FILE)

logs: ## Suit le journal de `make start` (data/galadriel.log) : make logs [N=100]
	@tail -n $${N:-100} -f $(LOG_FILE)

stop: ## Arrête ce qu'ont lancé make dev / make start / make console (processus de server/ et frontend/ de ce dépôt)
	@pids=$$(for p in $$(pgrep -u "$$(id -u)" -f 'uvicorn|vite|npm'); do \
		case "$$(readlink /proc/$$p/cwd 2>/dev/null)" in $(CURDIR)/server|$(CURDIR)/frontend) echo $$p;; esac; \
	done); \
	if [ -z "$$pids" ]; then echo "Rien à arrêter"; exit 0; fi; \
	kill $$pids 2>/dev/null; sleep 1; echo "Arrêté :" $$pids

demo: ## Dépose 3 scans fictifs dans la boîte d'arrivée d'une instance pour voir l'interface [INSTANCE=…]
	$(NEED_INSTANCE)
	@mkdir -p $(INSTANCE_DIR)/inbox
	$(PY) tools/demo_scans.py $(INSTANCE_DIR)/inbox

# --- Instances (console en ligne de commande, homelab#457) --------------------

manager-create: ## Crée un gestionnaire de la console web : make manager-create MANAGER=moi [NAME="Moi"]
	@[ -n "$(MANAGER)" ] || { echo "MANAGER=… requis"; exit 1; }
	@export GALADRIEL_DATA=$(DATA); cd server && $(PY) -m app.console create-manager "$(MANAGER)" $(if $(NAME),--name "$(NAME)")

manager-reset: ## Nouveau mot de passe temporaire pour un gestionnaire de la console : make manager-reset MANAGER=…
	@[ -n "$(MANAGER)" ] || { echo "MANAGER=… requis"; exit 1; }
	@export GALADRIEL_DATA=$(DATA); cd server && $(PY) -m app.console reset-manager "$(MANAGER)"

instance-create: ## Crée une instance et son propriétaire : make instance-create ID=essai OWNER=moi [NAME="Essai"] [EMAIL=…]
	@[ -n "$(ID)" ] && [ -n "$(OWNER)" ] || { echo 'ID=… et OWNER=… requis'; exit 1; }
	@export GALADRIEL_DATA=$(DATA); cd server && $(PY) -m app.console create-instance "$(ID)" --owner "$(OWNER)" \
		$(if $(NAME),--name "$(NAME)") $(if $(EMAIL),--email "$(EMAIL)")

instance-list: ## Liste les instances du registre et leur nombre de comptes
	@export GALADRIEL_DATA=$(DATA); cd server && $(PY) -m app.console list

account-reset: ## Nouveau mot de passe temporaire pour un compte (récupération) : make account-reset ACCOUNT=…
	@[ -n "$(ACCOUNT)" ] || { echo "ACCOUNT=… requis"; exit 1; }
	@export GALADRIEL_DATA=$(DATA); cd server && $(PY) -m app.console reset-password "$(ACCOUNT)"

# --- Bibliothèque ------------------------------------------------------------

scan: ## Indexe la bibliothèque d'une instance (incrémental, reprenable) et prépare les miniatures : make scan [INSTANCE=…] [THUMBS=0]
	$(NEED_INSTANCE)
	@$(RUN_ENV) cd server && $(PY) -m app.library scan --instance "$(INSTANCE)" $(if $(filter 0,$(THUMBS)),--no-thumbs)

# Lieux GeoNames (hors ligne) : pays complets (lieux habités) + villes du monde (> 500 habitants), communs à toutes les
# instances. Fichiers et base dans data/shared/geonames ; REFRESH=1 les retélécharge. Données GeoNames, CC BY 4.0.
COUNTRIES ?= FR
CITIES    ?= cities500
geonames-import: ## Importe les lieux GeoNames dans la base commune (coordonnées GPS des lieux) : make geonames-import [COUNTRIES=FR,BE] [REFRESH=1]
	@$(RUN_ENV) cd server && $(PY) -m app.geo import --countries "$(COUNTRIES)" --cities "$(CITIES)" $(if $(filter 1,$(REFRESH)),--refresh)

PHOTOS ?= 50000
bench: ## Temps de réponse de l'API sur une bibliothèque fictive (index seul) : make bench [PHOTOS=50000]
	@cd server && $(PY) ../tools/bench_library.py --photos $(PHOTOS)

ATELIER_PHOTOS ?= 4000
bench-atelier: ## Temps de réponse de l'API de l'atelier sur un atelier fictif (index en mémoire) : make bench-atelier [ATELIER_PHOTOS=4000]
	@cd server && $(PY) ../tools/bench_atelier.py --photos $(ATELIER_PHOTOS)

# --- Bases de données ---------------------------------------------------------
# Trois schémas, chacun avec son arbre de migrations : core (base commune), geo (GeoNames), instance (index d'une
# bibliothèque). Chaque changement de schéma ajoute une migration (make db-revision SCHEMA=… MSG="..."), appliquée au
# démarrage de l'API : une base existante se met à jour sans être recréée (règle depuis le 2026-11-29, homelab#414).

db-upgrade: ## Applique les migrations : bases communes et toutes les instances (aussi fait au démarrage de l'API)
	@$(RUN_ENV) cd server && $(PY) -m app.db upgrade

db-check: ## Vérifie que les modèles et les migrations concordent (les trois schémas) : make db-check [SCHEMA=core|geo|instance]
	@cd server && $(PY) -m app.db check $(if $(SCHEMA),--schema $(SCHEMA))

db-revision: ## Génère une migration depuis les modèles : make db-revision SCHEMA=core|geo|instance MSG="..."
	@[ -n "$(MSG)" ] && [ -n "$(SCHEMA)" ] || { echo 'SCHEMA=… et MSG="..." requis'; exit 1; }
	@cd server && $(PY) -m app.db revision --schema $(SCHEMA) -m "$(MSG)" && $(PY) -m ruff format app/db/migrations/$(SCHEMA)/versions

db-reset: ## Vide la base d'une instance et la recrée (perd albums, favoris, partages : voir db-rebuild) [INSTANCE=…]
	$(NEED_INSTANCE)
	@$(RUN_ENV) cd server && $(PY) -m app.db reset --instance "$(INSTANCE)"

db-export: ## Exporte albums et favoris d'une instance en JSON (state/backups/ par défaut) : make db-export [INSTANCE=…] [OUT=fichier]
	$(NEED_INSTANCE)
	@$(RUN_ENV) cd server && $(PY) -m app.db export --instance "$(INSTANCE)" $(if $(OUT),"$(abspath $(OUT))")

db-import: ## Réimporte albums et favoris dans une instance : make db-import IN=fichier [INSTANCE=…]
	$(NEED_INSTANCE)
	@[ -n "$(IN)" ] || { echo 'IN=fichier requis'; exit 1; }
	@$(RUN_ENV) cd server && $(PY) -m app.db import --instance "$(INSTANCE)" "$(abspath $(IN))"

db-rebuild: ## Reconstruit la base d'une instance : sauvegarde albums et favoris, vide, recrée, rescanne, réimporte [INSTANCE=…]
	$(NEED_INSTANCE)
	@$(RUN_ENV) cd server && $(PY) -m app.db rebuild --instance "$(INSTANCE)"

# --- Qualité -------------------------------------------------------------------

fmt: ## Formate le code Python (ruff)
	cd server && $(PY) -m ruff format app tests

lint: ## Vérifications statiques : ruff (format + règles) et typage du front (tsc)
	cd server && $(PY) -m ruff format --check app tests
	cd server && $(PY) -m ruff check app tests
	cd frontend && npx tsc --noEmit

test: ## Tests unitaires du back (pytest)
	cd server && $(PY) -m pytest -q

build: ## Build du front : Galadriel (frontend/dist) et la console (frontend/dist-console)
	cd frontend && npm run build

check: lint test build ## Tout ce que lance la CI : lint + tests + build

audit: ## Vulnérabilités connues : npm audit (dépendances livrées du front, bloquant en sévérité élevée), pip-audit (back)
	cd frontend && npm audit --omit=dev --audit-level=high
	cd server && $(PY) -m pip_audit --skip-editable

clean: ## Supprime les artefacts de build
	rm -rf frontend/dist frontend/dist-console server/.pytest_cache server/.ruff_cache

# --- Docker : build, release, publication ----------------------------------------
# Images publiées sur Docker Hub (mathmath350/galadriel). Détails : docs/developpement.md#release.
# Serveur de test Unraid (make publish) : ssh, dossier du compose et fichier compose, à régler dans .env.local.
UNRAID_SSH     ?= unraid
UNRAID_DIR     ?= /mnt/user/appdata/galadriel
UNRAID_COMPOSE ?= docker-compose.yml
UNRAID_RUN      = ssh $(UNRAID_SSH) "sh -c 'cd $(UNRAID_DIR) && $(1)'"

docker-build: ## Construit l'image locale galadriel:latest (sans push)
	bash docker-release.sh build

docker-prune: ## Libère le disque : dist, anciennes images locales (garde latest, dev + version courante), images orphelines, cache buildx > 7 j
	bash docker-release.sh prune

hardened-pin: ## Affiche l'empreinte (digest) d'une image publiée, pour l'épingler dans un compose : make hardened-pin TAG=0.2.0 (défaut : latest)
	@d=$$(docker buildx imagetools inspect mathmath350/galadriel:$(or $(TAG),latest) 2>/dev/null | awk '/^Digest:/ {print $$2; exit}'); \
		if [ -n "$$d" ]; then echo "mathmath350/galadriel@$$d   # mathmath350/galadriel:$(or $(TAG),latest)"; else echo "empreinte introuvable : mathmath350/galadriel:$(or $(TAG),latest)" >&2; exit 1; fi

docker-release: check ## Release dev : version +1 (X.Y.Z+1), commit, build et push Docker Hub (dev, X.Y.Z-dev ; amd64 + arm64), tag git, push
	bash docker-release.sh release

docker-release-minor: check ## Release dev : mineur +1, build remis à 0 (X.Y+1.0), commit, build et push dev, tag git, push
	bash docker-release.sh release-minor

docker-release-major: check ## Release dev : majeur +1, mineur et build à 0 (X+1.0.0), commit, build et push dev, tag git, push
	bash docker-release.sh release-major

docker-promote: ## Prod : publie l'image X.Y.Z-dev telle quelle sous X.Y.Z et latest, release GitHub vX.Y.Z (notes = CHANGELOG « Non publié ») [PROMOTE_VERSION=X.Y.Z] [YES=1]
	PROMOTE_VERSION=$(PROMOTE_VERSION) YES=$(YES) bash docker-release.sh promote

docker-direct: check ## Contournement de Docker Hub : build amd64, image transférée par ssh à Unraid et service recréé [YES=1] [UNRAID_SSH=… UNRAID_DIR=…]
	UNRAID_SSH=$(UNRAID_SSH) UNRAID_DIR=$(UNRAID_DIR) YES=$(YES) bash docker-release.sh direct

publish: ## Unraid : récupère l'image mathmath350/galadriel:dev (tag suivi, sans empreinte) et relance la stack [YES=1]
	@echo "Stack Unraid : $(UNRAID_SSH):$(UNRAID_DIR)/$(UNRAID_COMPOSE)"
	@[ "$(YES)" = 1 ] || { printf "Mettre à jour Galadriel et relancer la stack ? [o/N] "; read a; case "$$a" in o|O|oui|y|Y) ;; *) echo "Annulé"; exit 1 ;; esac; }
	@! $(call UNRAID_RUN,cat $(UNRAID_COMPOSE)) | sed 's/#.*//' | grep -q 'mathmath350/galadriel:dev@sha256:' || \
		{ echo "image épinglée par empreinte dans le compose du serveur : retirer @sha256:… pour suivre :dev, rien modifié" >&2; exit 1; }
	$(call UNRAID_RUN,docker compose -f $(UNRAID_COMPOSE) pull galadriel && docker compose -f $(UNRAID_COMPOSE) up -d && docker compose -f $(UNRAID_COMPOSE) ps && docker image prune -f)

geonames-import-unraid: ## Unraid : importe les lieux GeoNames dans le conteneur galadriel : make geonames-import-unraid [COUNTRIES=FR,BE] [REFRESH=1]
	$(call UNRAID_RUN,docker compose -f $(UNRAID_COMPOSE) exec -T galadriel python -m app.geo import --countries=$(COUNTRIES) --cities=$(CITIES) $(if $(filter 1,$(REFRESH)),--refresh))
