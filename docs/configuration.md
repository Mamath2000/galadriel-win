---
title: Configuration
description: Variables d'environnement, répertoires et ports de Galadriel
sidebar_position: 2
---

# Configuration

## Variables d'environnement

Modèle : `.env.example`. Les valeurs par défaut sont celles d'un lancement local hors Docker ; l'image Docker fixe
les quatre emplacements à `/data`, `/instances`, `/inbox` et `/archives`, où le compose monte ceux du `.env`.

| Variable | Défaut | Image Docker | Rôle |
|---|---|---|---|
| `GALADRIEL_CONSOLE_DATA` | `./data` | `/data` | Base commune et lieux GeoNames, voir [Répertoires](#répertoires) |
| `GALADRIEL_INSTANCES` | `./instances` | `/instances` | Un dossier par instance : bibliothèque et état |
| `GALADRIEL_INBOX` | `./inbox` | `/inbox` | Un dossier par instance : boîte d'arrivée et atelier |
| `GALADRIEL_ARCHIVES` | `./archives` | `/archives` | Un dossier par instance : originaux après export |
| `GALADRIEL_DATA` | non défini | non défini | Racine unique, posée par le lanceur de [GalWin](galwin.md) seulement : elle remplace les valeurs par défaut des quatre précédentes, et l'archive reste dans `instances/<id>/archive/` |
| `GALADRIEL_ROLE` | `viewer` | `viewer` | Rôle du processus (homelab#509) : `viewer`, le serveur visualiseur, sans route de modification ; `editor`, le moteur local de GalWin, posé par son lanceur seulement. Toute autre valeur vaut `viewer`. Voir [Architecture](architecture.md#un-rôle-par-processus--visualiseur-ou-éditeur) |
| `GALADRIEL_LIBRARY_<ID>` | non défini | idem | Dossier de la bibliothèque de l'instance `<ID>` (identifiant en majuscules) à la place de `instances/<id>/library` ; les autres dossiers de l'instance ne changent pas. Utilisé par [GalWin](galwin.md) (homelab#506) |
| `GALADRIEL_ATELIER_<ID>` | non défini | idem | Dossier de l'atelier de l'instance `<ID>` à la place de `inbox/<id>/.atelier`. Utilisé par [GalWin](galwin.md) pour le dossier atelier que Syncthing partage avec le serveur (homelab#507) |
| `GALADRIEL_INBOX_<ID>` | non défini | idem | Boîte d'arrivée de l'instance `<ID>` à la place de `GALADRIEL_INBOX/<id>` (l'atelier par défaut la suit). Dossier de dépôt choisi à l'installation de [GalWin](galwin.md) (homelab#513) |
| `GALADRIEL_ARCHIVE_<ID>` | non défini | idem | Dossier d'archive de l'instance `<ID>` (originaux, RAW et JSON après export) à la place de `GALADRIEL_ARCHIVES/<id>` (ou `instances/<id>/archive` sous `GALADRIEL_DATA`). Choisi à l'installation de [GalWin](galwin.md) (homelab#513) |
| `GALADRIEL_SESSION_IDLE_HOURS` / `GALADRIEL_SESSION_DAYS` | `12` / `7` | idem | Fin d'une session sans utilisation / fin absolue, voir [Comptes](comptes.md#sessions) |
| `GALADRIEL_COOKIE_SECURE` | vide | vide | `true` / `false` forcent l'attribut `Secure` du cookie de session ; vide = selon la requête |
| `GALADRIEL_TOTP_KEY` | vide | vide | Galadriel seulement, jamais la console : clé de la [double authentification](#double-authentification), 64 caractères hexadécimaux |
| `GALADRIEL_TRUST_PROXY` | vide | vide | Adresse exacte du proxy inverse de confiance (`X-Forwarded-For`, `X-Forwarded-Proto`) |
| `GALADRIEL_TRASH_DAYS` | `30` | idem | Jours avant que la corbeille de la bibliothèque se vide toute seule ; sans effet dans GalWin, où seul le propriétaire la vide, voir [Corbeille](bibliotheque.md#corbeille) |
| `GALADRIEL_CONSOLE_SECRETS` | `./secrets` | `/secrets` | Console seulement, voir [Secrets de la console](#secrets-de-la-console) |
| `GALADRIEL_PUBLIC_URL` | vide | vide | Console seulement : adresse publique de Galadriel, tant qu'elle n'est pas [réglée dans la console](#réglages-dans-la-console) |
| `GALADRIEL_INBOX_NOTICE_HOUR` | `9` | idem | Heure locale (`TZ`) à partir de laquelle part l'e-mail quotidien des photos en attente (homelab#472) |
| `GALADRIEL_STATIC` | non défini | `/app/static` | Répertoire du build de l'interface, servi par l'API |
| `GALADRIEL_CONSOLE_STATIC` | non défini | `/app/static-console` | Répertoire du build de la console, servi par son processus |
| `GALADRIEL_API` | `http://127.0.0.1:8000` | — | Développement seulement : adresse de l'API pour le proxy de Vite |

## Réglages dans la console

L'écran **Réglages** de la console garde dans la base commune ce qui n'est pas un secret, pris en compte sans redémarrage :

| Réglage | Défaut | Rôle |
|---|---|---|
| Adresse publique de Galadriel | `GALADRIEL_PUBLIC_URL` | Mise dans les liens des e-mails ; celle de l'écran l'emporte sur la variable. Les [clés d'accès](comptes.md#clés-daccès) y sont liées : il faut la régler ici, en https, et en changer les rend inutilisables |
| Scans de bibliothèque simultanés | `1` | Toutes instances confondues, 8 au plus ; les autres attendent leur tour |

## Double authentification

`GALADRIEL_TOTP_KEY` chiffre les secrets de la [double authentification](comptes.md#double-authentification) (homelab#419).
La créer une fois, la mettre dans `.env`, et **la sauvegarder ailleurs que la base** :

```bash
openssl rand -hex 32
```

- Vide : la double authentification n'est pas proposée ; les clés d'accès n'en dépendent pas.
- Manquante ou différente alors que des comptes s'en servent : Galadriel refuse de démarrer et le dit dans son journal
  (`docker compose logs galadriel`). Voir [Clé perdue](comptes.md#clé-perdue).
- Elle n'est ni dans la base, ni dans un journal. `compose.sample.yml` la donne au service `galadriel`, pas à la console.

## Secrets de la console

Le compte SMTP et la clé de l'API de Syncthing se saisissent dans la console, écrans **E-mails** et **Syncthing**, et sont pris
en compte sans redémarrage. Ils sont gardés dans `console.json` (mode 600), dans `GALADRIEL_CONSOLE_SECRETS`.

- **Ce dossier n'est monté que dans le service `console`** : Galadriel, exposé sur Internet, lit la base commune, où ces
  secrets ne sont donc jamais écrits.
- La console ne les réaffiche pas : un champ laissé vide garde la valeur enregistrée. Changer de serveur SMTP ou d'adresse
  Syncthing oblige à ressaisir le secret, pour qu'il ne parte jamais ailleurs que là où il a été donné.
- Fichier illisible : la console refuse de démarrer en le nommant. L'effacer revient à tout ressaisir.

## HTTPS de la console

La console ne répond qu'en HTTPS (port 8010) : mots de passe et clés y sont saisis. Il n'y a rien à préparer :

- **Au premier démarrage**, elle crée un certificat auto-signé, `console.crt` et `console.key` (mode 600), dans
  `GALADRIEL_CONSOLE_SECRETS`. Le navigateur avertit : l'accepter une fois. Son empreinte SHA-256 est dans les journaux
  (`docker compose logs console`), pour la comparer.
- **Renouvellement** : contrôlé au démarrage puis chaque jour ; à moins de 60 jours de la fin (825 jours), le certificat est
  refait et servi sans redémarrage. Le navigateur demande alors de l'accepter de nouveau.
- **Un autre certificat** : le mettre à la place des deux fichiers, sous les mêmes noms. Il n'est jamais remplacé, et une
  nouvelle version est prise en compte dans la journée. Inutilisable, il arrête le démarrage avec un message qui nomme le
  fichier ; effacer les deux fichiers revient au certificat automatique.

En développement (`make dev`), la console reste en HTTP.

## E-mails

La **console** seule envoie les e-mails ([Architecture](architecture.md#e-mails)). S'il manque un réglage, rien n'est envoyé et
les mots de passe temporaires s'affichent comme avant ; l'écran **E-mails** dit lequel.

| Champ | Défaut | Rôle |
|---|---|---|
| Serveur SMTP | vide | Orange : `smtp.orange.fr` ; vidé, le compte est effacé |
| Chiffrement | SSL/TLS | SSL/TLS dès la connexion, STARTTLS, ou aucun (relais local sans compte) ; le certificat du serveur est toujours vérifié |
| Port | `465`, `587` ou `25` | Selon le chiffrement |
| Identifiant, mot de passe | vide | Compte d'envoi ; les deux, ou aucun |
| Adresse de l'expéditeur | vide | En général celle du compte |
| Nom affiché | `Galadriel` | Nom de l'expéditeur |

L'adresse publique de Galadriel, mise dans les liens, est dans l'écran [Réglages](#réglages-dans-la-console) ; en
développement, c'est `http://localhost:5173` (variable `PUBLIC_URL` du Makefile).

Vérifier ensuite dans le même écran : enregistrer son adresse, puis **Envoyer un e-mail de test**.

## Syncthing

La **console** seule parle à l'API de Syncthing ([Syncthing et téléphone](syncthing.md)).

| Champ | Proposé | Rôle |
|---|---|---|
| Adresse de l'API | `http://galadriel-syncthing:8384` | Vue de la console, sur le réseau du compose ; vidée, la connexion est effacée |
| Clé de l'API | vide | À copier dans l'interface de Syncthing (port 8384) : Actions → Configuration → Général |

Enregistrer, puis **Tester et appliquer**. Syncthing doit voir `GALADRIEL_INBOX` sous `/var/syncthing/inbox` et
`GALADRIEL_INSTANCES` sous `/var/syncthing/instances`, comme dans `compose.sample.yml`.

## Répertoires

Quatre emplacements indépendants, chacun sur le disque voulu, et les secrets de la console ([Architecture multi-instance](architecture.md#données)) :

```
GALADRIEL_CONSOLE_DATA/
  core.db                      base commune : registre des instances, comptes, sessions, e-mails, gestionnaires, réglages et journal de la console
  geonames/                    lieux GeoNames : fichiers téléchargés et geonames.db, communs à toutes les instances
GALADRIEL_INSTANCES/<id>/
  library/                     bibliothèque de photos, destination des JPEG exportés, indexée par la base
  state/                       galadriel.db (index de l'instance), miniatures (thumbs/), aperçus, places.json, backups/
GALADRIEL_INBOX/<id>/          boîte d'arrivée de l'instance (scans bruts : DNG, JPG…)
  .atelier/                    atelier d'import : lots en cours, JSON à côté de chaque photo, plan.json (homelab#507)
GALADRIEL_ARCHIVES/<id>/
  <lot>/<exécution>/           originaux, RAW et JSON des photos exportées ou écartées, jamais modifiés
GALADRIEL_CONSOLE_SECRETS/     lu par la console seulement
  console.json                 compte SMTP et connexion à Syncthing
  console.crt, console.key     certificat HTTPS de la console
```

Une instance supprimée dans la console est mise de côté dans `.deleted/<id>-<date>/` des dossiers d'instances, d'arrivée et
d'archives.

L'atelier est dans la boîte d'arrivée (homelab#507) pour que Syncthing puisse le partager avec le PC GalWin sans voir de
bibliothèque ; caché, il n'est jamais pris pour un lot à analyser. Au premier démarrage, l'ancien `instances/<id>/atelier/`
y est renommé d'un bloc ; s'il ne peut pas l'être (autre disque, ou les deux ont un contenu), il reste utilisé, avec une
erreur au journal, et la sauvegarde l'emporte toujours. Chaque exécution du plan archive dans son propre sous-dossier,
`<lot>/<AAAA-MM-JJ HHhMMmSS>/`.

Les trois bases sont en SQLite, voir [Base de données](base-de-donnees.md).

## Ports

| Port | Service |
|---|---|
| 8000 | API et interface (production : l'interface est servie par l'API) |
| 8010 | Console de gestion des instances, en [HTTPS](#https-de-la-console) : réseau local seulement, jamais derrière le proxy |
| 5173 | Interface Vite en développement (`make dev`) |
| 5174 | Interface Vite de la console en développement (`make dev`) |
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
DATA := /chemin/vers/data      # défaut : data/ à la racine du dépôt (gitignoré) ; tous les emplacements y sont
INSTANCE := essai              # créée d'abord dans la console (make dev)
```
