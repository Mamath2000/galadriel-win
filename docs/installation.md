---
title: Installation
description: Déployer Galadriel et Syncthing avec docker compose
sidebar_position: 1
---

# Installation

## Docker compose

Le `docker-compose.yml` du dépôt lance trois services : Galadriel (API + interface sur le port 8000), sa
[console](comptes.md#console) de gestion des instances (même image, port 8010) et Syncthing (réception des scans depuis le
téléphone, administration sur le port 8384).

```bash
cp .env.example .env
docker compose build
docker compose up -d
# http://<serveur>:8010 : créer le gestionnaire, puis la première instance et son propriétaire
```

Galadriel sert **toutes les instances** du registre ; une instance créée par la console l'est aussitôt, sans
redémarrage. Chacun se connecte à la même adresse (port 8000) et arrive dans son instance.

**Le port 8010 reste sur le réseau local** : ne jamais le publier derrière le proxy inverse, qui n'expose que le 8000.

Un seul volume, `./data:/data`, la racine des données (`GALADRIEL_DATA`) :

| Dossier | Contenu |
|---|---|
| `console/` | Base commune `core.db` : registre des instances, comptes, sessions, gestionnaires et journal de la console |
| `shared/geonames/` | Lieux GeoNames, communs à toutes les instances |
| `inbox/<id>/` | Boîte d'arrivée : scans reçus par Syncthing. Les fichiers en sont déplacés vers l'atelier à l'ouverture d'un lot, jamais modifiés |
| `inbox/<id>/.atelier/` | [Atelier d'import](atelier.md) : lots ouverts, JSON par photo, `plan.json` ; partagé avec le PC [GalWin](galwin.md) s'il y en a un (homelab#507) |
| `instances/<id>/library/` | Bibliothèque de photos ; destination des JPEG exportés et référence de la consultation |
| `instances/<id>/archive/` | Originaux, RAW et JSON après export, un sous-dossier par exécution |
| `instances/<id>/state/` | Base de l'instance (`galadriel.db`), miniatures (`thumbs/`, ~4 Go pour 48 000 photos), aperçus, sauvegardes JSON (`backups/`) |

Syncthing ne voit que les boîtes d'arrivée et les ateliers (un seul volume, `./data/inbox`), jamais une bibliothèque. La synchro du
téléphone se règle avec `syncthing.env` ([Syncthing et téléphone](syncthing.md)).

Pour que les proches reçoivent une invitation et puissent remplacer un mot de passe oublié, régler l'envoi des
[e-mails](configuration.md#e-mails) : fichier `smtp.env` à côté du compose et `GALADRIEL_PUBLIC_URL` dans le `.env`.

Les comptes suivants se créent dans l'application, voir
[Comptes](comptes.md#console) ; un mot de passe de propriétaire perdu se remplace
depuis la console, celui d'un gestionnaire par
`docker compose exec console python -m app.console reset-manager <identifiant>`.

Les migrations de toutes les bases sont appliquées au démarrage du conteneur. Une instance qui ne peut pas être ouverte
(base illisible, dossier absent) est signalée dans les journaux et répond `503` à ses comptes ; les autres continuent. L'indexation de la bibliothèque se lance à la
demande : `docker compose exec galadriel python -m app.library scan --instance <id>` (voir [Bibliothèque et scan](bibliotheque.md)).

## Unraid

Pour tester avec la base complète de photos, le dépôt fournit `compose.unraid.yml`, qui utilise l'image publiée sur Docker
Hub (`mathmath350/galadriel`) au lieu de la construire.

1. Sur Unraid, créer le dossier du compose (par défaut `/mnt/user/appdata/galadriel`) et y copier `compose.unraid.yml`
   sous le nom `docker-compose.yml` (**pas** le `docker-compose.yml` du dépôt, qui construit l'image sur place).
2. À côté, créer en partant des modèles `*.example` du dépôt :
   - `.env` : `GALADRIEL_DATA_DIR`, `SYNCTHING_CONFIG_DIR`, `PUID`, `PGID`, ports, `GALADRIEL_PUBLIC_URL` (voir les
     commentaires du compose) ;
   - `smtp.env` pour les [e-mails](configuration.md#e-mails) et `syncthing.env` pour la
     [synchro du téléphone](configuration.md#syncthing), tous deux en `chmod 600`.
3. Créer les dossiers de données **avant le premier démarrage** et les donner à `PUID:PGID`, sinon Docker les crée pour
   `root` : Galadriel ne peut pas écrire et Syncthing redémarre en boucle. Avec les valeurs par défaut :
   ```bash
   mkdir -p /mnt/user/galadriel/inbox /mnt/user/appdata/galadriel/syncthing
   chown -R 99:100 /mnt/user/galadriel /mnt/user/appdata/galadriel/syncthing
   ```
4. Lancer la stack : depuis le poste de dev, après une [release dev](developpement.md#release), `make publish` (récupère
   la dernière image `dev` et relance) ; sinon `docker compose up -d`.
5. Ouvrir la console (port `GALADRIEL_CONSOLE_PORT`, 8010 par défaut) : créer le gestionnaire, puis l'instance.
6. **Ne déposer dans `instances/<id>/library/` qu'une copie de la base de photos.** L'application écrit dans la
   bibliothèque (tags, dates, renommages, exports) : on ne teste pas sur l'original.
7. Premier scan : `docker compose exec galadriel python -m app.library scan --instance <id>`.
8. Lieux GeoNames (coordonnées GPS des lieux), une fois : `docker compose exec galadriel python -m app.geo import`, voir
   [Lieux GeoNames](atelier.md#lieux-geonames).

Le conteneur tourne avec l'utilisateur d'Unraid (`99:100`, `nobody:users`), sans capacité Linux et avec un système de
fichiers en lecture seule : les fichiers créés dans les partages restent à l'utilisateur d'Unraid. La racine des données
(`GALADRIEL_DATA_DIR`) doit être **accessible en écriture** à cet utilisateur.

## Téléphone

Sur Android, **Syncthing-Fork** envoie le dossier de scans vers la boîte d'arrivée de l'instance
(`data/inbox/<id>`), en **Envoi seul** sur le téléphone et en **Réception seule** sur le serveur. Appairage pas
à pas, réseau hors Wi-Fi et dépannage : [Syncthing et téléphone](syncthing.md).

## Prérequis hors Docker

Python ≥ 3.11, Node.js ≥ 22, `exiftool` (`sudo apt install libimage-exiftool-perl`), GNU Make. Voir
[Développement](developpement.md).
