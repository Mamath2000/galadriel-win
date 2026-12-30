---
title: Syncthing et téléphone
description: Recevoir les scans du téléphone dans la boîte d'arrivée de chaque instance
sidebar_position: 9
---

# Syncthing et téléphone

Syncthing copie les dossiers de scans du téléphone dans la **boîte d'arrivée** de l'instance
(`GALADRIEL_INBOX/<id>/`), où l'[atelier](atelier.md) la reprend.

```text
Téléphone (Envoi seul) ──Syncthing──► serveur (Réception seule) ──► inbox/<instance>/<compte> - <dossier>/ ──► atelier
```

**Qui fait quoi** (homelab#471) :

- le **gestionnaire** relie la console au serveur Syncthing (adresse et clé de l'API, [Configuration](configuration.md#syncthing)) ;
- le **propriétaire** d'une instance active ou coupe la synchro de son instance, **Paramètres › Synchro mobile** ;
- le propriétaire et les **opérateurs** associent **leur** téléphone, un seul par compte, dans **Mon compte** ;
- ensuite **tout se fait sur le téléphone** : chaque répertoire partagé avec le serveur est accepté par la console, toute
  seule, en une dizaine de secondes.

Chaque partage est reçu en **Réception seule**, de ce seul téléphone, dans `inbox/<instance>/<compte> - <nom du partage>/` :
un **lot** de l'atelier, auquel s'ajoutent les photos suivantes. Un téléphone ne voit donc que ce qu'il a lui-même envoyé.

Règles : un téléphone ne sert qu'**un** compte ; 20 partages au plus par téléphone, 10 téléphones au plus par instance. Chaque
nouveau téléphone est signalé par e-mail aux propriétaires de l'instance. Retirer un partage, un téléphone ou couper la synchro
arrête la réception ; la boîte d'arrivée ne change pas.

## 1. Côté serveur (gestionnaire, une fois)

Le service `syncthing` de `compose.sample.yml` (`galadriel-syncthing`, image `syncthing/syncthing:2`) démarre avec
les autres. Il monte `GALADRIEL_INBOX` sous `/var/syncthing/inbox` et
`GALADRIEL_INSTANCES` sous `/var/syncthing/instances` (pour la seule bibliothèque d'un PC GalWin) : pas de volume à
ajouter par instance. L'atelier de chaque instance y est aussi (`inbox/<id>/.atelier/`), pour
le [PC GalWin](#le-pc-galwin).

| Port | Rôle | Exposition |
|---|---|---|
| 8384/tcp | Interface d'administration et API | **Réseau local / VPN seulement**, jamais derrière NPM ; la console passe par le réseau du compose |
| 22000/tcp et udp | Synchronisation (protocole propre à Syncthing, pas du HTTP) | Aucune ouverture nécessaire (voir [Réseau](#réseau)) |

1. Ouvrir `http://<serveur>:8384` et **définir un mot de passe** d'administration (Actions → Configuration → Interface
   graphique).
2. Au même endroit, onglet Général, copier la **clé de l'API**, créée par Syncthing à son premier démarrage.
3. Console, écran **Syncthing** : coller la clé (l'adresse proposée est celle du compose), **Enregistrer**, puis **Tester et
   appliquer**. La console lit l'ID du serveur, vérifie que Syncthing voit bien
   la boîte d'arrivée (dossier témoin `inbox/.galadriel-mount`), coupe l'ouverture de port par UPnP, puis applique l'état
   de toutes les instances. Elle recommence toute seule au démarrage et toutes les heures : une modification faite à la
   main dans l'interface de Syncthing sur un dossier « Galadriel · … » est défaite.

![Console : la connexion à Syncthing](./img/console-syncthing.webp)

Les fichiers reçus appartiennent à `PUID:PGID` du `.env`, le même que Galadriel : sans
cela, l'ouverture d'un lot ne pourrait pas les déplacer.

## 2. Associer un téléphone

Le propriétaire coche d'abord **Paramètres › Synchro mobile** (une fois par instance). Puis chacun, dans **Mon compte** :

1. Installer **Syncthing-Fork** (F-Droid, ou le Play Store).
2. Onglet Appareils, ajouter un appareil et **scanner le QR code** affiché par Galadriel (ou coller l'identifiant).
3. Menu de Syncthing-Fork → Afficher l'ID : donner à Galadriel ses **4 premiers caractères**, puis **Associer**.

La console cherche, parmi les appareils inconnus qui se présentent au serveur, celui qui commence ainsi. Galadriel ne montre
jamais cette liste : elle peut contenir le téléphone de quelqu'un d'une autre instance. Si deux téléphones en attente
commencent pareil, il en demande 7. Une demande expire après 15 minutes.

## 3. Ajouter un répertoire photo (sur le téléphone)

1. Syncthing-Fork, onglet Partages, icône d'ajout : un nom (celui du lot), le répertoire, et activer l'appareil du serveur.
2. Type de partage : **Envoi seul**.
3. Le partage apparaît dans Mon compte. Réglages de Syncthing-Fork : démarrer au lancement de l'appareil, et choisir les
   conditions d'exécution (Wi-Fi seul, ou aussi les données mobiles ; pendant la charge ou non).

Un partage **retiré** dans Galadriel n'est pas repris tout seul, même si le téléphone le propose encore : bouton **Reprendre**.
Un partage chiffré par mot de passe est refusé, comme un identifiant de dossier déjà pris sur le serveur ; la raison est
affichée dans Mon compte. Les dossiers `galadriel.<instance>.<n>` créés avec la version 0.1.11 continuent sans rien refaire.

**Envoi seul côté téléphone, Réception seule côté serveur, toujours** : l'ouverture d'un lot *déplace* les fichiers hors de
la boîte d'arrivée ; avec un partage dans les deux sens, cette suppression remonterait au téléphone.

## Le PC GalWin

Le propriétaire peut ajouter **son PC** ([GalWin](galwin.md), homelab#507) : il fait l'atelier en local. Il ne reçoit
**pas** la boîte d'arrivée : le serveur déplace les scans dans l'**atelier** de l'instance, et c'est ce dossier que
Syncthing partage avec le PC, dans les deux sens.

```text
Téléphone (Envoi seul) ──► arrivée du serveur (Réception seule) ──transfert──► atelier (Envoi et réception) ◄──► PC
```

- **Transfert** : un fichier de l'arrivée stable depuis le délai du poste (une heure par défaut) est déplacé dans
  l'atelier (`inbox/<id>/.atelier/`), dans le lot habituel (`<AAAA-MM> - <compte> - <dossier>`, RAW et JPEG d'un même
  compte réunis), sous un nom que Windows accepte. Le serveur n'y crée que des fichiers nouveaux ; il n'écrit ni
  `plan.json` ni JSON de photo, que seul le PC écrit. « Traiter maintenant » (GalWin) le fait tout de suite ; les 30 s
  de stabilité restent.
- **Photos en attente** (homelab#514) : l'étape Lots de GalWin dit où en sont les fichiers : en cours de réception sur le
  serveur (moins de 30 s compris), reçus et en attente du délai avec l'heure prévue du transfert, en cours de réception
  sur ce PC, ou illisibles et restés sur le serveur. Une icône les distingue de ceux de la boîte d'arrivée du PC. « Traiter maintenant » est dans ce message, qui se met à jour seul et
  disparaît quand il n'y a plus rien ; rien ne s'affiche si le PC n'est pas relié. Serveur injoignable : c'est dit, et
  « Traiter maintenant » est désactivé.
  Lancer GalWin ne déclenche pas le transfert.
- **Dossier atelier** : un par instance, `galadriel.<id>.atelier`, « Galadriel · atelier » sur le PC, partagé avec ce
  seul appareil, avec un **versionnage « corbeille » de 30 jours** côté serveur : l'export du PC déplace les originaux
  vers son archive, la suppression se propage et le serveur en garde la copie 30 jours dans `.atelier/.stversions/`.
  Motifs ignorés des deux côtés : `(?d).*.tmp` (écritures atomiques du moteur), `Thumbs.db`, `desktop.ini`,
  `.DS_Store`.
- **Dossier de la bibliothèque** (homelab#508) : un par instance, `galadriel.<id>.library`, « Galadriel ·
  bibliothèque » : **envoi seul** sur le PC, **réception seule** sur le serveur (`GALADRIEL_INSTANCES/<id>/library`,
  vue par Syncthing sous `/var/syncthing/instances`), corbeille de 30 jours côté serveur. Le PC le tient **en pause** et
  ne le reprend que le temps d'une [publication](galwin.md#publication). Motifs ignorés des deux côtés : `/.galadriel`
  (corbeille et journal du moteur, restés sur le PC), `(?d).galadriel-*`, `(?d).*.tmp`, `(?d)*_exiftool_tmp`,
  `Thumbs.db`, `desktop.ini`, `.DS_Store` ; `.galadriel.json` part. Sans le volume `instances` dans le service
  syncthing, l'atelier marche et l'erreur de la synchro le signale.
- **Dossier retiré puis redéclaré** : Syncthing oublie les suppressions, qui reviendraient. Ne pas retirer ces dossiers à
  la main : « Délier ce PC » puis « Relier ce PC » font la [reprise](galwin.md#délier-et-relier) (homelab#518).
- **Nettoyage** : aucun autre. La boîte d'arrivée se vide par le transfert ; l'atelier, par l'export.

**Appairage** (une fois, et à la réinstallation du PC) : le propriétaire lance `station.py pair` sur le PC et donne son
mot de passe, qui sert à une connexion et n'est jamais gardé. GalWin envoie l'identifiant de son Syncthing et un nom ;
le serveur répond avec le sien, le dossier atelier et un **jeton de poste**, gardé chiffré sur le PC. Ce jeton n'ouvre
que l'archive, le transfert, l'appairage, le scan après publication et la gestion des partages (niveau `station` de
`auth/policy.py`) ; retirer ou remplacer le poste le
révoque. Un seul PC par instance. Un PC réinstallé a un nouvel identifiant : il ne remplace l'ancien que sur demande
explicite (`--replace`), mot de passe redonné ; le remplacement est inscrit au journal de l'instance. Chaque nouveau PC
est signalé par e-mail à tous les propriétaires.

| Route | Niveau | Effet |
|---|---|---|
| `GET /api/sync/station` | poste | poste déclaré (connecté, dernier vu, délai, [`library_problem`](#publication-qui-ne-finit-pas)), ID et adresses du serveur, `server_id` (identité de l'instance sur ce serveur), dossiers atelier et bibliothèque, dernier transfert, `backup_in_progress`, et `inbox` : ce qui attend dans la boîte d'arrivée, en nombres seulement (`receiving`, `waiting`, `unreadable`, `transfer_at` ; `null` sans poste) |
| `POST /api/sync/station/pair` | poste | `{"device_id", "name", "replace", "password"}` : appairage ; rend aussi `token` (nouveau jeton, une fois) |
| `POST /api/sync/station/process` | poste | « traiter maintenant » : `202`, suivi dans `transfer` de `GET` |
| `PATCH /api/sync/station` | propriétaire | `{"transfer_delay"}` : délai du transfert automatique, en secondes (0 à 7 jours) |
| `DELETE /api/sync/station` | poste | retire le PC et révoque son jeton (« Délier ce PC », homelab#518) |
| `GET /api/sync/station/files` | poste | fichiers de l'atelier et de la bibliothèque du serveur (`{chemin: [taille, mtime_ns]}`), et identité des dossiers : ce que le PC compare avant de [reprendre](galwin.md#délier-et-relier) |
| `POST /api/sync/station/aside` | poste | `{"atelier": {…}, "library": {…}}` : range ces fichiers dans la corbeille de Syncthing (30 jours) s'ils sont toujours tels que listés ; rend `aside` (nombre) et `changed` (laissés en place) |
| `POST /api/library/scan` | poste | après une publication : le serveur range ce qu'il a reçu (`409` si un scan tourne déjà, `503 backup_in_progress`) |
| `/api/shares…` | poste | lire, créer, modifier et révoquer les partages depuis GalWin (homelab#519), voir [Partages](galwin.md#partages) ; `/api/shares/mine` reste à une session |

« Poste » : le jeton (`Authorization: Bearer galwin.<id>.<secret>`) ou la session du propriétaire. Avec le jeton,
l'appairage ne vaut que pour le même PC et ne rend pas de nouveau jeton ; avec la session, le même PC reçoit un nouveau
jeton (l'ancien est révoqué). Erreurs : `409 sync_unavailable` (la console n'a pas encore joint Syncthing),
`409 sync_disabled` (synchro à activer dans Paramètres), `403 second_factor_required` (compte avec double authentification, code de plus de 10 minutes), `409 station_exists` (autre PC déclaré, sans `replace`),
`403 invalid_password`, `403 password_required` (autre PC demandé avec le jeton), `409 device_taken`,
`422 invalid_device_id`, `401 invalid_station_token`.

## Réseau

Le protocole de Syncthing n'est pas du HTTP : NPM ne peut pas le relayer (seule l'interface 8384 est du HTTP, et elle ne
doit pas être publiée). La synchro ne dépend donc ni de l'adresse publique de Galadriel ni du VPN :

- **Sur le Wi-Fi de la maison** : découverte locale ou adresse directe `tcp://<serveur>:22000`, rien à configurer.
- **Hors du Wi-Fi** : aucun port n'est ouvert. Les deux appareils se joignent par la **découverte globale** et les **relais
  publics** de Syncthing, laissés activés (Paramètres → Connexions). Le contenu reste chiffré de bout en bout ; seules les
  métadonnées de connexion (identifiant d'appareil, adresses IP) passent par les serveurs publics. C'est lent, mais
  suffisant pour des scans. Alternative sans serveur public : le téléphone sur le VPN, et l'adresse
  `tcp://<ip du serveur>:22000` sur l'appareil serveur.

## Ce qui arrive dans l'atelier

- Les fichiers en cours de transfert (`.syncthing.*.tmp`) et ceux modifiés depuis moins de 30 s sont **laissés** et repris à
  l'ouverture suivante.
- Un dossier du téléphone = un lot « `<compte> - <dossier>` ». Ouvert, il est vidé mais reste en place (Syncthing en a
  besoin) et disparaît de la liste jusqu'aux scans suivants, qui s'ajoutent au même lot de l'atelier.
- Les sous-dossiers d'un dossier du téléphone sont signalés et laissés en place : un dossier du téléphone par lot.
- **Une photo effacée du téléphone avant l'ouverture du lot disparaît aussi de la boîte d'arrivée** (choix assumé).
- **HEIC n'est pas pris en charge** : configurer l'application de scan du téléphone pour produire du JPEG, ou du DNG.
- Un e-mail quotidien prévient le propriétaire quand des photos attendent (case dans **Mon compte**, homelab#472).

## Vérifier et dépanner

| Symptôme | Cause probable |
|---|---|
| « La synchro n'est pas encore réglée sur ce serveur » | Clé non saisie dans la console (écran Syncthing), ou la console n'a pas encore joint Syncthing |
| Console : « Syncthing ne voit pas …/.galadriel-mount » | Le volume `GALADRIEL_INBOX` manque au service `syncthing` : sans lui, les scans arriveraient dans le conteneur et seraient perdus |
| Console : « clé de l'API refusée » | La clé a changé dans Syncthing : la copier de nouveau dans la console, écran Syncthing |
| Console : « CERTIFICATE_VERIFY_FAILED » | Adresse en `https://` : le certificat de Syncthing est auto-signé, la console le refuse. Saisir `http://galadriel-syncthing:8384` (réseau du compose, la clé ne quitte pas l'hôte) et ressaisir la clé |
| « Recherche du téléphone » ne finit pas | Syncthing-Fork arrêté (conditions d'exécution), serveur non ajouté sur le téléphone, relais désactivés (hors Wi-Fi), ou mauvais caractères |
| Un partage n'apparaît pas dans Mon compte | Appareil du serveur non activé dans ce partage, ou partage refusé (la raison y est affichée) |
| Le dossier reste « Non synchronisé » ou « Déconnecté » | Téléphone hors ligne, ou relais désactivés (hors Wi-Fi) |
| Le serveur affiche des « éléments modifiés localement » | Normal en Réception seule : les fichiers déplacés vers l'atelier n'existent plus dans le dossier. Ne **pas** utiliser « Annuler les modifications locales », qui les recopierait dans la boîte d'arrivée |
| Fichiers en double dans l'atelier | Un fichier déjà déplacé a été modifié sur le téléphone (il revient), ou « Annuler les modifications locales » a été utilisé |
| GalWin : « L'envoi n'avance plus » | Voir [Publication qui ne finit pas](#publication-qui-ne-finit-pas) |
| Erreur d'écriture dans `inbox` | `PUID`/`PGID` du service `syncthing` différents de ceux du propriétaire de `GALADRIEL_INBOX` |

Test de bout en bout : déposer une photo dans le dossier du téléphone, attendre qu'elle apparaisse dans
`inbox/<id>/<compte> - <dossier>/`, puis **Analyser** dans l'interface de Galadriel (étape Lots).

### Publication qui ne finit pas

Après une minute sans progrès, l'écran **Publier** de GalWin donne le nombre d'éléments que le serveur attend, les
premiers noms et la cause (homelab#537). La console relève cette cause toutes les 10 s quand le PC est connecté et la
donne dans `station.library_problem` de `GET /api/sync/station` : `errors` (nombre d'éléments refusés), `cause`
(`denied`, `full`, `read_only`, `stopped`, `other`), `deleted` et `changed` (faits directement sur le serveur) ; `null`
si tout va. Jamais un nom de fichier : ceux de l'écran viennent du Syncthing du PC. L'envoi finit seul si le serveur est
réparé dans les 15 minutes ; sinon, relancer « Publier ».

**Le serveur n'a pas le droit d'écrire.** Un dossier de `GALADRIEL_INSTANCES/<id>/library` n'appartient pas à
`PUID:PGID` (restauration, copie faite à la main sur le NAS) : `permission denied` ou `operation not permitted` dans
Syncthing. Chercher les dossiers en cause, puis les rendre à cet utilisateur :

```bash
find <GALADRIEL_INSTANCES>/<id>/library ! -user <PUID> -print | head
chown -R <PUID>:<PGID> <GALADRIEL_INSTANCES>/<id>/library
```

**Un dossier a été supprimé ou modifié directement sur le serveur.** En réception seule, Syncthing garde ce changement et
ne reprend pas les fichiers. Rien n'est annulé automatiquement : au propriétaire de choisir.

- Remettre le serveur comme le PC : dans l'interface de Syncthing du serveur, dossier
  `Galadriel · <id> · bibliothèque`, **« Annuler les modifications locales »**. Cela **efface aussi les fichiers ajoutés** sur le serveur :
  regarder d'abord la liste des éléments modifiés localement. Ce remède ne vaut que pour la bibliothèque, **jamais pour
  un dossier de téléphone** (voir le tableau ci-dessus).
- La suppression était voulue : supprimer aussi ces photos dans GalWin, puis publier.

Un changement fait sur le NAS n'est vu qu'à la relecture du dossier, au plus une heure après. Pour l'éviter : ne rien
changer à la main dans `library/` sur le serveur, tout passe par GalWin.

## API de Syncthing utilisée par la console

Documentation officielle, `/rest/config/*` depuis Syncthing 1.12, vérifié dans le code de la 2.x. Clé par l'en-tête
`X-API-Key` ; aucune redirection suivie.

| Besoin | Appel |
|---|---|
| ID du serveur, version | `GET /rest/system/status` (`myID`), `GET /rest/system/version` |
| Montage de la boîte d'arrivée | `GET /rest/system/browse?current=/var/syncthing/inbox/.galadriel-mount` |
| Montage des instances (bibliothèque d'un PC) | `GET /rest/system/browse?current=/var/syncthing/instances/<id>/library` |
| PC connecté, dernier vu | `GET /rest/system/connections`, `GET /rest/stats/device` |
| Ce qui empêche de recevoir la bibliothèque | `GET /rest/db/status?folder=<id>` (`error`, `pullErrors`, `receiveOnlyChangedDeletes`, `receiveOnlyChangedFiles`), `GET /rest/folder/errors?folder=<id>` ; jamais `POST /rest/db/revert` |
| Téléphones et partages proposés | `GET /rest/cluster/pending/devices`, `GET /rest/cluster/pending/folders` (depuis 1.13) |
| Pas d'UPnP | `PATCH /rest/config/options` `{"natEnabled": false}` |
| Appareils | `GET` / `POST /rest/config/devices`, `DELETE /rest/config/devices/{id}` |
| Dossiers | `GET` / `POST /rest/config/folders`, `DELETE /rest/config/folders/{id}` |
| Motifs ignorés | côté PC, `POST /rest/db/ignores?folder=<id>` (atelier) ou `.stignore` écrit par GalWin (bibliothèque, en pause) ; côté serveur, la console écrit `.stignore` |

Deux comportements de Syncthing guident l'ordre des appels : un appareil non déclaré est retiré d'un dossier **sans
erreur** (d'où l'appareil d'abord, puis une relecture du dossier) ; un `POST` de dossier part des valeurs par défaut et
range l'objet sous l'`id` du corps.
