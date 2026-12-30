# Makefile pour Galadriel — `make` ou `make help` liste les commandes
.PHONY: help install install-server check-server check-front lint-server dev dev-syncthing dev-syncthing-stop start stop logs demo lint fmt test build check audit clean version \
        docker-build docker-prune hardened-pin docker-release docker-release-minor docker-release-major docker-promote docker-direct publish \
        db-upgrade db-check db-revision db-reset db-export db-import db-rebuild scan bench captures geonames-import \
        account-reset manager-reset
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
# Interface et API du Syncthing d'essai (make dev-syncthing)
SYNCTHING_PORT   ?= 8384
LOG      ?= info
# Adresse de Galadriel mise dans les liens des e-mails envoyés en développement
PUBLIC_URL ?= http://localhost:$(WEB_PORT)
# Données de développement : les quatre emplacements du serveur (docs/configuration.md#répertoires), sous un seul dossier
DATA     ?= $(CURDIR)/data
DATA_ENV  = export GALADRIEL_CONSOLE_DATA=$(DATA)/console GALADRIEL_INSTANCES=$(DATA)/instances \
            GALADRIEL_INBOX=$(DATA)/inbox GALADRIEL_ARCHIVES=$(DATA)/archives;
# Instance visée par demo, scan et db-* (Galadriel, lui, les sert toutes) : créée dans la console, puis mise dans .env.local
INSTANCE ?=
LOG_FILE ?= $(DATA)/galadriel.log
VENV     := $(CURDIR)/server/.venv
PY       := $(VENV)/bin/python
RUN_ENV  = $(DATA_ENV) export GALADRIEL_API=http://127.0.0.1:$(PORT);
NEED_INSTANCE = @[ -n "$(INSTANCE)" ] || { echo "INSTANCE non renseignée : créer une instance dans la console (make dev), puis INSTANCE := <id> dans .env.local"; exit 1; }

help: ## Affiche cette aide
	@grep -hE '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[32m%-22s\033[0m %s\n", $$1, $$2}'

version: ## Affiche la version courante
	@echo $(VERSION)

# --- Installation et développement -------------------------------------------

install: install-server ## Installe les dépendances (venv Python server/.venv, npm ci du front) et vérifie exiftool
	cd frontend && npm ci

install-server: ## Installe le back seul (venv Python server/.venv) et vérifie exiftool
	@command -v exiftool >/dev/null || { echo "exiftool manquant : sudo apt install libimage-exiftool-perl"; exit 1; }
	@command -v python3 >/dev/null || { echo "python3 manquant (>= 3.11)"; exit 1; }
	@python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' || { echo "Python >= 3.11 requis"; exit 1; }
	python3 -m venv $(VENV)
	$(PY) -m pip install --quiet --upgrade pip
	$(PY) -m pip install --quiet -e 'server[dev]'

# Journal de make dev : écritures et erreurs seulement ; TRACE=1 : toutes les demandes
DEV_LOG = $(if $(TRACE),,--log-config devlog.json)

# Chaque site : son API (rechargement automatique) et son Vite. Le dossier des secrets ne va qu'à la console, comme en production.
DEV_GALADRIEL = ($(RUN_ENV) \
		(cd server && exec $(PY) -m uvicorn app.main:create_app --factory --reload --host 0.0.0.0 --port $(PORT) --log-level $(LOG) $(DEV_LOG)) & \
		(cd frontend && exec npm run dev -- --host 0.0.0.0 --port $(WEB_PORT) --strictPort) & wait)
DEV_CONSOLE = ($(DATA_ENV) export GALADRIEL_CONSOLE_SECRETS=$(DATA)/secrets GALADRIEL_PUBLIC_URL=$(PUBLIC_URL) GALADRIEL_API=http://127.0.0.1:$(CONSOLE_PORT); \
		(cd server && exec $(PY) -m uvicorn app.console.app:create_app --factory --reload --host 0.0.0.0 --port $(CONSOLE_PORT) --log-level $(LOG) $(DEV_LOG)) & \
		(cd frontend && exec npm run dev:console -- --host 0.0.0.0 --port $(CONSOLE_WEB_PORT) --strictPort) & wait)

dev: ## Lance les deux sites, Galadriel et la console (API + Vite, rechargement auto) ; Ctrl-C arrête tout [TRACE=1 : toutes les demandes]
	@[ -x $(PY) ] || { echo "Dépendances absentes : make install"; exit 1; }
	@printf '\n  Console (gestionnaire, instances) : http://localhost:%s\n  Galadriel (photos)                : http://localhost:%s\n  Données                           : %s\n\n' \
		"$(CONSOLE_WEB_PORT)" "$(WEB_PORT)" "$(DATA)"
	@trap 'trap - INT TERM; kill 0' INT TERM; $(DEV_CONSOLE) & $(DEV_GALADRIEL) & wait

# Même image et mêmes montages que le compose ; configuration et clé de l'API sont gardées dans $(DATA)/syncthing.
dev-syncthing: ## Lance un Syncthing d'essai sur les données de dev, à côté de make dev (Docker) ; Ctrl-C l'arrête
	@mkdir -p "$(DATA)/syncthing" "$(DATA)/inbox" "$(DATA)/instances"
	@printf '\n  Interface de Syncthing (y mettre un mot de passe) : http://localhost:%s\n  À saisir dans la console, écran Syncthing         : cette adresse, et la clé (Actions › Configuration › Général)\n\n' \
		"$(SYNCTHING_PORT)"
	@docker run --rm --name galadriel-dev-syncthing \
		-e PUID=$$(id -u) -e PGID=$$(id -g) -e STNOBROWSER=true \
		-p $(SYNCTHING_PORT):8384 -p 22000:22000/tcp -p 22000:22000/udp \
		-v "$(DATA)/syncthing:/var/syncthing/config" \
		-v "$(DATA)/inbox:/var/syncthing/inbox" \
		-v "$(DATA)/instances:/var/syncthing/instances" \
		syncthing/syncthing:2

dev-syncthing-stop: ## Arrête le Syncthing d'essai (make dev-syncthing) ; sa configuration et sa clé sont gardées
	@id=$$(docker ps -q --filter 'name=^/?galadriel-dev-syncthing$$') || exit 1; \
	if [ -z "$$id" ]; then echo "Rien à arrêter"; exit 0; fi; \
	docker stop "$$id" >/dev/null && echo "Arrêté : galadriel-dev-syncthing"

start: build ## Build du front puis API seule comme en production (interface servie sur le port de l'API)
	@$(RUN_ENV) export GALADRIEL_STATIC=$(CURDIR)/frontend/dist; \
		cd server && $(PY) -m uvicorn app.main:create_app --factory --host 0.0.0.0 --port $(PORT) --log-level $(LOG) 2>&1 | tee -a $(LOG_FILE)

logs: ## Suit le journal de `make start` (data/galadriel.log) : make logs [N=100]
	@tail -n $${N:-100} -f $(LOG_FILE)

stop: ## Arrête ce qu'ont lancé make dev / make start (processus de server/ et frontend/ de ce dépôt)
	@pids=$$(for p in $$(pgrep -u "$$(id -u)" -f 'uvicorn|vite|npm'); do \
		case "$$(readlink /proc/$$p/cwd 2>/dev/null)" in $(CURDIR)/server|$(CURDIR)/frontend) echo $$p;; esac; \
	done); \
	if [ -z "$$pids" ]; then echo "Rien à arrêter"; exit 0; fi; \
	kill $$pids 2>/dev/null; sleep 1; echo "Arrêté :" $$pids

demo: ## Dépose 3 scans fictifs dans la boîte d'arrivée d'une instance pour voir l'interface [INSTANCE=…]
	$(NEED_INSTANCE)
	@mkdir -p $(DATA)/inbox/$(INSTANCE)
	$(PY) tools/demo_scans.py $(DATA)/inbox/$(INSTANCE)

# --- Mots de passe perdus (le reste se fait dans la console) --------------------

manager-reset: ## Nouveau mot de passe temporaire pour un gestionnaire de la console : make manager-reset MANAGER=…
	@[ -n "$(MANAGER)" ] || { echo "MANAGER=… requis"; exit 1; }
	@$(DATA_ENV) cd server && $(PY) -m app.console reset-manager "$(MANAGER)"

account-reset: ## Nouveau mot de passe temporaire pour un compte (récupération) : make account-reset ACCOUNT=…
	@[ -n "$(ACCOUNT)" ] || { echo "ACCOUNT=… requis"; exit 1; }
	@$(DATA_ENV) cd server && $(PY) -m app.console reset-password "$(ACCOUNT)"

# --- Bibliothèque ------------------------------------------------------------

scan: ## Indexe la bibliothèque d'une instance (incrémental, reprenable) et prépare les miniatures : make scan [INSTANCE=…] [THUMBS=0]
	$(NEED_INSTANCE)
	@$(RUN_ENV) cd server && $(PY) -m app.library scan --instance "$(INSTANCE)" $(if $(filter 0,$(THUMBS)),--no-thumbs)

# Lieux GeoNames (hors ligne) : pays complets (lieux habités) + villes du monde (> 500 habitants), communs à toutes les
# instances. Fichiers et base dans data/console/geonames ; REFRESH=1 les retélécharge. Données GeoNames, CC BY 4.0.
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

ONLY ?=
captures: build ## Refait les captures d'écran de la documentation (docs/img), sans donnée réelle : make captures [ONLY="explorer carte"]
	@$(PY) -c 'import playwright' 2>/dev/null || { echo "Playwright manquant : $(PY) -m pip install playwright && $(PY) -m playwright install chromium"; exit 1; }
	@$(PY) tools/captures/shoot.py $(ONLY)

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

lint: lint-server ## Vérifications statiques : ruff (format + règles) et typage du front (tsc)
	cd frontend && npx tsc --noEmit

lint-server: ## ruff (format + règles)
	cd server && $(PY) -m ruff format --check app tests
	cd server && $(PY) -m ruff check app tests

# Un processus par cœur, 8 au plus ; un seul processus : make test PYTEST_PARALLEL=
PYTEST_PARALLEL ?= -n auto --maxprocesses 8 --dist worksteal
test: ## Tests unitaires du back (pytest, en parallèle)
	cd server && $(PY) -m pytest -q $(PYTEST_PARALLEL)

build: ## Build du front : Galadriel (frontend/dist) et la console (frontend/dist-console)
	cd frontend && npm run build

check: check-server check-front ## Tout : check-server + check-front (la CI ne lance que ce qui a changé)

check-server: lint-server test ## Back seul : ruff + pytest

check-front: build ## Front seul : tsc + build des deux interfaces

# CVE-2026-137940 (Pillow, module ImageMath, que Galadriel n'utilise pas) : aucune version corrigée au 2026-12-23.
# Retirer l'exception dès que Pillow en publie une.
AUDIT_IGNORE = --ignore-vuln CVE-2026-137940
audit: ## Vulnérabilités connues : npm audit (dépendances livrées du front, bloquant en sévérité élevée), pip-audit (back)
	cd frontend && npm audit --omit=dev --audit-level=high
	cd server && $(PY) -m pip_audit --skip-editable $(AUDIT_IGNORE)

clean: ## Supprime les artefacts de build
	rm -rf frontend/dist frontend/dist-console server/.pytest_cache server/.ruff_cache

# --- Docker : build, release, publication ----------------------------------------
# Images publiées sur Docker Hub (mathmath350/galadriel). Détails : docs/developpement.md#release.
# Serveur à mettre à jour (make publish, docker-direct) : propre à chacun, à régler dans .env.local
# (gitignoré), docs/developpement.md#mettre-à-jour-un-serveur.
DEPLOY_SSH     ?=
DEPLOY_DIR     ?=
DEPLOY_COMPOSE ?= docker-compose.yml
PUBLISH_TAG     = $(or $(TAG),$(VERSION)-dev)
DEPLOY_RUN      = ssh $(DEPLOY_SSH) "sh -c 'cd $(DEPLOY_DIR) && $(1)'"
NEED_DEPLOY = @[ -n "$(DEPLOY_SSH)" ] && [ -n "$(DEPLOY_DIR)" ] || { echo "DEPLOY_SSH et DEPLOY_DIR non renseignés : à mettre dans .env.local (docs/developpement.md)"; exit 1; }

docker-build: ## Construit l'image locale galadriel:latest (sans push)
	bash docker-release.sh build

docker-prune: ## Libère le disque : dist, anciennes images locales (garde latest, dev + version courante), images orphelines, cache buildx au-delà de 15 Go par builder
	bash docker-release.sh prune

hardened-pin: ## Affiche l'empreinte (digest) d'une image publiée, pour l'épingler dans un compose : make hardened-pin TAG=0.2.0 (défaut : latest)
	@d=$$(docker buildx imagetools inspect mathmath350/galadriel:$(or $(TAG),latest) 2>/dev/null | awk '/^Digest:/ {print $$2; exit}'); \
		if [ -n "$$d" ]; then echo "mathmath350/galadriel@$$d   # mathmath350/galadriel:$(or $(TAG),latest)"; else echo "empreinte introuvable : mathmath350/galadriel:$(or $(TAG),latest)" >&2; exit 1; fi

docker-release: check ## Release dev : version +1 (X.Y.Z+1), commit, build et push Docker Hub (dev, X.Y.Z-dev ; amd64), tag git, push
	bash docker-release.sh release

docker-release-minor: check ## Release dev : mineur +1, build remis à 0 (X.Y+1.0), commit, build et push dev, tag git, push
	bash docker-release.sh release-minor

docker-release-major: check ## Release dev : majeur +1, mineur et build à 0 (X+1.0.0), commit, build et push dev, tag git, push
	bash docker-release.sh release-major

docker-promote: ## Prod : publie l'image X.Y.Z-dev telle quelle sous X.Y.Z et latest, release GitHub vX.Y.Z (notes = CHANGELOG « Non publié ») [PROMOTE_VERSION=X.Y.Z] [YES=1]
	PROMOTE_VERSION=$(PROMOTE_VERSION) YES=$(YES) bash docker-release.sh promote

docker-direct: check ## Contournement de Docker Hub : build amd64, image transférée par ssh au serveur et service recréé [YES=1]
	$(NEED_DEPLOY)
	DEPLOY_SSH="$(DEPLOY_SSH)" DEPLOY_DIR="$(DEPLOY_DIR)" YES=$(YES) bash docker-release.sh direct

publish: ## Met à jour le serveur (DEPLOY_SSH, DEPLOY_DIR) : récupère l'image, fixe sa version dans le .env et relance la stack [TAG=X.Y.Z-dev, défaut : version courante] [YES=1]
	$(NEED_DEPLOY)
	@echo "$(PUBLISH_TAG)" | grep -Eq '^[A-Za-z0-9_][A-Za-z0-9._-]*$$' || { echo "tag invalide : $(PUBLISH_TAG)" >&2; exit 1; }
	@$(call DEPLOY_RUN,cat $(DEPLOY_COMPOSE)) | sed 's/#.*//' | grep -Eq 'mathmath350/galadriel:\$$\{GALADRIEL_TAG[^}]*\}[[:space:]]*$$' || \
		{ echo "le compose du serveur doit utiliser mathmath350/galadriel:\$${GALADRIEL_TAG:-dev}, sans @sha256:… ; rien modifié" >&2; exit 1; }
	@echo "Stack : $(DEPLOY_SSH):$(DEPLOY_DIR)/$(DEPLOY_COMPOSE)"
	@$(call DEPLOY_RUN,grep ^GALADRIEL_TAG= .env || echo GALADRIEL_TAG non réglé) | sed 's/^/Actuel : /'
	@echo "Nouveau : GALADRIEL_TAG=$(PUBLISH_TAG)"
	@[ "$(YES)" = 1 ] || { printf "Mettre à jour Galadriel et relancer la stack ? [o/N] "; read a; case "$$a" in o|O|oui|y|Y) ;; *) echo "Annulé"; exit 1 ;; esac; }
	$(call DEPLOY_RUN,GALADRIEL_TAG=$(PUBLISH_TAG) docker compose -f $(DEPLOY_COMPOSE) pull galadriel)
	$(call DEPLOY_RUN,if grep -q ^GALADRIEL_TAG= .env; then sed -i \"s/^GALADRIEL_TAG=.*/GALADRIEL_TAG=$(PUBLISH_TAG)/\" .env; else { echo; echo GALADRIEL_TAG=$(PUBLISH_TAG); } >> .env; fi)
	$(call DEPLOY_RUN,docker compose -f $(DEPLOY_COMPOSE) up -d && docker compose -f $(DEPLOY_COMPOSE) ps && docker image prune -f)
