---
title: GalWin, client Windows
description: GalWin - application Windows du propriétaire, avec une réplique locale de la bibliothèque synchronisée par Syncthing : architecture validée, décisions, jalons
sidebar_position: 10
---

# GalWin, client Windows

GalWin est l'interface Windows du **propriétaire** : parcourir et présenter ses photos de façon fluide, les importer et
les retoucher en local. Le **serveur reste la référence** : il est sauvegardé, gère les comptes et les partages, et reste
accessible avec les mêmes photos. GalWin garde une **réplique complète de la bibliothèque** sur le PC, que Syncthing
tient à jour. Le dépôt contient le serveur, le client et le front React commun.

Document de cadrage (décembre 2026), révisé après le POC Windows (voir [Résultat du POC](#résultat-du-poc)).

## Architecture

```
téléphone ──Syncthing──► serveur (inbox) ──Syncthing──► PC (GalWin : inbox, atelier, bibliothèque)
                           ▲   bibliothèque, archive, partages     │
                           └──────────── publication (après aperçu des changements) ┘
```

- **Moteur Python local** : le même code que le serveur (`server/app`), lancé en processus local sur `127.0.0.1`. Il sert
  l'API et le front à la fenêtre.
- **Fenêtre WebView2** (pywebview) qui charge le **même front React** que le site : même visuel, même navigation, un seul
  code à maintenir. Les rares fonctions natives (plein écran) passent par un pont `window.pywebview.api` isolé dans
  `frontend/src/library/hostWindow.ts` ; en navigateur, le pont est absent et le front retombe sur les API web.
- **Syncthing embarqué** : téléphone ► boîte d'arrivée du serveur (le PC peut être éteint) ; le PC récupère l'arrivée
  depuis sa dernière synchro, fait l'atelier en local, puis **publie** vers le serveur.

## Décisions

| Sujet | Décision |
|---|---|
| Dépôt | **Un seul** : serveur, client et front (`server/`, `client/`, `frontend/`). L'ancien dépôt `galadriel` n'est plus alimenté. |
| Qui l'utilise | Le propriétaire seul. Les autres comptes consultent le site et ne modifient pas les fichiers. |
| Écrivain unique | Seul GalWin modifie les fichiers de la bibliothèque ; le serveur la reçoit (Syncthing en réception seule). Syncthing n'a pas de notion de référence : un seul écrivain évite les conflits. |
| Publication | Pas de synchronisation à l'aveugle : la bibliothèque reste en pause dans Syncthing ; GalWin montre le **diff** (journal des opérations, fichiers nouveaux ou supprimés), puis « Publier » reprend la synchro et remet en pause. |
| Moteur et interface | Python et front React dans WebView2 : **validé par le POC** (inutile de réécrire en .NET). |
| Lot | Un seul propriétaire à la fois : le PC réclame le lot, le serveur ne le traite plus. |
| Albums | Désactivés au début (les albums sont surtout des dossiers). Favoris et albums n'existent qu'en base, par chemin : à terme, favoris dans des fichiers de `.galadriel/`. |
| Miniatures | Générées sur le PC (hors bibliothèque, `state/thumbs`), à envoyer au serveur plutôt que de les recalculer : à décider. |
| Serveur allégé | Mode « serveur léger » dans le même dépôt (classement de `auth/policy.py`) : consultation, partages, comptes. Pas de fork. |
| Archive | Originaux et RAW : répliquer ou non sur le PC, à décider. La suppression de l'inbox sur le PC ne doit pas se propager avant que les originaux soient dans l'archive du serveur. |
| Hors-ligne | Pas au début ; accès distant par le reverse proxy. |
| Reporté | Recadrage d'une photo déjà exportée (lien photo ↔ original, voir [Photo et original](#photo-et-original)). |

## Résultat du POC

Testé sous Windows 11 (Python 3.13, WebView2 159) avec une bibliothèque de 26 000 photos : consultation fluide,
diaporama en plein écran, 17 vérifications de compatibilité (`client/poc/selftest.py`) sans échec. Mesure de la grille
virtualisée en Chromium sans GPU à 50 000 photos : 579 nœuds DOM et 14 Mo contre 200 066 nœuds et 362 Mo
(`client/proto/README.md`).

Ce que Windows a imposé (déjà corrigé) : `tzdata` (pas de base de fuseaux), verrou de migration portable (`msvcrt`),
nouvelle tentative sur les fichiers ouverts (`app/fsutil.py`), fichiers texte en UTF-8, noms de fichiers en UTF-8 pour
exiftool, noms de groupe interdits s'ils sont réservés par Windows, arrêt propre des processus, plein écran par la
fenêtre native. Voir aussi [Développement](developpement.md).

## Cartographie du code existant

### Métadonnées : les fichiers font foi

L'index SQLite est reconstructible ([Base de données](base-de-donnees.md)). Dans les fichiers (XMP, EXIF, IPTC, ou XMP
annexe pour les RAW) : date et sa précision, lieu, description, GPS, tags. **Seuls les albums et les favoris n'existent
qu'en base.** `uid` est le hash du chemin relatif : il est identique sur le PC et sur le serveur, et un déplacement ou un
renommage le change, avec le favori qui lui est rattaché.

### Atelier et export

`execute.py` enchaîne cinq étapes (rendu, métadonnées, mise en place sans écraser, index, archive). Avec la réplique
locale, toute la chaîne tourne sur le PC ; le serveur reçoit le résultat par Syncthing et met son index à jour par un scan.
Toute modification de fichiers passe par `app/library/ops.py` (jamais d'écrasement, journal, corbeille) : ce journal
alimente l'aperçu des changements avant publication.

### Photo et original

Une photo exportée n'est **pas reliée à son original** : l'archive est rangée par lot (`archive/<lot>/`) et rien dans la
bibliothèque ne pointe vers l'original ni vers le JSON qui contient le cadre. Recadrer après coup exige un lien stable,
l'accès à l'archive et une opération « remplacer par un nouveau rendu » qui respecte la règle de non-écrasement et le
journal. **Reporté** ; écrire une référence dans le XMP à l'export (identifiant source, lot d'archive) évite de tout
rattraper plus tard.

### Front

Les écrans de consultation passent par `useSource()` (client d'API et liens). `PhotoGrid` utilise une grille à fenêtrage
(`VirtualGrid`) : seules les lignes visibles sont dans la page. Limite : la navigation à la tabulation n'atteint pas les
vignettes non montées.

## Jalons

| # | Jalon | Contenu |
|---|---|---|
| G0 | POC Windows | **Fait** : moteur, front, Syncthing, 26 000 photos, plein écran. |
| G1 | Dépôt unique | **Fait** : `server/`, `client/`, `frontend/`, historique conservé. |
| G2 | Mode local | Connexion automatique du propriétaire, dossier de bibliothèque configurable (aujourd'hui `--library`), données dans `%LOCALAPPDATA%`, arrêt et reprise propres. |
| G3 | Syncthing intégré | Appairage PC ↔ serveur, dossiers boîte d'arrivée et bibliothèque, serveur en réception seule pour la bibliothèque. |
| G4 | Publication avec aperçu | Bibliothèque en pause, écran de diff (journal des opérations, fichiers nouveaux et supprimés), « Publier », scan du serveur après synchro. |
| G5 | Serveur léger | Mode du serveur sans atelier ni écriture de fichiers (classement dans `policy.py`), albums désactivés, favoris en fichiers. |
| G6 | Atelier local | Réclamer des lots, trier, grouper, retoucher sur le PC. |
| G7 | Paquet Windows | Moteur Python, exiftool et Syncthing embarqués (PyInstaller), installeur, mises à jour. |
| — | Référence à l'original dans le XMP | Écrite à chaque export ; prépare le recadrage après coup. |

Plus tard : recadrage après coup, hors-ligne avec file d'attente, commande de partage depuis GalWin, miniatures générées
sur le PC.

## Dépôt unique : règles

- Le front React est **commun** : aucune branche de code dans `frontend/` ne dépend de GalWin, hors `hostWindow.ts`.
- `server/` ne connaît pas `client/` ; `client/` appelle `server/app` comme une bibliothèque.
- La CI construit le client sous Windows en plus de l'image Docker ; `make check` ne dépend pas de Windows.
- Le `CHANGELOG` indique la zone (serveur, client) ; la licence PolyForm Noncommercial couvre tout.

## Questions ouvertes

- Archive (originaux et RAW) : répliquée sur le PC, ou seulement la bibliothèque ?
- Miniatures : générées sur le PC et envoyées, ou recalculées par le serveur ?
- Syncthing : un seul serveur et un PC, ou plusieurs PC (limite de 10 appareils par instance) ?
- Sauvegarde du serveur : une écriture est refusée pendant la sauvegarde (`503 backup_in_progress`) ; GalWin doit le gérer.
