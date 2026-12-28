---
title: Installation
description: Déployer Galadriel et Syncthing avec docker compose
sidebar_position: 1
---

# Installation

## Docker compose

Le dépôt fournit `compose.sample.yml`, qui utilise l'image publiée sur Docker Hub (`mathmath350/galadriel`), et le modèle
`.env.example`. Rien n'est à construire ni à cloner sur le serveur.

1. Dans un dossier du serveur, copier `compose.sample.yml` sous le nom `docker-compose.yml` et `.env.example` sous le nom
   `.env`.
2. Régler `.env` : l'utilisateur (`PUID`, `PGID` : `id -u`, `id -g`) et les emplacements :

   | Variable | Défaut | Contenu |
   |---|---|---|
   | `GALADRIEL_CONSOLE_DATA` | `./data` | Base de la console `core.db` (instances, comptes, réglages) et lieux GeoNames |
   | `GALADRIEL_INSTANCES` | `./instances` | `<id>/library/` : bibliothèque ; `<id>/state/` : base de l'instance, miniatures (~4 Go pour 48 000 photos), aperçus |
   | `GALADRIEL_INBOX` | `./inbox` | `<id>/` : scans reçus ; `<id>/.atelier/` : [atelier](atelier.md) |
   | `GALADRIEL_ARCHIVES` | `./archives` | `<id>/` : originaux, RAW et JSON après export ; peut être sur un autre disque |
   | `GALADRIEL_CONSOLE_SECRETS` | `./secrets` | Mot de passe SMTP et clé de Syncthing saisis dans la console, et son certificat HTTPS ; monté dans son seul service, jamais dans `galadriel` |

3. Créer ces dossiers **avant le premier démarrage**, avec l'utilisateur choisi, sinon Docker les crée pour `root` et
   Galadriel ne peut pas y écrire (il s'arrête alors en nommant la variable en cause, `docker compose logs console`) :

   ```bash
   mkdir -p data instances inbox archives secrets syncthing
   # si PUID:PGID n'est pas l'utilisateur courant :
   sudo chown 1000:1000 data instances inbox archives secrets syncthing
   ```
4. Démarrer : `docker compose up -d`. Trois services : Galadriel (port 8000), sa [console](comptes.md#console)
   (port 8010) et [Syncthing](syncthing.md) (port 8384).
5. Ouvrir `https://<serveur>:8010` et accepter le certificat, créé tout seul au premier démarrage (voir
   [HTTPS de la console](configuration.md#https-de-la-console)) : créer le gestionnaire, puis la première instance et son propriétaire. Son mot de passe
   temporaire n'est affiché qu'une fois.
6. Le propriétaire se connecte sur `http://<serveur>:8000`.

**Le port 8010 reste sur le réseau local** : ne jamais le publier derrière le proxy inverse, qui n'expose que le 8000.

Galadriel sert **toutes les instances** ; une instance créée par la console l'est aussitôt, sans redémarrage. Les
conteneurs tournent sans capacité Linux et avec un système de fichiers en lecture seule, hors de ces emplacements.

### Ensuite, au besoin

- **E-mails** (invitations, mot de passe oublié) : dans la console, l'adresse publique (écran **Réglages**) et le
  compte d'envoi (écran **E-mails**) ; voir [E-mails](configuration.md#e-mails).
- **Double authentification** : mettre une clé dans `.env` (`GALADRIEL_TOTP_KEY`, créée avec `openssl rand -hex 32`), la
  sauvegarder ailleurs, puis `docker compose up -d` ; voir [Configuration](configuration.md#double-authentification). Sur un
  serveur installé avant cette fonction, ajouter aussi la ligne `GALADRIEL_TOTP_KEY` de `compose.sample.yml` au service
  `galadriel`. **Mettre à jour le serveur, puis GalWin, avant d'activer la double authentification du propriétaire.**
- **Clés d'accès** : elles demandent l'adresse publique, en https, dans l'écran **Réglages** de la console ; voir
  [Comptes](comptes.md#clés-daccès).
- **Synchro des téléphones et de GalWin** : Syncthing démarre avec le reste ; mettre un mot de passe à son interface
  (port 8384) et copier sa clé d'API dans la console, écran **Syncthing** ; voir [Syncthing et téléphone](syncthing.md).
- **Lieux GeoNames** (coordonnées GPS des lieux), une fois : `docker compose exec galadriel python -m app.geo import`, voir
  [Lieux GeoNames](atelier.md#lieux-geonames).
- **Bibliothèque** : elle arrive par la [publication](galwin.md#publication) depuis GalWin ; le serveur l'indexe et ne la
  modifie pas. Tant que l'on teste, publier une copie, jamais l'original. Scan à la main :
  `docker compose exec galadriel python -m app.library scan --instance <id>`.
- **Mot de passe perdu** : celui d'un propriétaire se remplace depuis la console, celui d'un gestionnaire par
  `docker compose exec console python -m app.console reset-manager <identifiant>`.

### Mettre à jour

`docker compose pull && docker compose up -d`. Les migrations des bases sont appliquées au démarrage. Une instance qui ne
peut pas être ouverte (base illisible, dossier ou disque d'archives absent) est signalée dans les journaux et répond `503` à
ses comptes ; les autres continuent. Quand `compose.sample.yml` change, reporter le changement dans le compose du serveur.

**Installation antérieure à ces quatre emplacements** (un seul volume `/data`) : pas de reprise automatique, repartir d'une
installation neuve. Les anciens dossiers ne sont ni lus ni modifiés.

## Proxy inverse

Seul le port 8000 passe par le proxy (Nginx Proxy Manager ou nginx). GalWin y envoie l'[archive](galwin.md#archive) :
**un fichier entier par requête** `PUT /api/archive/files` (originaux et RAW, souvent 20 à 100 Mo, parfois plus), sans
limite de taille côté Galadriel. Réglages du proxy pour cet hôte (onglet *Advanced* de NPM) :

```nginx
client_max_body_size 0;        # pas de plafond (défaut nginx : 1 Mo, l'archive serait refusée en 413)
proxy_request_buffering off;   # le fichier passe au fil de l'eau, sans copie temporaire sur le proxy
proxy_read_timeout 600s;       # le serveur vérifie l'empreinte du fichier avant de répondre
proxy_send_timeout 600s;
```

Avec une connexion lente, augmenter les deux délais (un fichier de 100 Mo à 2 Mo/s met près d'une minute). Un envoi
coupé n'est pas gardé à moitié : la passe suivante le reprend. La publication de la bibliothèque et le transfert
de l'atelier ne passent pas par le proxy (Syncthing, port 22000).

## Téléphone

Sur Android, **Syncthing-Fork** envoie le dossier de scans vers la boîte d'arrivée de l'instance
(`inbox/<id>`), en **Envoi seul** sur le téléphone et en **Réception seule** sur le serveur. Appairage pas
à pas, réseau hors Wi-Fi et dépannage : [Syncthing et téléphone](syncthing.md).

## Prérequis hors Docker

Python ≥ 3.11, Node.js ≥ 22, `exiftool` (`sudo apt install libimage-exiftool-perl`), GNU Make. Voir
[Développement](developpement.md).
