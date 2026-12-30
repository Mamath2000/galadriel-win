---
title: GalWin, client Windows
description: "GalWin - application Windows du propriétaire, avec une réplique locale de la bibliothèque synchronisée par Syncthing : architecture validée, décisions, jalons"
sidebar_position: 10
---

# GalWin, client Windows

GalWin est l'interface Windows du **propriétaire** : parcourir et présenter ses photos de façon fluide, les importer et
les retoucher en local. **Toute modification se fait dans GalWin** ; le **serveur est un visualiseur** (homelab#509) :
il est sauvegardé, gère les comptes et les partages, montre les photos que GalWin lui **publie** (homelab#508) et ne
les modifie pas. GalWin garde la bibliothèque complète sur le PC. Le dépôt contient le serveur, le client et le front
React commun.

Document de cadrage (décembre 2026), révisé après le POC Windows (voir [Résultat du POC](#résultat-du-poc)).

## Architecture

```
téléphone ──Syncthing──► serveur : arrivée ──transfert──► atelier ◄──Syncthing (deux sens)──► PC (GalWin)
                           ▲   bibliothèque, archive, partages                                  │
                           ├──────────── archive (API, jeton du poste, ajout seulement) ────────┤
                           └──────────── publication (après aperçu des changements, G4) ────────┘
```

- **Moteur Python local** : le même code que le serveur (`server/app`), lancé en processus local sur `127.0.0.1`. Il sert
  l'API et le front à la fenêtre.
- **Fenêtre WebView2** (pywebview) qui charge le **même front React** que le site : même visuel, même navigation, un seul
  code à maintenir. Les rares fonctions natives (plein écran) passent par un pont `window.pywebview.api` isolé dans
  `frontend/src/library/hostWindow.ts` ; en navigateur, le pont est absent et le front retombe sur les API web. La
  fenêtre ajoute ` GalWin/` à l'agent utilisateur : la page sait dès son premier rendu qu'elle est dans GalWin
  (`inHost()`), le pont n'arrivant qu'après.
- **Syncthing embarqué** : téléphone ► boîte d'arrivée du serveur (le PC peut être éteint) ; le serveur déplace les scans
  dans l'**atelier**, partagé dans les deux sens avec le PC, qui fait l'atelier en local, puis **publie** vers le
  serveur (G4). Voir [Atelier partagé](#atelier-partagé).

## Installation

![Premier lancement : choix des dossiers](./img/galwin-installation.webp)

Au **premier lancement** (pas de `config.json`), la fenêtre s'ouvre sur un écran d'installation : rien n'est pris par
défaut. Le moteur local tourne alors **sans instance** ; elle n'est créée qu'une fois les dossiers choisis.

1. **Dossiers**, choisis par le sélecteur de dossiers de Windows :

   | Dossier | Rôle | Passé au moteur par |
   |---|---|---|
   | Bibliothèque | Les photos terminées, rangées par année et par groupe ; c'est elle que « Publier » envoie | `GALADRIEL_LIBRARY_GALWIN` |
   | Boîte d'arrivée | On y dépose les photos à trier (scans, cartes mémoire), à toute profondeur : voir [Atelier](atelier.md#analyse-de-la-boîte-darrivée) | `GALADRIEL_INBOX_GALWIN` |
   | Atelier | Les lots en cours de tri et de retouche ; partagé avec le serveur si le PC y est relié | `GALADRIEL_ATELIER_GALWIN` |
   | Archive | Originaux, RAW et JSON après export, et où la garder (`archive_mode`, voir [Archive](#archive)) | `GALADRIEL_ARCHIVE_GALWIN` |

   Refusés : un disque entier, deux dossiers identiques ou l'un dans l'autre, un dossier dans celui des réglages de GalWin,
   un atelier qui n'est pas vide (sauf un atelier existant). Une bibliothèque, une boîte d'arrivée ou une archive qui
   contiennent déjà des photos conviennent. À la validation, l'instance et le compte du propriétaire local sont créés,
   le moteur est relancé avec ces dossiers, puis `config.json` est écrit. En cas d'échec, rien n'est retenu : la raison
   est affichée (détails dans `launcher.log`), les choix se corrigent et se revalident.
2. **Serveur**, facultatif : ce qu'il apporte (consultation par la famille, partages, photos des téléphones,
   publication, copie de l'archive), puis le formulaire de [liaison](#atelier-partagé), ou « Plus tard ».

`setup_done` passe alors à vrai dans `config.json`. Une config d'avant l'écran d'installation est reprise telle quelle,
avec ses dossiers sous `%LOCALAPPDATA%\GalWin\data`. `launcher.py --library DOSSIER` installe sans écran (scripts,
`smoke.py`), les autres dossiers restant ceux de `data`. Code : `client/galwin/firstrun.py`,
`frontend/src/settings/Install.tsx`. (homelab#513)

**Pas d'écran de connexion** : GalWin n'a qu'un utilisateur, le propriétaire de ce PC. La page demande ses identifiants
au pont (`sign_in`) quand elle n'a pas de session, y compris après expiration ; ni nom d'utilisateur ni Déconnexion ne
sont affichés.

**Sans serveur**, GalWin fonctionne seul : tri, retouche et export dans la bibliothèque du PC, à partir de la boîte
d'arrivée locale. Ce qui demande un serveur est masqué tant que le PC n'est pas relié, sans bandeau ni avertissement ;
une fois relié, ce qui ne peut pas marcher en ce moment reste visible, désactivé, avec la raison :

| | Non relié | Relié, serveur injoignable |
|---|---|---|
| Consulter, trier, retoucher, exporter | oui | oui |
| Partages, Publier, « Traiter maintenant » | masqués | visibles, désactivés avec la raison |
| Archive (`both`, `remote`) | reste sur le PC | envoyée au retour du serveur |

## Changer les dossiers

![Paramètres, Dossiers](./img/galwin-dossiers.webp)

*Paramètres › Dossiers* montre les quatre dossiers et le mode d'archive, et les change sans relancer GalWin
(homelab#517). **GalWin ne déplace et ne supprime aucune photo** : on copie d'abord, il vérifie, puis change de dossier.

| Dossier | Avant d'enregistrer | Refusé si |
|---|---|---|
| Bibliothèque | y copier toute la bibliothèque, dossiers cachés compris | un fichier manque ou diffère (chemin, taille, date) |
| Archive | y copier toute l'archive | un fichier manque ou diffère, ou l'archive actuelle est introuvable |
| Atelier | exporter ou vider les lots en cours, choisir un dossier vide | il reste un lot, ou le dossier n'est pas vide |
| Boîte d'arrivée | rien | jamais ; les photos restées dans l'ancienne sont annoncées, à confirmer |

- **Copier, pas déplacer** : l'ancien dossier sert à vérifier le nouveau. Une photo que l'index connaît encore mais qui n'est
  plus dans l'ancien dossier est cherchée elle aussi : une bibliothèque incomplète ferait supprimer des photos du serveur à la
  publication suivante. Photos supprimées dans l'Explorateur : lancer un scan avant de changer de dossier.
- **Mêmes règles qu'à l'[installation](#installation)** pour l'emplacement. L'ancien dossier reste tel quel, à supprimer à
  la main une fois le changement fait.
- **Refusé** pendant un export, une publication, un scan, un envoi d'archive, ou tant que l'atelier n'est pas à jour avec
  le serveur.
- **Mode d'archive** : pris en compte tout de suite. « Sur le serveur » demande un PC relié, et la confirmation que les
  originaux déjà archivés seront aussi retirés du PC, une fois reçus et vérifiés par le serveur. En quittant ce mode, les
  originaux déjà envoyés ne reviennent pas sur le PC ; l'écran le rappelle.
- **Atelier et Syncthing** : le dossier garde son identifiant, donc l'historique des suppressions. GalWin recopie lui-même
  le plan, la copie des personnes et la marque de Syncthing : un dossier vide ferait supprimer l'atelier du serveur. La
  synchro est en pause pendant le changement et ne reprend qu'une fois `config.json` écrit.
- **Échec** : les anciens réglages sont repris et la raison est affichée (détails dans `launcher.log`).

Code : `client/galwin/folders.py`, `frontend/src/settings/Folders.tsx`. Vérifié par `client/galwin/folders_selftest.py`
et `station_e2e.py --only dossiers`.

## Décisions

| Sujet | Décision |
|---|---|
| Dépôt | **Un seul** : serveur, client et front (`server/`, `client/`, `frontend/`). L'ancien dépôt `galadriel` n'est plus alimenté. |
| Qui l'utilise | Le propriétaire seul. Les autres comptes consultent le site et ne modifient pas les fichiers. |
| Écrivain unique | Seul GalWin modifie les fichiers de la bibliothèque ; le serveur la reçoit (Syncthing en réception seule). Syncthing n'a pas de notion de référence : un seul écrivain évite les conflits. |
| Publication | Pas de synchronisation à l'aveugle : la bibliothèque reste en pause dans Syncthing ; GalWin montre l'**aperçu** (photos ajoutées, modifiées, supprimées, dossiers renommés), puis « Publier » reprend la synchro, attend la fin, remet en pause et demande au serveur de ranger ce qu'il a reçu. Voir [Publication](#publication). |
| Moteur et interface | Python et front React dans WebView2 : **validé par le POC** (inutile de réécrire en .NET). |
| Lot | Traité sur le PC seulement : le serveur n'a plus d'atelier (homelab#509), il n'y a donc rien à réclamer. |
| Albums | Désactivés (homelab#509) : ils n'existent qu'en base, et la publication ne transporte que des fichiers. Rangez en dossiers. |
| Favoris et dossiers | Dans un fichier caché par dossier, `.galadriel.json` (identité stable du dossier, favoris), écrit par GalWin : le serveur suit un dossier renommé ou déplacé dans GalWin sans perdre ses partages, favoris et tags. Voir [Bibliothèque](bibliotheque.md#identité-des-dossiers-et-favoris). |
| Miniatures | Recalculées par le serveur à son scan, après chaque publication. |
| Serveur visualiseur | Un réglage de rôle, pas un fork : `GALADRIEL_ROLE` vaut `viewer` par défaut (le serveur), `editor` pour le moteur local, posé par le lanceur. En `viewer`, les routes de modification (`EDITOR_ONLY` de `auth/policy.py`) ne sont pas montées (404) et le front masque l'atelier et les modifications. |
| Archive | Au choix du propriétaire (`archive_mode`) : sur le PC seul, sur le serveur seul, ou les deux. L'envoi est additif, sans aperçu : voir [Archive](#archive). `remote` est accepté sans condition de sauvegarde du PC (le serveur est en RAID). |
| Nom de lot | Jamais de `:` (interdit sous Windows) ; une date et heure s'écrit `AAAA-MM-JJ HHhMM`. Le serveur nomme ses lots par mois de prise de vue (`AAAA-MM - <dossier>`, homelab#480) et lit toujours les anciens lots `AAAA-MM-JJ HH:MM`, sans les renommer. |
| Postes | Un seul PC par propriétaire : pas d'écriture concurrente à gérer. |
| Appairage | Mot de passe du propriétaire saisi une fois, jamais gardé ; le serveur rend son ID Syncthing, le dossier atelier et un **jeton de poste** révocable (archive, transfert, appairage, scan après publication et gestion des partages seulement), chiffré par DPAPI sur le PC. « Délier ce PC » le révoque. PC réinstallé : remplacement explicite, mot de passe redonné, e-mail aux propriétaires. Voir [Syncthing](syncthing.md#le-pc-galwin). |
| Boîte d'arrivée | Téléphone ► arrivée du serveur ► **transfert** (délai d'une heure, ou « traiter maintenant ») ► atelier partagé avec le PC. Le PC ne reçoit plus l'arrivée ; pas de purge : l'atelier se vide par l'export. |
| Atelier | Un dossier Syncthing par instance, en envoi-réception entre serveur et PC, corbeille de 30 jours côté serveur. Le PC est le seul à écrire `plan.json` et les JSON ; le serveur n'y ajoute que des fichiers nouveaux. |
| Précalcul | Aucun sur le serveur en V1 (miniatures, aperçus) : le PC les calcule. |
| Hors-ligne | Pas au début ; accès distant par le reverse proxy. |
| Reporté | Recadrage d'une photo déjà exportée (lien photo ↔ original, voir [Photo et original](#photo-et-original)). |

## Atelier partagé

Une fois le PC appairé, l'atelier du moteur local **est** le dossier atelier de l'instance, que Syncthing tient à jour
dans les deux sens (`inbox/<id>/.atelier/` sur le serveur, `<home>/data/inbox/galwin/.atelier` sur le PC, ou le
dossier `atelier` de `config.json`, passé au moteur par `GALADRIEL_ATELIER_GALWIN`).

**Relier le PC au serveur se fait dans la fenêtre**, sans rien écrire à la main : *Paramètres › Serveur* (en bas
du menu) demande l'adresse du serveur, l'identifiant et le mot de passe du propriétaire, puis « Relier ce PC ». Le mot de
passe ne sert que le temps de l'appel, jamais gardé ; l'adresse et l'identifiant sont enregistrés dans `config.json`.
La liaison est facultative (voir [Installation](#installation)). Si le serveur connaît déjà un autre PC (PC
réinstallé ou changé), l'écran propose « Remplacer l'ancien PC ». Dans GalWin, les Paramètres ne montrent qu'À propos, Serveur,
[Dossiers](#changer-les-dossiers), État et Journal : les comptes et la synchro des téléphones se règlent sur le serveur.

**Double authentification** (homelab#419) : si le compte du propriétaire l'a, la fenêtre demande ensuite le code de
l'application. La connexion au serveur attend ce code en mémoire, 10 minutes au plus, jamais sur le
disque, et se ferme au succès, à l'abandon ou à l'expiration ; Syncthing n'est lancé qu'après. « Remplacer l'ancien PC »
redemande le mot de passe, pas le code. Si la photothèque l'impose et que le compte ne l'a pas encore, l'activer d'abord sur le site. Un PC
déjà relié n'est pas concerné. **Mettre à jour le serveur, puis GalWin, avant d'activer la double authentification du
propriétaire** : un ancien GalWin ne sait pas demander le code. Ni double authentification ni clé d'accès dans la fenêtre de GalWin.

Le compte du propriétaire **local** (celui du moteur du PC, pas celui du serveur) ne demande jamais de mot de passe :
s'il est perdu (`owner.secret` effacé, ou illisible depuis une autre session Windows), le lanceur en refait un tout seul.

En ligne de commande, pour les essais et le dépannage :

```powershell
python client\galwin\station.py pair             # comme « Relier ce PC » (remote_url et remote_user de config.json)
python client\galwin\station.py pair --replace   # PC réinstallé (nouvel identifiant Syncthing)
python client\galwin\station.py process          # « traiter maintenant »
```

`config.json` : `remote_url`, `remote_user` (écrits par l'appairage), et au besoin `atelier`, `station_name`,
`server_addresses` (adresses Syncthing du serveur, ex. `["tcp://serveur:22000"]`, sinon la découverte). Lancer GalWin ne
demande aucun transfert : l'étape Lots annonce les photos en attente. Le lanceur démarre Syncthing (journal
`syncthing/syncthing.log`, renommé en `.1` au-delà de 5 Mo), remet le serveur et le dossier d'équerre, relit
l'appairage avec le jeton et l'arrête proprement à la fermeture. Jeton illisible (autre session Windows) ou révoqué,
serveur injoignable : GalWin démarre quand même ; l'archive et le transfert attendent un nouvel appairage.

**Déjà relié**, « Relier de nouveau » ne vaut que pour le même serveur, qui connaît toujours ce PC (nouveau jeton). Autre
serveur, Syncthing du serveur réinstallé, PC retiré du serveur : GalWin demande de le [délier](#délier-et-relier) d'abord.

Côté serveur, le transfert ne tourne que pour une instance qui a un poste. **Sans PC GalWin, une instance ne peut plus
importer** : le serveur n'a plus d'atelier (homelab#509). À la lecture des lots par GalWin (écran Lots, toutes les
15 s), les photos reçues sont rangées à leur date de prise de vue dans le plan (`POST /api/atelier/arrivals`).

## Délier et relier

![Paramètres, Serveur : un PC relié](./img/galwin-serveur.webp)

*Paramètres › Serveur* › **Délier ce PC** (homelab#518) coupe la liaison sans relancer GalWin et **sans supprimer une
photo**, ni sur le PC ni sur le serveur ; les partages du serveur restent ouverts.

- **Vérifié d'abord** : c'est refusé tant qu'il reste quelque chose à publier, à envoyer à l'archive ou à échanger dans
  l'atelier, et pendant une publication, un export, un transfert ou une sauvegarde du serveur. L'écran dit ce qui manque.
- **Serveur injoignable ou perdu**, ou qui ne reconnaît plus ce PC : la synchronisation ne peut pas être vérifiée.
  L'écran prévient, montre ce que ce PC n'a pas pu envoyer, et propose « Délier quand même ». Le poste peut alors rester
  déclaré sur le serveur, jusqu'à la prochaine liaison.
- **Ce qui change** : sur le serveur, le poste est retiré et son jeton révoqué (`DELETE /api/sync/station`, avec le jeton
  du poste) ; sur le PC, jeton et appairage sont effacés, les dossiers retirés de Syncthing, Syncthing et l'envoi de
  l'archive arrêtés. L'adresse et l'identifiant restent dans `config.json`, pour préremplir le formulaire.
- **Archive sur le serveur seul** (`remote`) : les originaux déjà envoyés ne sont pas sur le PC ; l'écran le rappelle.

**Relier** : un dossier retiré de Syncthing puis redéclaré a perdu l'historique des suppressions. Essayé avec deux vrais
Syncthing : dans l'atelier, une photo supprimée pendant la coupure revient, un fichier modifié fait une copie
`.sync-conflict`. GalWin compare donc avant que Syncthing reprenne (`client/galwin/relink.py`) :

1. **en déliant**, `unlinked.json` note, pour ce serveur, les fichiers de l'atelier que le PC connaît, les suppressions et
   modifications que le serveur n'a pas encore reçues, et ce qui lui a été publié ;
2. **en reliant**, le serveur donne la liste de ses fichiers (`GET /api/sync/station/files`). Ceux de l'atelier que le PC
   connaissait et n'a plus, ou qu'il a changés, vont dans la **corbeille du serveur** (`.stversions`, 30 jours,
   `POST /api/sync/station/aside`). Un fichier que le PC n'a jamais eu, comme une photo de téléphone reçue pendant la
   coupure, reste et arrive dans l'atelier ;
3. alors seulement, l'appairage est écrit et les dossiers sont déclarés dans Syncthing. Un échec avant ce point laisse le
   PC non relié : il suffit de recommencer ;
4. **bibliothèque** : rien ne bouge avant « Publier ». Son aperçu repart de ce que le serveur a vraiment
   (`state/relinked.json`, puis `published.json`) : un serveur vide a tout à recevoir. À cette publication, le serveur
   range d'abord dans sa corbeille ce que le PC lui avait publié et n'a plus, ou a changé ;
5. **archive** : chaque fichier est revérifié auprès du serveur (`archive-sync.json` est lié à un serveur) ; rien n'est
   retiré du PC avant que ce serveur ait confirmé.

Le serveur est reconnu à son identité (`server_id`, gardée dans le `state/` de l'instance, donc sauvegardée avec elle).
**Dans le doute, rien n'est rangé** : un serveur que ce PC ne connaît pas garde tout ce qu'il a, l'aperçu dit combien de
fichiers ne viennent pas de ce PC, et deux versions différentes d'un même fichier sont gardées par Syncthing. Si l'atelier
ou la bibliothèque du PC est introuvable (disque absent), la liaison est refusée : le serveur ne doit pas croire que tout
a été supprimé.

À savoir :

- la première publication après une liaison relit toute la bibliothèque, des deux côtés : elle est longue, même si peu de
  choses ont changé ;
- un serveur **restauré d'une sauvegarde** plus ancienne peut remettre dans l'atelier des photos déjà exportées avant la
  coupure : elles sont à écarter à la main ;
- `server_addresses`, s'il est réglé à la main dans `config.json`, est à corriger avant de relier un autre serveur.

Vérifié par `client/galwin/relink_selftest.py` (les décisions, en quelques secondes) et par `station_e2e.py --only relier` et
`--only vide` (vrai serveur, vrais Syncthing : même serveur, joignable ou non au moment de délier, et serveur vide).

## Publication

![Publier : ce qui partira vers le serveur](./img/galwin-publier.webp)

La bibliothèque du PC est partagée avec le serveur par un second dossier Syncthing, `galadriel.<id>.library`, déclaré
par la console à l'appairage : **envoi seul** sur le PC, **réception seule** sur le serveur (corbeille de 30 jours), et
**en pause** sur le PC hors publication (remise en pause à chaque lancement de GalWin). La corbeille et le journal du
moteur (`.galadriel/`) et ses temporaires (`.galadriel-*`) restent sur le PC ; `.galadriel.json` part.

L'écran **Publier** (menu, dans GalWin seulement) montre ce qui partira, par comparaison avec la dernière publication
(`state/published.json` du moteur local) : photos ajoutées, modifiées, supprimées, renommées (même taille et même
date : celles qu'un dossier renommé emporte avec lui), dossiers renommés. La première fois, tout est « ajouté ».
Chaque photo est montrée avec sa miniature (`GET /api/library/publish/photos`, 2 000 au plus par liste) ; celle d'une
photo supprimée vient de la [corbeille](bibliotheque.md#corbeille). Un dossier ou un fichier illisible n'est pas annoncé
comme supprimé : l'écran le nomme. Le serveur garde 30 jours, dans sa propre corbeille, ce qu'une publication supprime.
Cet état ne vaut que pour un serveur : il est refait à chaque [liaison](#délier-et-relier). Le bouton « Publier » (ou `launcher.py --publish`, sans fenêtre) enchaîne :

1. le serveur est-il en sauvegarde ? (`backup_in_progress` de `GET /api/sync/station`) : publication reportée, message ;
2. le moteur écrit le `.galadriel.json` de chaque dossier et note l'état de la bibliothèque (`POST /api/library/publish/prepare`) ;
3. Syncthing reprend le dossier et l'envoie ; on attend que le serveur n'ait plus rien à recevoir (« 100 % » ne
   s'affiche qu'alors), puis pause, quoi qu'il arrive. Après une minute sans progrès, l'écran nomme ce qui attend et dit
   pourquoi ; après 15 minutes, la publication s'arrête
   ([dépannage](syncthing.md#publication-qui-ne-finit-pas), homelab#537) ;
4. le serveur range ce qu'il a reçu et refait ses miniatures (`POST /api/library/scan`, jeton du poste) ; un scan en
   cours est attendu, une sauvegarde commencée entre-temps (503) fait relancer « Publier » plus tard ;
5. le moteur note la publication (`POST /api/library/publish/done`).

Un déplacement fait dans l'Explorateur Windows n'est pas garanti : le `.galadriel.json` suit le dossier, mais une
photo déplacée hors de GalWin arrive sur le serveur comme une suppression et un ajout (son favori et ses tags de la
base du serveur sont perdus ; ceux du XMP restent).

## Partages

L'écran **Partages** de GalWin lit, crée, modifie et révoque les partages **du serveur**, avec les comptes du serveur
comme destinataires (homelab#519). Le même écran que sur le site : la page passe ses demandes au pont
(`server_shares`), que GalWin transmet au serveur avec le jeton du poste (`station.shares_call`, routes `/api/shares…`
seulement), sans mot de passe. Contrepartie acceptée : un jeton volé permettrait de créer des liens ; retirer le poste le
révoque.

- **Lien secret** : il porte l'adresse publique du serveur (console, écran Réglages), sinon l'adresse de la liaison.
  « Voir la galerie » ouvre la galerie du serveur dans le navigateur, où l'on se connecte avec le compte du propriétaire.
- **Dossiers** : retrouvés par leur identité (`.galadriel.json`), car les numéros diffèrent entre le PC et le serveur ; les
  tags et les comptes proposés sont ceux du serveur (`GET /api/shares/choices`). « Partager ce dossier » est dans le menu d'un
  dossier.
- **Pas encore publié, ou modifié depuis** : l'écran le dit et propose « Publier ». L'aperçu de la publication donne ces
  dossiers (`folders.new` et `folders.changed` de `GET /api/library/publish`). Un dossier jamais publié ne peut pas être
  partagé ; un dossier modifié peut l'être, le partage montrant ce qui est déjà publié.
- **Serveur injoignable** : ni lecture, ni création, ni modification, avec la raison.
- **Anciens partages locaux** : avant homelab#519, un partage fait dans GalWin restait dans la base du PC et son lien
  n'ouvrait rien. L'écran les signale et les retire quand on le demande.

## Archive

`archive/<lot>/<AAAA-MM-JJ HHhMMmSS>/` reçoit, à chaque export, les originaux, les RAW et les JSON de l'atelier : un
sous-dossier par exécution, donc jamais deux fois le même nom, même quand l'archive précédente a déjà été envoyée puis
retirée du PC. Où elle vit est un réglage du propriétaire (*Paramètres › Dossiers*), gardé dans `config.json` :

| `archive_mode` | Effet |
|---|---|
| `local` (défaut) | l'archive reste sur le PC, rien n'est envoyé |
| `both` | chaque fichier est aussi envoyé au serveur, la copie du PC est gardée |
| `remote` | chaque fichier est envoyé, puis retiré du PC une fois le contenu confirmé par le serveur |

```json
{"archive_mode": "both", "remote_url": "https://photos.example.org", "remote_user": "proprietaire"}
```

L'envoi utilise le jeton du poste ([Atelier partagé](#atelier-partagé)) : plus de mot de passe du serveur sur le PC
(`remote.secret`, d'avant le jeton, est supprimé après un appairage réussi).

- **Additif, sans aperçu** : à la différence de la bibliothèque, l'archive n'est jamais écrasée ni vidée côté serveur ;
  l'envoi part donc sans confirmation, en tâche de fond (une passe par minute).
- **Vérifié** : le serveur confirme taille et SHA-256 avant qu'un fichier soit considéré comme sauvegardé. En mode
  `remote`, un fichier modifié depuis l'envoi reste sur le PC.
- **Avec le moteur local** : pas de passe pendant une exécution du plan ; un fichier ou un dossier modifié depuis moins
  de 30 s n'est ni lu ni retiré ; le moteur recrée un dossier d'exécution retiré entre-temps.
- **Un état par serveur** : relié à un autre serveur, ou relié de nouveau, le PC fait tout revérifier (homelab#518).
- **Conflit** : un nom déjà présent sur le serveur avec un autre contenu est signalé dans le journal, laissé en place
  des deux côtés.
- **Serveur injoignable, jeton absent ou révoqué** : la passe s'arrête, la suivante reprend ; rien n'est supprimé du PC
  entre-temps.
- **Contrat du serveur** (`app/archive.py`, niveau `station` : jeton du poste ou session du propriétaire) :
  `POST /api/archive/check` reçoit `{"files": [{"path", "size", "sha256"}]}` et rend `{"missing": [...], "conflict": [...]}` ;
  `PUT /api/archive/files?path=<lot/exécution/fichier>` (en-tête `X-Sha256`, corps = le fichier) rend `201` créé, `200`
  déjà là, `409` contenu différent, `422` empreinte fausse, `400` chemin ou en-tête invalide. 200 fichiers au plus par
  vérification ; pas de limite de taille par fichier. Pendant une sauvegarde, l'envoi répond `503
  backup_in_progress` (la vérification reste ouverte). Côté client, le comportement est vérifié contre un faux
  serveur par `client/galwin/archive_selftest.py`, et de bout en bout par `client/galwin/station_e2e.py`.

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

Chaque photo exportée porte dans son XMP une référence à son original (homelab#521), dans le champ standard
`xmpMM:DerivedFrom` : `filePath`, le chemin relatif à l'archive (`<lot>/<exécution>/<nom>`, valable quel que soit
`archive_mode`), et `documentID`, `sha256:<empreinte de l'original>`. L'original est l'image développée, JPEG ou RAW ; le
JSON qui contient le cadre est à côté, sous le même nom. La référence est retirée des fichiers servis ou copiés par un
partage. Les photos exportées avant n'en ont pas.

Recadrer après coup exige encore l'accès à l'archive et une opération « remplacer par un nouveau rendu » qui respecte la
règle de non-écrasement et le journal : **reporté**.

### Front

Les écrans de consultation passent par `useSource()` (client d'API et liens). `PhotoGrid` utilise une grille à fenêtrage
(`VirtualGrid`) : seules les lignes visibles sont dans la page. Limite : la navigation à la tabulation n'atteint pas les
vignettes non montées.

## Paquet Windows

`GalWin-Setup-X.Y.Z.exe` est joint à chaque [release GitHub](https://github.com/Mamath2000/galadriel-win/releases), avec la
même version que l'image du serveur. Il s'installe **pour l'utilisateur courant, sans droits d'administrateur**, dans
`%LOCALAPPDATA%\Programs\GalWin`. Windows 10 (1809) ou 11, 64 bits, avec WebView2 (présent d'origine sur Windows 11).

**Il n'est pas signé** : au premier lancement, SmartScreen affiche « Windows a protégé votre ordinateur » ; Informations
complémentaires, puis Exécuter quand même.

Les réglages (`%LOCALAPPDATA%\GalWin`) et les photos sont ailleurs : ni la mise à jour ni la désinstallation n'y touchent.
Un GalWin réinstallé reprend donc ses réglages.

**Installé et dépôt sont séparés** : un GalWin lancé depuis le dépôt range ses réglages dans `%LOCALAPPDATA%\GalWin-dev`
(`--home DOSSIER` pour un autre). Sur un poste de développement, la première installation montre donc l'écran des
dossiers comme ailleurs. Ne pas donner la même bibliothèque aux deux : GalWin est prévu pour être seul à y écrire. Un
poste qui a lancé le dépôt avant cette séparation renomme une fois `GalWin` en `GalWin-dev`, avant d'installer.

**Mise à jour** (`client/galwin/update.py`) : au lancement, puis toutes les 12 heures, GalWin lit la dernière release du
dépôt. « Rechercher une mise à jour », dans Paramètres › À propos, le fait tout de suite et dit le résultat ; une version
disponible s'y installe aussi, même après un « Plus tard » (absent d'un GalWin lancé depuis le dépôt). Une version
plus récente est annoncée en haut de la fenêtre. « Installer et rouvrir » télécharge l'installeur,
vérifie l'empreinte SHA-256 que donne GitHub, arrête le moteur et Syncthing, remplace le programme et rouvre GalWin.
C'est refusé pendant un export ou une publication. Rien ne s'installe sans le clic. Seules les versions **promues** sont
proposées (`make docker-promote`) : mettre à jour le serveur d'abord, les PC ensuite.

**Sans console** : le raccourci lance `python\GalWin.exe` (le `pythonw.exe` signé de Python, renommé). Les messages vont
dans `%LOCALAPPDATA%\GalWin\launcher.log`, à côté de `galwin.log` (moteur) ; une erreur au démarrage s'affiche dans une
boîte de message. Un second lancement montre la fenêtre déjà ouverte.

**Construction** (`client/package/`), avec Python 3.13 x64, après `npm run build` :

```powershell
python client\package\build.py               # build\GalWin : dossier autonome, contrôlé
python client\galwin\smoke.py --app build\GalWin
python client\package\build.py --installer   # puis l'installeur ; demande Inno Setup 6
python client\package\build.py --lock        # après un changement de dépendances de server/pyproject.toml
```

Python embarqué, exiftool et Syncthing sont figés dans `versions.json`, les dépendances dans `requirements.txt`, avec
leurs empreintes. Pas de PyInstaller : le code tourne comme dans le dépôt. Le workflow `galwin.yml` construit le paquet
à chaque pull request qui le touche, puis l'installe, le met à jour et le désinstalle ; sur un tag `vX.Y.Z`, il joint
l'installeur à une préversion GitHub.

## Jalons

| # | Jalon | Contenu |
|---|---|---|
| G0 | POC Windows | **Fait** : moteur, front, Syncthing, 26 000 photos, plein écran. |
| G1 | Dépôt unique | **Fait** : `server/`, `client/`, `frontend/`, historique conservé. |
| G2 | Mode local | **Fait** : connexion automatique du propriétaire, dossiers choisis à l'installation (homelab#513 ; `--library` pour un script), données dans `%LOCALAPPDATA%`, arrêt et reprise propres. |
| G3 | Syncthing intégré | **Fait** (homelab#507) : archive par exécution (client et serveur), appairage par jeton de poste, transfert de l'arrivée vers l'atelier partagé en envoi-réception, Syncthing lancé par GalWin, « traiter maintenant ». Vérifié par `archive_selftest.py`, `syncthing_selftest.py` et `station_e2e.py` (vrai serveur, deux Syncthing). La bibliothèque passe à G4. |
| G4 | Publication avec aperçu | **Fait** (homelab#508) : bibliothèque en pause, écran « Publier » (aperçu), reprise de la synchro, scan du serveur. Vérifié par `station_e2e.py` (publication vers un serveur vide, dossier partagé renommé puis republié, sauvegarde en cours). |
| G5 | Serveur visualiseur | **Fait** (homelab#509) : rôle `viewer` / `editor`, routes de modification non montées sur le serveur, albums désactivés, favoris et identité des dossiers dans `.galadriel.json`. |
| G6 | Atelier local | **Fait** (homelab#510) : trier, grouper, retoucher et exporter sur le PC, dans l'atelier partagé ; pas de lot à réclamer, le serveur n'a plus d'atelier. Miniatures recalculées par le serveur après publication. |
| G7 | Paquet Windows | **Fait** (homelab#511) : moteur Python, exiftool et Syncthing embarqués, installeur, mise à jour en un clic, construits et essayés en CI. Voir [Paquet Windows](#paquet-windows). |
| — | Référence à l'original dans le XMP | **Fait** (homelab#521) : écrite à chaque export ; prépare le recadrage après coup. Voir [Photo et original](#photo-et-original). |

Plus tard : recadrage après coup, hors-ligne avec file d'attente, miniatures générées
sur le PC.

## Dépôt unique : règles

- Le front React est **commun** : aucune branche de code dans `frontend/` ne dépend de GalWin, hors `hostWindow.ts`.
- `server/` ne connaît pas `client/` ; `client/` appelle `server/app` comme une bibliothèque.
- La CI construit le client sous Windows en plus de l'image Docker ; `make check` ne dépend pas de Windows.
- Le `CHANGELOG` indique la zone (serveur, client) ; la licence PolyForm Noncommercial couvre tout.

## Questions ouvertes

- Sauvegarde du serveur : une écriture est refusée pendant la sauvegarde (`503 backup_in_progress`) ; l'archive la
  traite comme un serveur injoignable (passe suivante), la publication est reportée. Une sauvegarde qui commence
  pendant l'envoi n'arrête pas Syncthing : la copie sauvegardée peut être à moitié publiée.
- Première publication d'une grande bibliothèque : longue (tout part), à lancer quand le PC peut rester allumé.
