---
title: Architecture multi-instance
description: Console de gestion, instances étanches, rôles, partage entre instances, e-mails, sauvegarde et chiffrement (lot 2)
sidebar_position: 7
---

# Architecture multi-instance

Galadriel héberge plusieurs **instances** sur un même serveur. Une instance est la photothèque d'une personne ou d'une
famille : sa bibliothèque, sa boîte d'arrivée, son atelier, son archive, sa base et ses utilisateurs. **Les instances sont
étanches** : elles ne partagent ni base ni dossier, et **le seul pont entre elles est le partage**. Décisions du
2026-12-15 (homelab#416) ; maquettes validées dans homelab#469.

Ce document décrit la cible du lot 1 (multi-instance, sans chiffrement) et ce que le lot 2 (chiffrement) y ajoute.
L'étape réalisée est indiquée en fin de page.

## Deux applications

| Application | Pour qui | Exposition | Ce qu'elle fait |
|---|---|---|---|
| **Console** « Gestion des instances » | le gestionnaire du serveur | réseau local / VPN seulement | créer une instance et son propriétaire, voir l'occupation, envoyer les e-mails, suivre les sauvegardes ; **ne voit jamais les photos** |
| **Galadriel** | les utilisateurs d'une instance | Internet, derrière le proxy | consultation, diaporama, partages et galeries, comptes, synchro des téléphones ; **visualiseur** : il reçoit la bibliothèque publiée par GalWin et ne la modifie pas |

Le compte du gestionnaire dans la console est distinct de son compte dans sa propre instance : autres tables
(`manager`, `manager_session`), autre cookie (`galadriel_console`, car un cookie ne dépend pas du port). Le premier
gestionnaire se crée à la première ouverture de la console (ou en ligne de commande) ; l'écran se ferme dès qu'il en existe
un. Voir [Comptes](comptes.md#console).

**Code et processus séparés** (décision du 2026-12-15) : la console est une application FastAPI à part (`app/console/`),
livrée dans la même image Docker mais lancée comme un autre processus, sur un autre port. Ce port n'est jamais publié
derrière le proxy : l'isolement de la console tient au réseau, pas à un filtrage de chemins. Galadriel ne contient aucune
route de gestion des instances.

- **Déploiement** : deux services docker compose sur la même image, chacun avec sa commande ; seul le port de Galadriel
  passe par le proxy, celui de la console reste sur le réseau local.
- **Interface** : un second point d'entrée Vite (`console.html`) dans `frontend/`, servi par le processus de la console ;
  elle réutilise `theme.css` et ses composants. Les deux interfaces sont **construites séparément** (`dist/` et
  `dist-console/`) : Galadriel, exposé, ne sert aucun fichier de la console.
- **Couleurs** : la console a sa propre palette, en bleu acier (accent `#6cb6e3` au lieu de l'or de Galadriel, fonds
  bleutés), et un badge « Console » dans la barre du haut, pour qu'on ne la confonde jamais avec une instance. Seules les
  variables CSS du thème changent (`console.css`).

### Un rôle par processus : visualiseur ou éditeur

Le même code sert deux rôles (homelab#509), fixés au lancement par `GALADRIEL_ROLE` :

- `viewer` (défaut) : le **serveur**. Les routes de modification de la bibliothèque et de l'atelier (`EDITOR_ONLY` dans
  `auth/policy.py` : `/api/atelier/*`, `/api/library/ops*`, albums, tags, dates, lieux, description, favoris,
  publication) ne sont **pas montées** : elles répondent 404 à tous, propriétaire compris. Le serveur garde la
  consultation, les partages, les comptes, la synchro des téléphones, le transfert de l'arrivée vers l'atelier partagé,
  la réception de l'archive et le scan de la bibliothèque reçue. `GET /api/auth/status` donne `editor: false` : le front
  masque l'atelier, l'historique et les actions de modification.
- `editor` : le **moteur local de GalWin**, posé par son lanceur. Toutes les routes ; il est le seul écrivain des fichiers
  et publie la bibliothèque vers le serveur ([GalWin](galwin.md#publication)).

`tests/test_viewer.py` vérifie qu'aucune route d'écriture n'est joignable en `viewer` ; `tests/test_isolation.py`
tourne dans les deux rôles.

## Comptes et rôles

- **Un compte appartient à une seule instance, avec un seul rôle.** Pas de sélecteur d'instance. Une adresse e-mail
  déjà utilisée dans une instance ne peut pas être invitée dans une autre : on lui fait un partage.
- Rôles dans une instance :

| Rôle | Droits |
|---|---|
| Propriétaire | tout, dont les utilisateurs de l'instance et les partages |
| Opérateur | sur le serveur visualiseur : consultation, présentation, téléchargement des originaux, son téléphone ; ni utilisateurs ni partages (l'atelier et les modifications sont dans GalWin) |
| Lecteur | consultation de toute la bibliothèque et diaporama |

- Pas de périmètre par compte : pour ne montrer qu'une partie des photos, on fait un partage. Détails : [Comptes](comptes.md#rôles).
- La **boîte d'arrivée** appartient au propriétaire, qui y active la synchro du téléphone ; propriétaire et opérateurs y
  déclarent leur téléphone ([Syncthing et téléphone](syncthing.md), homelab#471).
- Les droits restent vérifiés par le serveur, route par route (`auth/policy.py`) ; l'interface ne fait que masquer.

## Données

```
GALADRIEL_CONSOLE_DATA/
  core.db                      base commune : comptes, sessions, instances, gestionnaires, réglages, journal de la console
  geonames/                    lieux GeoNames : données de référence communes, en lecture seule
GALADRIEL_INBOX/               boîtes d'arrivée de toutes les instances, vues par Syncthing
  <id>/                        boîte d'arrivée d'une instance ; un sous-dossier = un lot
    .atelier/                  lots en cours, JSON par photo, plan.json ; partagé avec le PC GalWin (homelab#507)
GALADRIEL_INSTANCES/           les instances, et seulement elles
  <id>/
    library/                   bibliothèque (référence de la consultation)
    state/                     galadriel.db (index de l'instance), miniatures, aperçus, lieux récents
GALADRIEL_ARCHIVES/            peut être sur un autre disque
  <id>/                        originaux, RAW et JSON après export, un sous-dossier par exécution
```

- **Racines séparées** (`config.Roots`) : dans Docker, deux volumes sont deux systèmes de fichiers, même sur un seul
  disque. Rien ne s'y renomme donc de l'un à l'autre : l'archivage copie, vérifie puis supprime, et une instance supprimée est
  mise de côté dans chaque racine. Le moteur local de GalWin garde une racine unique (`GALADRIEL_DATA`), archive comprise.
- **`instances/` ne contient que des instances**, toutes créées par la console : il n'y a **pas d'instance par défaut**.
  Sans instance, Galadriel n'a rien à servir. En développement aussi, une instance de test se crée par la console.
- **Identifiant d'instance** : un nom court (minuscules, chiffres, tirets) choisi à la création et **figé** : c'est le nom
  de son dossier, de son espace de noms PBS et de son dossier Syncthing. Le nom affiché est un champ à part, modifiable.
- **Base commune** (`core.db`) : ce qui concerne l'hébergement, jamais le contenu des photos. Seule la console crée,
  modifie ou supprime une instance ; Galadriel y lit le registre et y tient les comptes et sessions de ses utilisateurs.
- **Base d'instance** : le schéma de la bibliothèque (dossiers, photos, tags, albums, favoris, journal des opérations,
  partages de cette instance). Elle reste un index reconstructible des fichiers, sauf albums, favoris, journal et partages.
- Trois arbres de migrations Alembic (commune, GeoNames, instance), appliqués à chaque base au démarrage.
- **Pas d'index commun des partages** : un partage n'est que dans la base de son instance, le hub le cherche dans chacune
  puis retient la réponse. Une instance restaurée seule reste donc cohérente.
- Les lieux GeoNames (`geonames/`) sont des données de référence communes, en lecture seule pour les instances.
- **Boîtes d'arrivée hors des instances** (`inbox/<id>/`, homelab#471), à part dans leur propre racine. L'atelier y est aussi : l'ouverture d'un lot
  reste un lien dur. Une ancienne boîte `instances/<id>/inbox/` est reprise au démarrage, sans écrasement.

## Dans le code : l'objet `Instance`

`app/instance.py` regroupe tout ce qui travaille sur une photothèque :

- `InstancePaths` : l'arborescence d'une instance. **Tout chemin de fichier d'une instance se lit ici**, jamais dans
  `Settings` ; elle dérive des trois racines (`Settings.roots`) et de l'identifiant (`InstancePaths.under`).
- `Instance` : base, verrou d'écriture, scan, opérations sur les fichiers (`LibraryOps`), atelier, aperçus, exécution du
  plan, lieux récents, boîte d'arrivée.
- **Un verrou d'écriture par bibliothèque** (`writer.write_lock(library)`) : scan, métadonnées, opérations et exécution
  du plan d'une instance s'excluent entre eux, mais n'attendent jamais une autre instance.

## Une application par instance

Un seul processus sert toutes les instances (homelab#459), mais **chaque instance a sa propre application FastAPI**
(`app/instance_app.py`), construite avec ses seuls objets : base, dossiers, verrous, comptes. Une route n'a donc aucun moyen
d'atteindre une autre instance, et il n'y a pas de filtre à ne pas oublier. Coût : environ 2 Mo par instance.

| Requête | Qui répond |
|---|---|
| `/api/health`, `/api/auth/*`, `/api/account/password`, `/api/account/sessions*` | l'application frontale (`app/main.py`) : comptes de tout le serveur, connexion et sessions seulement |
| `/api/shared/open` (lien secret) | l'application frontale : cherche l'instance du jeton dans chacune ; échecs comptés pour tout le serveur |
| `/api/shared/<partage>/*` | l'instance qui possède le partage, quel que soit le compte connecté ; un compte d'une autre instance y est un visiteur, qui n'entre que s'il est nommé dans le partage |
| tout autre `/api/*` | l'instance du compte de la session ; sans session, `401` |
| le reste | l'interface |

- **L'aiguillage (`app/hub.py`) ne donne aucun droit** : l'application de l'instance vérifie de nouveau la session, avec un
  service de comptes qui ne connaît que les siens, puis le rôle (`auth/policy.py`).
- **Ouverture** : toutes les instances au démarrage (migrations sous verrou de fichier, opérations interrompues défaites),
  puis à la demande celles que la console crée ensuite. Une instance en panne répond `503` à ses comptes sans gêner les
  autres, avec un nouvel essai toutes les 10 secondes. Un dossier d'instance absent n'est jamais recréé vide.
- **Identifiant public des partages** : aléatoire (`share.uid`), car les numéros internes se répètent d'une base à
  l'autre. Il n'est pas secret et ne donne aucun accès.
- **Cache du navigateur** : l'identifiant d'une photo est l'empreinte de son chemin relatif, donc la même adresse peut
  désigner deux photos dans deux instances. Les images portent `Vary: Cookie`.
- **Scans** : un seul à la fois sur le serveur par défaut, réglable dans la console (`server_settings.py`). Un scan qui attend ne bloque pas les écritures de
  son instance (`ScanSlots`).
- **Limite** : les instances partagent le processus ; un long développement de RAW chez l'une peut ralentir les autres.

`tests/test_isolation.py` parcourt toutes les routes avec deux instances jumelles (mêmes chemins, mêmes numéros) : rien de
l'une n'est lu ni modifié avec une session de l'autre. Une nouvelle route y entre d'elle-même.

## Partage entre instances

Fait (homelab#461).

- Tout propriétaire crée des partages de dossiers et / ou de tags de son instance, en lecture seule.
- **Destinataires** : des comptes de son instance ou d'une autre, ajoutés par leur **adresse e-mail exacte**
  (`POST /api/shares/recipient`, jamais de recherche partielle ni de liste des comptes du serveur, essais limités), et / ou
  un lien secret pour qui n'a pas de compte. Les destinataires sont prévenus par e-mail. Le propriétaire de l'instance n'est
  jamais destinataire : il voit déjà tout.
- **Accès** : `hub.InstanceRoute` transmet le compte d'une autre instance comme visiteur (`request.state.visitor`) ; la
  garde du partage ne le fait entrer que s'il est nommé. Le propriétaire d'une autre instance n'est qu'un destinataire :
  pas d'aperçu des partages désactivés (`Shares.owns` vérifie l'instance).
- « **Partagés avec moi** » regroupe tout ce qu'un compte a reçu, toutes instances confondues, avec le nom de l'instance
  d'origine. Le propriétaire y a accès aussi.
- **Regarder = le partage ; garder = une copie.** Le **propriétaire** d'une autre instance (pas un lecteur ni un opérateur)
  peut copier une photo ou un dossier du partage, si le téléchargement est autorisé (`POST /api/shared/<partage>/import`,
  500 photos au plus par copie). Les JPEG servis au téléchargement (sans GPS ni noms de personnes si le partage les masque, jamais le RAW ni
  l'original) arrivent dans **sa boîte d'arrivée** comme un nouveau lot `AAAA-MM-JJ - <nom du partage>`, à ranger depuis
  l'Atelier. Le lot n'apparaît qu'une fois complet (dossier caché puis renommé). La copie lui appartient et reste si le
  partage est retiré. Audit des deux côtés.
- **`hub.Bridge` est le seul pont** : la liste des partages reçus, la copie vers une autre boîte d'arrivée, et l'oubli d'un
  compte supprimé dans les partages de toutes les instances.

## Synchro du téléphone

Code : `app/sync/` (homelab#471), sur le modèle des e-mails.

- **L'instance écrit un état voulu et une demande, la console l'applique.** Tables `sync_instance` (activée ou non),
  `sync_device` (un téléphone, une seule instance), `sync_folder` (un dossier du téléphone, un lot) et `sync_request`,
  dans la base commune, écrites dans la même transaction. Ni secret ni chemin : la clé de l'API de Syncthing n'est connue
  que de la console ([secrets](configuration.md#secrets-de-la-console)), et `sync_state` dit seulement à Galadriel si la synchro peut être proposée et
  l'ID du serveur.
- **Réconciliation** : la console relit tout l'état voulu d'une instance et fait converger Syncthing (dossiers
  `galadriel.<instance>.<n>` en Réception seule, appareils `galadriel.<instance>: …`), à chaque demande, au démarrage et
  toutes les heures. Rien de la base n'est cru sur parole : instance au registre, chemin calculé et revalidé, compte
  propriétaire ou opérateur de l'instance, plafonds.
- **PC GalWin** (homelab#507, #508) : deux dossiers de plus, avec lui seul : l'atelier (`galadriel.<instance>.atelier`,
  envoi-réception) et la bibliothèque (`galadriel.<instance>.library`, réception seule ici, corbeille de 30 jours).
  Syncthing voit `GALADRIEL_INBOX` et `GALADRIEL_INSTANCES`, mais la console n'y partage que ces dossiers.
- Compte supprimé : ses téléphones et dossiers disparaissent (clés étrangères) et une demande réveille la console.

## E-mails

Usages : invitation (la personne choisit son mot de passe), mot de passe oublié, partage reçu, alertes de sécurité et
de sauvegarde, photos en attente dans la boîte d'arrivée (une fois par jour au plus, homelab#472), nouveau téléphone ; au lot 2, notifications de l'accès d'urgence. Code : `app/mail/`. Réglages :
[Configuration](configuration.md#e-mails) ; effets pour les comptes : [Comptes](comptes.md#e-mails).

- **Seule la console envoie.** Galadriel, exposé sur Internet, dépose une demande dans la base commune (table `mail`) : il
  ne connaît ni le compte SMTP ni son mot de passe. Au démarrage, la console écrit dans `mail_state` si elle a de quoi
  envoyer ; Galadriel ne propose une invitation ou « Mot de passe oublié » que dans ce cas.
- **Ni texte ni lien dans la file** : un type, un compte et quelques détails (nom du partage, adresse d'une connexion),
  effacés dès que l'e-mail est parti ou abandonné. L'e-mail est rédigé au moment de l'envoi.
- **Liens à usage unique** (`account_link`) : le jeton est créé à l'envoi, gardé seulement par son empreinte, et voyage dans
  le fragment `#` de l'adresse puis dans le corps d'une requête : il n'apparaît dans aucun journal. L'adresse du site
  vient de l'écran Réglages de la console, sinon de `GALADRIEL_PUBLIC_URL`, jamais de l'en-tête `Host` d'une requête.
- **Reprise** : un e-mail est réservé avant l'envoi, donc un arrêt brutal ne le perd pas. Refus passager : nouvel essai après
  1, 5, 15, 30, 60 puis 120 minutes, abandon au bout de 24 h. Refus définitif : abandon tout de suite. Serveur
  injoignable ou mot de passe SMTP refusé : **tout l'envoi** est suspendu aussi longtemps, pour ne pas faire bloquer le
  compte chez le fournisseur.
- Envoi presque immédiat depuis la console, sous 10 secondes pour ce que dépose Galadriel.

## Sauvegarde

- **Pilotée par Homelab Manager**, par un plugin « Galadriel » : on hérite de sa planification, de son suivi, de ses
  alertes et de la copie hors site tirée par pbs-canicoif.
- **Une sauvegarde par instance** : un groupe PBS par instance (`galadriel-<instance>`), un pour la base commune.
- Galadriel prépare seulement : liste de ce qu'il faut envoyer, gel des écritures pendant l'envoi, instantané cohérent
  des bases, vérification d'une restauration. Voir [Sauvegarde](sauvegarde.md).
- Chiffrement côté client PBS, jeton sans droit de suppression, élagage par PBS, instantanés mensuels protégés : réglages
  de PBS et du plugin (homelab#462).

## Lot 2 : chiffrement

Option à la création d'une instance (cochée par défaut). Fichiers et base chiffrés avec une clé d'instance enfermée par
les mots de passe de ses utilisateurs ; clé de secours et **accès d'urgence** (contacts de confiance, délai de refus,
notification) pour qu'un proche ne perde jamais ses photos ; le gestionnaire ne détient aucune clé. Le chiffrement se
branche sur la couche d'accès aux fichiers de l'instance. homelab#465 à #468.

## Avancement

| Étape | Issue | État |
|---|---|---|
| Note d'architecture | homelab#455 | cette page |
| Objet `Instance`, chemins d'instance, verrou par bibliothèque | homelab#456 | fait ; l'accès aux fichiers n'est pas encore centralisé dans une couche unique |
| Base commune et console | homelab#457 | fait : base commune, base GeoNames, base par instance, console (web et ligne de commande). Les sauvegardes s'y ajouteront avec homelab#462 |
| E-mails | homelab#458 | fait : file d'envoi, invitation, mot de passe oublié, partage reçu, alertes de connexion et de mot de passe. L'alerte de double authentification viendra avec homelab#419, celles de sauvegarde (modèle prêt) avec homelab#462 |
| Plusieurs instances étanches | homelab#459 | fait : un processus, une application par instance, test d'étanchéité |
| Rôles propriétaire, opérateur, lecteur | homelab#460 | fait : droits par rôle, Réglages › Utilisateurs, périmètres des comptes retirés |
| Partage entre instances | homelab#461 | fait : destinataire par adresse e-mail, « Partagés avec moi » de toutes les instances, copie dans sa boîte d'arrivée |
| Sauvegarde PBS | homelab#462 | côté Galadriel fait : commandes du plugin, gel des écritures, instantanés, vérification d'une restauration. Reste le plugin Homelab Manager et les réglages de PBS |
| Exposition et sécurité | homelab#463 | à faire |
| Import par instance et mise à l'épreuve | homelab#464 | à faire |
