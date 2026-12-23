---
title: Configuration
description: Variables d'environnement, répertoires et ports de Galadriel
sidebar_position: 2
---

# Configuration

## Variables d'environnement

Modèle : `.env.example`. Les valeurs par défaut sont celles d'un lancement local hors Docker ; l'image Docker fixe
la racine des données à `/data`.

| Variable | Défaut | Image Docker | Rôle |
|---|---|---|---|
| `GALADRIEL_DATA` | `./data` | `/data` | Racine des données : base commune, lieux GeoNames et instances, voir [Répertoires](#répertoires) |
| `GALADRIEL_ROLE` | `viewer` | `viewer` | Rôle du processus (homelab#509) : `viewer`, le serveur visualiseur, sans route de modification ; `editor`, le moteur local de GalWin, posé par son lanceur seulement. Toute autre valeur vaut `viewer`. Voir [Architecture](architecture.md#un-rôle-par-processus--visualiseur-ou-éditeur) |
| `GALADRIEL_LIBRARY_<ID>` | non défini | idem | Dossier de la bibliothèque de l'instance `<ID>` (identifiant en majuscules) à la place de `instances/<id>/library` ; les autres dossiers de l'instance restent sous `GALADRIEL_DATA`. Utilisé par [GalWin](galwin.md) (homelab#506) |
| `GALADRIEL_ATELIER_<ID>` | non défini | idem | Dossier de l'atelier de l'instance `<ID>` à la place de `inbox/<id>/.atelier`. Utilisé par [GalWin](galwin.md) pour le dossier atelier que Syncthing partage avec le serveur (homelab#507) |
| `GALADRIEL_INBOX_<ID>` | non défini | idem | Boîte d'arrivée de l'instance `<ID>` à la place de `inbox/<id>` (l'atelier par défaut la suit). Dossier de dépôt choisi à l'installation de [GalWin](galwin.md) (homelab#513) |
| `GALADRIEL_ARCHIVE_<ID>` | non défini | idem | Dossier d'archive de l'instance `<ID>` (originaux, RAW et JSON après export) à la place de `instances/<id>/archive`. Choisi à l'installation de [GalWin](galwin.md) (homelab#513) |
| `GALADRIEL_MAX_SCANS` | `1` | idem | Scans de bibliothèque menés en même temps, toutes instances confondues ; les autres attendent leur tour |
| `GALADRIEL_SESSION_IDLE_HOURS` / `GALADRIEL_SESSION_DAYS` | `12` / `7` | idem | Fin d'une session sans utilisation / fin absolue, voir [Comptes](comptes.md#sessions) |
| `GALADRIEL_COOKIE_SECURE` | vide | vide | `true` / `false` forcent l'attribut `Secure` du cookie de session ; vide = selon la requête |
| `GALADRIEL_TRUST_PROXY` | vide | vide | Adresse exacte du proxy inverse de confiance (`X-Forwarded-For`, `X-Forwarded-Proto`) |
| `GALADRIEL_TRASH_DAYS` | `30` | idem | Jours pendant lesquels une suppression reste restaurable, voir [Historique et corbeille](bibliotheque.md#historique-annulation-et-corbeille) |
| `GALADRIEL_PUBLIC_URL`, `GALADRIEL_SMTP_*` | vide | vide | Console seulement : envoi des e-mails, voir [E-mails](#e-mails) |
| `GALADRIEL_SYNCTHING_*` | vide | vide | Console seulement : API de Syncthing, voir [Syncthing](#syncthing) |
| `GALADRIEL_INBOX_NOTICE_HOUR` | `9` | idem | Heure locale (`TZ`) à partir de laquelle part l'e-mail quotidien des photos en attente (homelab#472) |
| `GALADRIEL_STATIC` | non défini | `/app/static` | Répertoire du build de l'interface, servi par l'API |
| `GALADRIEL_CONSOLE_STATIC` | non défini | `/app/static-console` | Répertoire du build de la console, servi par son processus |
| `GALADRIEL_API` | `http://127.0.0.1:8000` | — | Développement seulement : adresse de l'API pour le proxy de Vite |

## E-mails

La **console** seule envoie les e-mails ([Architecture](architecture.md#e-mails)) : ces variables vont dans son
environnement, pas dans celui de Galadriel. S'il en manque une, rien n'est envoyé et les mots de passe temporaires
s'affichent comme avant ; l'écran **E-mails** de la console dit laquelle.

| Variable | Défaut | Rôle |
|---|---|---|
| `GALADRIEL_PUBLIC_URL` | vide | Adresse de Galadriel vue par les destinataires (`https://…`), mise dans les liens |
| `GALADRIEL_SMTP_HOST` | vide | Serveur SMTP (Orange : `smtp.orange.fr`) |
| `GALADRIEL_SMTP_USER` / `GALADRIEL_SMTP_PASSWORD` | vide | Compte d'envoi ; les deux, ou aucun |
| `GALADRIEL_SMTP_FROM` | vide | Adresse d'expédition, en général celle du compte |
| `GALADRIEL_SMTP_FROM_NAME` | `Galadriel` | Nom affiché |
| `GALADRIEL_SMTP_SECURITY` | `ssl` | `ssl` (TLS dès la connexion), `starttls`, ou `none` (relais local sans compte) ; le certificat du serveur est toujours vérifié |
| `GALADRIEL_SMTP_PORT` | `465`, `587` ou `25` | Selon `GALADRIEL_SMTP_SECURITY` |

Le compte SMTP est dans un fichier à part, hors du dépôt, en mode 600 (modèle : `smtp.env.example`). Depuis le hub homelab, la saisie est masquée :

```bash
make env-set FILE=galadriel-smtp VARS="GALADRIEL_SMTP_HOST GALADRIEL_SMTP_USER GALADRIEL_SMTP_PASSWORD GALADRIEL_SMTP_FROM"
```

- **Développement** : `make console` lit ce fichier (`~/.config/homelab-galadriel-smtp.env`, variable `SMTP_ENV`). Les
  liens mènent à `http://localhost:5173` (variable `PUBLIC_URL` du Makefile).
- **Serveur** : le copier sous le nom `smtp.env` à côté du compose, qui le donne à la console seulement, mettre
  `GALADRIEL_PUBLIC_URL` dans le `.env`, puis `docker compose up -d console`.

Vérifier ensuite dans la console, écran **E-mails** : enregistrer son adresse, puis **Envoyer un e-mail de test**.

## Syncthing

La **console** seule parle à l'API de Syncthing ([Syncthing et téléphone](syncthing.md)) : comme le compte SMTP, sa clé
n'est jamais dans `GALADRIEL_DATA`, que Galadriel, exposé, lit aussi.

| Variable | Défaut | Rôle |
|---|---|---|
| `GALADRIEL_SYNCTHING_URL` | vide | Adresse de l'API vue de la console : `http://galadriel-syncthing:8384` (réseau du compose) |
| `GALADRIEL_SYNCTHING_API_KEY` | vide | Clé de l'API ; le service `syncthing` reçoit la même (`STGUIAPIKEY`) |
| `GALADRIEL_SYNCTHING_INBOX` | `/var/syncthing/inbox` | Où Syncthing voit `GALADRIEL_DATA/inbox` |
| `GALADRIEL_SYNCTHING_INSTANCES` | `/var/syncthing/instances` | Où Syncthing voit `GALADRIEL_DATA/instances` : la bibliothèque publiée par un PC GalWin (homelab#508) |

Sur le serveur, un fichier `syncthing.env` (mode 600) à côté du compose, lu par la console et par Syncthing (modèle :
`syncthing.env.example`) :

```bash
# depuis le hub homelab, saisie masquée ; la clé : une chaîne aléatoire d'au moins 32 caractères
make env-set FILE=galadriel-syncthing VARS="GALADRIEL_SYNCTHING_API_KEY"
# sur Unraid, syncthing.env contient :
#   GALADRIEL_SYNCTHING_URL=http://galadriel-syncthing:8384
#   GALADRIEL_SYNCTHING_API_KEY=<la clé>
#   STGUIAPIKEY=<la même clé>
```

Puis `docker compose up -d`, et dans la console, écran **Syncthing** : **Tester et appliquer**.

## Répertoires

Tout est sous `GALADRIEL_DATA` ([Architecture multi-instance](architecture.md#données)) ; aucun chemin d'instance ne
se règle à part.

```
GALADRIEL_DATA/
  console/core.db              base commune : registre des instances, comptes, sessions, e-mails, gestionnaires et journal de la console
  shared/geonames/             lieux GeoNames : fichiers téléchargés et geonames.db, communs à toutes les instances
  inbox/<id>/                  boîte d'arrivée de chaque instance (scans bruts : DNG, JPG…), le seul dossier que voit Syncthing
    .atelier/                  atelier d'import : lots en cours, JSON à côté de chaque photo, plan.json (homelab#507)
  instances/<id>/
    library/                   bibliothèque de photos, destination des JPEG exportés, indexée par la base
    archive/<lot>/<exécution>/ originaux, RAW et JSON des photos exportées ou écartées, jamais modifiés
    state/                     galadriel.db (index de l'instance), miniatures (thumbs/), aperçus, places.json, backups/
```

L'atelier est dans la boîte d'arrivée (homelab#507) pour que Syncthing puisse le partager avec le PC GalWin sans voir de
bibliothèque ; caché, il n'est jamais pris pour un lot à analyser. Au premier démarrage, l'ancien `instances/<id>/atelier/`
y est renommé d'un bloc ; s'il ne peut pas l'être (autre disque, ou les deux ont un contenu), il reste utilisé, avec une
erreur au journal, et la sauvegarde l'emporte toujours. Chaque exécution du plan archive dans son propre sous-dossier,
`archive/<lot>/<AAAA-MM-JJ HHhMMmSS>/`.

Les trois bases sont en SQLite, voir [Base de données](base-de-donnees.md).

## Ports

| Port | Service |
|---|---|
| 8000 | API et interface (production : l'interface est servie par l'API) |
| 8010 | Console de gestion des instances : réseau local seulement, jamais derrière le proxy |
| 5173 | Interface Vite en développement (`make dev`) |
| 5174 | Interface Vite de la console en développement (`make console`) |
| 8384 | Administration de Syncthing |

En développement, les ports sont figés dans `.env.local` (gitignoré) et ne se passent pas en ligne de commande :

```make
override PORT := 8000
override WEB_PORT := 5173
override CONSOLE_PORT := 8010
override CONSOLE_WEB_PORT := 5174
```

La console utilise les mêmes variables de données, de session et de proxy.

La racine des données et l'instance visée par `make demo`, `make scan` et `make db-*` se règlent de la même façon :

```make
DATA := /chemin/vers/data      # défaut : data/ à la racine du dépôt (gitignoré)
INSTANCE := essai              # créée d'abord par make instance-create ID=essai OWNER=…
```
