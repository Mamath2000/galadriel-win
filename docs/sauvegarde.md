---
title: Sauvegarde
description: Sauvegarde PBS pilotée par Homelab Manager - ce qui part, gel des écritures, instantanés, vérification d'une restauration
sidebar_position: 8
---

# Sauvegarde

Les sauvegardes sont **pilotées par Homelab Manager**, avec un plugin « Galadriel » sur le modèle de celui de Nextcloud
AIO (homelab#462). Elles arrivent dans le PBS principal, qui est chiffré côté client, et pbs-canicoif en tire la copie
hors site. Galadriel ne fait que préparer : il dit quoi envoyer, gèle l'instance le temps de l'envoi et écrit un
instantané cohérent de ses bases. Code : `app/backup.py`.

## Ce qui part

Un groupe PBS par instance, `galadriel-<instance>`, plus `galadriel-core` pour la base commune.

| Chemin (premier segment : la racine) | Envoyé | Remarque |
|---|---|---|
| `instances/<id>/library/` | oui | photos |
| `archives/<id>/` | oui | originaux et RAW ; racine à part (`GALADRIEL_ARCHIVES`), peut-être sur un autre disque |
| `inbox/<id>/` | oui, sans gel | boîte d'arrivée et atelier, hors du dossier de l'instance (homelab#471) : Syncthing y écrit à tout moment, ses fichiers en cours de réception n'y partent pas |
| `instances/<id>/state/` | oui, sauf exclusions | instantané `state/snapshot/galadriel.db`, export `state/snapshot/albums-favoris.json`, lieux récents |
| `state/thumbs/`, `state/library-previews/`, `state/atelier-previews/` | non | se recalculent |
| `state/galadriel.db` (et `-wal`, `-shm`), `state/backup/` | non | la base vivante : c'est son instantané qui part |
| `snapshot/core.db` de `GALADRIEL_CONSOLE_DATA` | oui (`galadriel-core`) | instantané de la base commune |
| `geonames/` de `GALADRIEL_CONSOLE_DATA` | non | se retélécharge |

La liste exacte (`include`, `exclude`) est donnée au plugin par `instances --json` : c'est la seule source.

## Commandes du plugin

Dans le conteneur (`docker exec galadriel python -m app.console …`) :

| Commande | Effet |
|---|---|
| `instances --json` | chaque instance : `id`, `name`, `group`, `root` (`instances/<id>`), `include`, `exclude`, et `extra` : `[{"path": "inbox/<id>", "exclude": […]}, {"path": "archives/<id>", "exclude": []}]`, à envoyer en plus. Le premier segment nomme la racine (`GALADRIEL_INSTANCES`, `GALADRIEL_INBOX`, `GALADRIEL_ARCHIVES`) : à l'agent de savoir où elle est |
| `backup-prepare --instance <id>` | gèle les écritures de l'instance, puis écrit l'instantané de sa base et l'export JSON ; code 2 si le gel n'est pas accordé dans `--wait` secondes (1800 par défaut) |
| `backup-release --instance <id>` | dégèle ; à appeler **même si l'envoi a échoué** |
| `backup-prepare --core` | instantané de la base commune, sans gel |
| `restore-check <dossier>` | vérifie une instance restaurée : intégrité de la base, chaque photo indexée présente avec sa taille, RAW associés, export JSON ; sortie JSON, code 1 si un problème est trouvé |

## Gel des écritures

Une opération sur les fichiers déplace par lien dur puis suppression : un parcours qui passerait entre les deux pourrait
ne voir la photo nulle part. Pendant l'envoi d'une instance, ses écritures sont donc gelées.

- `backup-prepare` dépose une demande dans `state/backup/` ; le serveur prend le verrou d'écriture de la bibliothèque,
  après la fin d'un scan, d'une opération ou d'une exécution du plan, puis confirme. La commande et le serveur sont deux
  processus : c'est le serveur qui tient le verrou.
- Pendant le gel, la consultation continue. Les écritures répondent `503 backup_in_progress`, et l'interface affiche un
  bandeau. Une copie depuis un partage vers une instance gelée est refusée de la même façon.
- La demande expire d'elle-même après 2 heures (`--hours`) : une sauvegarde interrompue ne gèle jamais une instance pour
  de bon.
- PBS ne relit que les fichiers modifiés (`--change-detection-mode=metadata`) : après le premier envoi, le gel dure le
  temps de parcourir l'arborescence.

## Restaurer une instance

1. Mettre l'instance hors ligne (arrêter Galadriel, ou retirer l'instance du registre le temps de la restauration).
2. Renommer son dossier `instances/<id>` en `instances/<id>.avant-restauration`, sans l'effacer.
3. Restaurer le groupe `galadriel-<id>` dans `instances/<id>`, puis copier `state/snapshot/galadriel.db` en
   `state/galadriel.db`.
   L'archive (`archives/<id>`) et la boîte d'arrivée se restaurent à part, dans leur racine.
4. `restore-check instances/<id>`, puis redémarrer : les miniatures se recalculent au premier scan.

Un partage n'existe que dans la base de son instance : une instance restaurée seule reste cohérente avec les autres.
