---
title: Comptes et rôles
description: Console, rôles propriétaire / opérateur / lecteur, invitations et e-mails, mots de passe, sessions, limitation des tentatives et récupération
sidebar_position: 3
---

# Comptes et rôles

Reprise du fonctionnement de homelab-manager. **Un compte appartient à une seule instance** ([Architecture
multi-instance](architecture.md#comptes-et-rôles)) : Galadriel ne voit que les comptes de l'instance qu'il sert, et un
identifiant est unique sur tout le serveur. Toute l'API est protégée : sans session, chaque route répond `401`, sauf
l'état de santé, la connexion, l'état de l'authentification et les liens (reçus par e-mail, ou de partage).

## Rôles

Un compte a **un seul rôle** dans son instance, choisi par le propriétaire. Chaque rôle a les droits du précédent :

| Rôle | Valeur | Droits |
|---|---|---|
| Lecteur | `reader` | Consulter **toute** la bibliothèque (années, dossiers, albums, recherche, visionneuse) et lancer un diaporama |
| Opérateur | `operator` | En plus : présentation, fichiers d'origine, son téléphone. Sur le serveur visualiseur (homelab#509), l'atelier et les modifications (dates, lieux, tags, favoris, dossiers, corbeille) n'existent pas : ils sont dans GalWin, chez le propriétaire ; l'indexation est au propriétaire |
| Propriétaire | `owner` | En plus : utilisateurs de l'instance et partages |

Une instance a au moins un propriétaire, et peut en avoir plusieurs.

**Les droits sont vérifiés par le serveur sur chaque requête** : l'interface ne fait que masquer ce qui n'est pas autorisé.
Chaque route de l'API est classée dans `server/app/auth/policy.py` ; **tout ce qui n'est pas classé est refusé,
propriétaire compris**, et un test échoue tant qu'une route n'a pas de niveau.

**Il n'y a pas de réglage « ce compte ne voit que ces dossiers »** (il existait avant homelab#460) : pour ne montrer qu'une
partie des photos, on fait un [partage](#partages).

### Utilisateurs de l'instance

![Paramètres, Utilisateurs](./img/utilisateurs.webp)

**Paramètres › Utilisateurs** (propriétaire) : liste des comptes avec leur rôle, leur dernière connexion et leur état ; le
bouton **Ajouter un utilisateur** invite par e-mail. L'identifiant de connexion est proposé d'après l'adresse. Sans e-mail, un mot de passe temporaire est
affiché une seule fois.

**Un compte = une adresse = une instance.** Une adresse déjà utilisée dans une autre instance du serveur ne peut pas être
invitée (`409 email_elsewhere`) : l'écran propose un partage à la place.

| Route (propriétaire) | Rôle |
|---|---|
| `GET` / `POST /api/users` | Lister / créer : `{"username", "name"?, "email"?, "profile"?}`, `profile` valant `reader` par défaut |
| `PATCH` / `DELETE /api/users/{id}` | Modifier (dont le rôle, champ `profile`) / supprimer |
| `POST /api/users/{id}/send-link` | Lien de connexion à usage unique par e-mail |
| `POST /api/users/{id}/reset-2fa` | Retirer la [double authentification](#double-authentification) d'un autre compte : `{"password"}`, celui du propriétaire |
| `GET` / `PUT /api/settings/security` | Double authentification obligatoire et durée des appareils de confiance : `{"require_2fa", "trusted_days"}` |

Un propriétaire qui a la double authentification redonne son mot de passe (`password`) pour nommer un propriétaire ou changer
l'adresse e-mail d'un propriétaire : sinon, une session volée suffirait à la contourner.

### Mon compte et paramètres de l'instance

Ce qui est propre à chacun est dans **Mon compte** (son nom, en haut à droite) : profil en lecture seule, téléphone
([Syncthing](syncthing.md)), notifications, mot de passe, double authentification, clés d'accès et sessions.

Ce qui concerne la photothèque est dans ses **Paramètres**, pour le propriétaire seulement : en bas du
[menu](interface.md#menu), ou bouton de Mon compte.

| Écran | Contenu | Route |
|---|---|---|
| **À propos** | Écran ouvert en premier : version installée, dépôt, nouveautés, documentation, licence et logiciels utilisés | |
| **Utilisateurs** | Comptes et rôles (ci-dessus) | `/api/users` |
| **Sécurité** | [Double authentification](#double-authentification) obligatoire, durée des appareils de confiance | `GET` / `PUT /api/settings/security` |
| **Synchro mobile** | Activer la synchro, voir et retirer les téléphones de chacun | `GET` / `PUT /api/settings/sync` |
| **État** | [À faire](interface.md#état-et-lancement) ; photos, vidéos, à dater, atelier, partages ; photos en attente par utilisateur ; espace occupé (mesuré en tâche de fond) | `GET /api/settings/status` |
| **Journal** | Comptes, partages et accès, e-mails, synchro, actions de la console, opérations en échec ; filtre par type et « Erreurs seulement » | `GET /api/settings/log?source=…&errors=true` |

Le journal ne montre jamais le contenu d'un e-mail.

## Partages

![Les partages en cours](./img/partages.webp)

![Modifier un partage](./img/partage.webp)

Un **partage** ouvre des dossiers (sous-dossiers compris) et / ou des tags **en lecture seule** à des comptes nommés
de l'instance et, en option, à qui connaît un **lien secret** (Partages, dans le menu, ou « Partager ce dossier » dans un
dossier ; propriétaire seulement). Le propriétaire les crée sur le site ou dans GalWin : ce sont les mêmes, ceux du serveur
(voir [GalWin](galwin.md#partages)).

| Réglage | Effet |
|---|---|
| Périmètre | dossiers **et** tags, au moins un ; aperçu du nombre de photos avant création |
| Personnes | lecteurs et opérateurs de l'instance, qui en voient déjà toutes les photos (le partage leur met une sélection en avant), et comptes d'autres instances, ajoutés par leur adresse e-mail exacte (`POST /api/shares/recipient`). Tous le retrouvent dans « Partagés avec moi » (`GET /api/shares/mine`). Le propriétaire d'une autre instance peut copier des photos chez lui si le téléchargement est autorisé ([Partage entre instances](architecture.md#partage-entre-instances), homelab#461) |
| Lien secret | facultatif, jeton long ; mot de passe (6 caractères au moins) et date d'expiration facultatifs |
| Téléchargement | JPEG en pleine taille ; jamais les RAW ni les originaux ; refusé par défaut |
| Lieu exact | « masqué » : plus de coordonnées GPS, ni dans les réponses ni dans les fichiers servis (copie sans GPS ; une vidéo dont la position ne peut pas être retirée est refusée) |
| Nom des personnes | masqué par défaut, partages déjà créés compris : ni à l'écran, ni dans la recherche, ni dans les fichiers servis, qui ne gardent comme mots-clés que les autres tags de la photo (copie ; l'original n'est pas modifié). Ne masque pas un nom écrit dans un dossier, un nom de fichier, une description ou un tag de thème. Les visages et les groupes de GalWin ne sont jamais partagés |
| Expiration, actif | l'expiration prend effet à la fin du jour choisi, à l'heure locale du serveur (`TZ`) ; un partage expiré ou désactivé ne s'ouvre plus ; le propriétaire peut toujours le consulter (aperçu) |
| Révoquer | supprime le partage, ses accès, son lien et les ouvertures en cours, tout de suite |

- **Le périmètre est appliqué par le serveur**, à chaque requête : ce qui est hors du partage n'est ni listé, ni compté, ni
  suggéré, et répond `404` même en devinant un identifiant. Si un dossier ou un tag du partage disparaît de l'index, le
  périmètre se **réduit** ; il ne s'élargit jamais tout seul.
- **Le lien se retrouve** : « Afficher le lien » et « Copier », dans la liste des partages et dans le partage, le rendent
  sans le changer (`GET /api/shares/{id}/secret`, comme toute la gestion des partages ; masqué par défaut, homelab#520). Un lien créé
  avant cette fonction marche toujours mais ne peut pas être réaffiché : seule son empreinte est gardée (`410
  link_not_kept`), il faut un « Nouveau lien ». Le mot de passe d'un lien, lui, n'est jamais relisible ; « Nouveau lien »
  donne un lien sans mot de passe ni expiration.
- **Le jeton du lien** est gardé en clair dans la base de l'instance, **donc aussi dans ses sauvegardes** : qui lit une
  sauvegarde peut ouvrir les liens sans mot de passe encore valables. Il est effacé quand le lien est supprimé ou renouvelé et quand
  le partage est révoqué (pas des sauvegardes déjà faites, mais le lien n'y ouvre plus rien). Il n'apparaît ni dans la liste
  des partages, ni dans les journaux, ni dans l'audit : le lien est `/#/partage/<jeton>`, et la partie
  après `#` n'est jamais envoyée au serveur ; l'ouverture (`POST /api/shared/open`) le reçoit dans le corps et le compare
  par son empreinte. Un nouveau lien ou une suppression du lien ferme les ouvertures en cours. Les essais ratés sont limités par adresse.
- **Adresse du lien** : l'adresse publique de Galadriel, réglée dans la console (écran Réglages) ; sans elle, celle par
  laquelle on est venu sur le site, ou celle de la liaison dans GalWin (homelab#519).
- **Qui gère les partages** : le propriétaire, par sa session ou par le jeton de son PC GalWin (niveau `station` de
  `auth/policy.py`, homelab#519). Un lecteur ou un opérateur est toujours refusé. `GET /api/shares/choices` rend ce que l'on
  peut partager (dossiers et tags qui ont des photos, comptes de l'instance sans leur adresse).
- La consultation d'un partage (`/api/shared/{id}/…`) est la même que celle de la bibliothèque, **sans ses routes d'écriture**,
  sans albums ni favoris, limitée au périmètre du partage (`404` hors périmètre). Accès : propriétaire, compte nommé,
  ou cookie d'un lien secret encore valable, contrôlés à chaque requête.
- Audit (table `audit_event`) : création, modification, révocation, lien, et accès (au plus un par heure et par partage).

### Galerie du destinataire

Une consultation en lecture seule, limitée au partage, sans la navigation de l'application. Les adresses sont dans
[Interface](interface.md#galerie-de-partage).

- **Compte nommé** : « Partagés avec moi » dans le menu, quelle que soit son instance.
- **Lien secret** : aucun compte. L'adresse garde le jeton, un favori ou un rechargement rouvre le partage (mot de passe
  redemandé s'il y en a un) ; une ouverture expirée est renouvelée toute seule.
- **Dossiers** (arborescence, fil d'Ariane, sous-dossiers, mosaïque, tri, taille), **années** puis mois (y compris
  « mois inconnu » et « sans date ») et **recherche**. Ni tags à parcourir, ni albums, ni favoris.
- **Visionneuse** sans aucune modification : balayage ou flèches, **Télécharger** photo par photo si le partage
  l'autorise. Aucun chemin de fichier, RAW ni original ; lieu exact masqué si le partage le demande, noms des personnes masqués sauf s'il les montre.
- Le créateur du partage n'est jamais montré. Le propriétaire ouvre l'aperçu avec **Voir la galerie** (écran Partages).

## Console

La **console** « Gestion des instances » est une application à part (`app/console/`), sur son propre port (8010), réservée
au réseau local : **ne jamais la publier derrière le proxy inverse**. Elle crée les instances et leur propriétaire ; il n'y a
pas de compte intégré.

### Gestionnaires

Un **gestionnaire** se connecte à la console, jamais à une instance ; un compte d'instance ne se connecte jamais à la
console, même avec le même identifiant. Mots de passe, sessions et limitation des tentatives suivent les mêmes règles que
pour les comptes (ci-dessous), sans double authentification ni clé d'accès, avec un cookie distinct, `galadriel_console`. 
**Premier gestionnaire** : tant qu'il n'en existe aucun, la console affiche **Créer le gestionnaire** (identifiant, mot de
passe choisi directement), connecte le compte créé et ouvre le formulaire de la première instance. N'importe qui atteignant
le port 8010 peut remplir cet écran : le faire dès le premier démarrage, sur le réseau local. En ligne de commande, avec un
mot de passe temporaire affiché une seule fois (jamais écrit dans les journaux) :

```bash
docker compose exec console python -m app.console create-manager mathieu
```

### Écran des instances

![Console : les instances](./img/console-instances.webp)

| Action | Effet |
|---|---|
| **Nouvelle instance** | Nom, identifiant (proposé d'après le nom, **figé** ensuite : c'est le nom du dossier), propriétaire. Crée l'arborescence, la base et le compte propriétaire, puis l'invite par e-mail s'il a une adresse et que l'envoi est réglé ; sinon affiche son mot de passe temporaire une seule fois. Un refus ne laisse rien derrière lui |
| **Modifier** | Nom de l'instance, nom et adresse e-mail des propriétaires. Les identifiants (instance, compte) ne changent jamais. Changer l'adresse annule les liens déjà envoyés, et renvoie l'invitation d'un compte pas encore activé |
| **Envoyer un lien de connexion** | [Lien à usage unique par e-mail](#e-mails) à un propriétaire : il choisit un mot de passe et se trouve connecté. Il faut l'envoi des e-mails réglé et une adresse ; sinon, `reset-password` en ligne de commande. Les autres comptes sont l'affaire du propriétaire |
| **Réinitialiser la double authentification** | D'un propriétaire qui a perdu son téléphone ; son mot de passe suffit de nouveau. Pour les autres comptes, c'est le propriétaire |
| **Désactiver** / **Réactiver** | Sessions fermées, connexion refusée, partages injoignables, synchro du téléphone retirée. Les fichiers ne bougent pas |
| **Supprimer** | Instance désactivée seulement. Alerte si elle contient des photos, à confirmer en recopiant son identifiant. Comptes supprimés ; les dossiers sont **déplacés** dans `.deleted/<id>-<date>/` sous les dossiers des instances, des boîtes d'arrivée et des archives, jamais effacés (à vider à la main) |

La liste donne le propriétaire, le nombre de comptes et de photos, et l'occupation du disque, mesurée en tâche de fond et
gardée 10 minutes. **Le gestionnaire voit des tailles et des nombres, jamais les photos** ni un nom de fichier. Les actions
sont inscrites au **Journal** de la console (table `console_event`), sans aucun secret.

Une instance créée ici est servie aussitôt par Galadriel : son propriétaire se connecte sans redémarrage.

| Route (session de gestionnaire) | Rôle |
|---|---|
| `POST /api/auth/setup` (sans session) | `{"username", "name"?, "password"}` ; premier gestionnaire seulement, `409 setup_done` ensuite |
| `GET /api/instances` | Instances, propriétaires, nombres, occupation, espace du disque |
| `POST /api/instances` | `{"id", "name", "owner", "owner_name"?, "email"?}` ; renvoie le mot de passe temporaire du propriétaire, ou `null` s'il est invité par e-mail |
| `PATCH /api/instances/{id}` | `{"name"}` |
| `PATCH /api/instances/{id}` | `{"name"?, "disabled"?}` |
| `GET /api/instances/{id}/content` | `{"files"}` : fichiers d'images qu'une suppression mettrait de côté |
| `DELETE /api/instances/{id}` | `{"confirm": "<id>"}`, exigé s'il y a des photos ; instance désactivée seulement |
| `PATCH /api/instances/{id}/owners/{user_id}` | `{"name"?, "email"?}` ; `invited` : une nouvelle invitation est partie |
| `POST /api/instances/{id}/owners/{user_id}/send-link` | Lien par e-mail, ou nouvelle invitation |
| `POST /api/instances/{id}/owners/{user_id}/reset-2fa` | Retirer la double authentification d'un propriétaire |
| `GET /api/mails`, `POST /api/mails/test` | Réglages (sans le mot de passe) et 100 derniers e-mails ; e-mail de test au gestionnaire connecté |
| `PUT /api/account/email` | Adresse du gestionnaire : `{"email"}`, vide pour l'effacer |
| `GET /api/journal` | Les 200 derniers événements |

### Écran des e-mails

![Console : le compte d'envoi et les derniers e-mails](./img/console-emails.webp)

Montre les réglages de l'envoi, en lecture seule (ils sont dans [l'environnement de la
console](configuration.md#e-mails)), ce qui y manque, la panne en cours s'il y en a une, et les e-mails des 90 derniers
jours : type, destinataire, état et erreur, **jamais le contenu**. Chaque gestionnaire y donne son adresse, qui reçoit
l'**e-mail de test** et les alertes (échecs de sauvegarde, avec homelab#462).

### Ligne de commande

En secours, dans le conteneur ; `make` n'a que les mots de passe perdus :

| Commande | Cible make | Effet |
|---|---|---|
| `python -m app.console create-manager <identifiant> [--name …]` | — | Crée un gestionnaire et affiche son mot de passe temporaire |
| `python -m app.console reset-manager <identifiant>` | `make manager-reset MANAGER=…` | Nouveau mot de passe temporaire d'un gestionnaire ; ses sessions sont fermées |
| `python -m app.console create-instance <id> --owner <compte> [--name …] [--owner-name …] [--email …]` | — | Crée une instance et son propriétaire |
| `python -m app.console list` | — | Instances du registre et nombre de comptes |
| `python -m app.console reset-password <compte>` | `make account-reset ACCOUNT=…` | Nouveau mot de passe temporaire d'un compte d'instance, quel que soit son rôle ; ne retire pas sa double authentification |
| `python -m app.console reset-2fa <compte>` | — | Retire la double authentification et les clés d'accès d'un compte, quel que soit son rôle ; ses sessions sont fermées. N'a pas besoin de `GALADRIEL_TOTP_KEY` |

Le propriétaire crée ensuite les autres comptes depuis **Paramètres › Utilisateurs**. Les identifiants de compte et les
adresses e-mail sont uniques sur tout le serveur ; le numéro interne d'un compte supprimé n'est jamais réattribué (une
trace oubliée dans une base d'instance ne passe pas à un nouveau compte).

## E-mails

Si l'envoi est [réglé](configuration.md#e-mails) et que le compte a une adresse :

| E-mail | Quand | Effet |
|---|---|---|
| **Invitation** | création d'un compte avec une adresse | Le compte n'a pas de mot de passe et ne peut pas se connecter avant que la personne ait choisi le sien (lien valable **7 jours**) |
| **Nouveau mot de passe** | « Mot de passe oublié » sur la page de connexion, ou **Envoyer un lien de connexion** par le propriétaire | Lien valable **1 heure**. Le mot de passe actuel reste valable tant que le lien n'a pas servi ; ensuite toutes les sessions sont fermées |
| **Partage reçu** | un partage actif est ouvert à un compte activé | Une seule fois par personne et par partage ; le lien mène à la galerie, avec connexion |
| **Nouvelle connexion** | connexion depuis un navigateur que le compte n'a jamais utilisé, sauf la toute première | Donne la date, le navigateur et l'adresse IP |
| **Double authentification** activée, désactivée, réinitialisée | par la personne, ou par qui l'a réinitialisée | Pour qu'un changement non voulu se voie |
| **Clé d'accès** ajoutée, retirée | dans Mon compte | Donne le nom de la clé |
| **Mot de passe changé** | changement par la personne ou par un lien | Pas au remplacement d'un mot de passe temporaire |

- **Un lien ne sert qu'une fois.** Définir un mot de passe ou changer l'adresse du compte annule tous les liens en cours.
  Le jeton n'est jamais gardé (seulement son empreinte) et n'est dans aucun journal.
- **« Mot de passe oublié » répond toujours la même chose**, que l'adresse soit connue ou non. Trois demandes par adresse
  e-mail, puis une par heure ; au-delà de cinq demandes en 15 minutes, une adresse IP reçoit `429`. Une personne invitée
  qui n'a pas encore activé son compte reçoit une nouvelle invitation.
- Un navigateur est reconnu par le cookie `galadriel_browser` (400 jours), qui ne donne aucun droit. Effacer ses cookies ou
  utiliser une fenêtre privée déclenche donc une alerte.
- Un **gestionnaire** qui a perdu son mot de passe passe par la [ligne de commande](#ligne-de-commande), pas par un e-mail.

| Route (sans session) | Rôle |
|---|---|
| `POST /api/auth/forgot` | `{"email"}` ; toujours `{"ok": true}` |
| `POST /api/auth/link` | `{"token"}` : à qui est ce lien ; ne le consomme pas ; `403 invalid_link` s'il est expiré ou a servi |
| `POST /api/auth/link/password` | `{"token", "password"}` : définit le mot de passe, consomme le lien et connecte ; le [code](#double-authentification) reste demandé |

`POST /api/users/{id}/send-link` (propriétaire) envoie un lien ou une nouvelle invitation : `409 no_email` sans adresse,
`409 mail_disabled` si l'envoi n'est pas réglé.

## Mots de passe

Sans e-mail, créer un compte génère un mot de passe temporaire, affiché **une seule fois** avec un
bouton pour le copier ; le propriétaire le transmet. À la connexion avec ce mot de passe, l'utilisateur doit en choisir un
nouveau avant toute autre action. Une réinitialisation ne passe que par le lien par e-mail (secours sans e-mail :
`reset-password` en ligne de commande, qui ferme les sessions du compte).

Un mot de passe choisi par l'utilisateur doit :

- faire au moins **12 caractères** ;
- ne pas figurer dans la liste des mots de passe divulgués embarquée (environ 73 000 mots de passe tirés des listes
  publiques de [SecLists](https://github.com/danielmiessler/SecLists), licence MIT, comparés sans tenir compte de la
  casse) ;
- être différent de l'identifiant.

Ces règles ne s'appliquent qu'aux **nouveaux** mots de passe. Les mots de passe sont stockés en scrypt, jamais en clair.
Changer son mot de passe ferme ses autres sessions et oublie ses appareils de confiance.

Garde-fous : on ne peut ni supprimer son propre compte, ni supprimer ou rétrograder le dernier propriétaire. Changer le rôle
d'un compte le déconnecte. L'identifiant est toujours en minuscules (`Alice` et `alice` désignent le même compte).

## Double authentification

Facultative, dans **Mon compte** (homelab#419) : après le mot de passe, un code à six chiffres donné par une application
d'authentification (TOTP, RFC 6238). Il faut une clé sur le serveur, `GALADRIEL_TOTP_KEY`
([Configuration](configuration.md#double-authentification)) ; sans elle, rien n'est proposé. Elle n'existe ni pour les
gestionnaires de la console, ni dans le moteur local de GalWin.

- **Activer** : mot de passe redonné, QR code à lire, premier code vérifié. Les autres sessions du compte sont fermées.
- **Se connecter** : mot de passe, puis code. Un code ne sert qu'une fois. Entre les deux, la session en
  attente (10 minutes) n'ouvre rien d'autre que cette étape. Un lien reçu par e-mail ou un mot de passe réinitialisé
  **ne dispensent pas du code**. Un mot de passe temporaire est remplacé après le code.
- **Appareil de confiance** : proposé juste après un code. Le code n'y est plus demandé pendant 30 jours (1 à 90, réglé par le
  propriétaire dans Paramètres › Sécurité) ; le mot de passe, toujours. Une durée raccourcie vaut aussi pour les appareils déjà
  acceptés. Mon compte les montre et les retire ; tout changement de mot de passe les oublie tous.
- **Désactiver** : mot de passe redonné ; refusé si la photothèque la rend obligatoire. Les clés d'accès restent.
- **Obligatoire** : Paramètres › Sécurité, une fois que tous les comptes activés l'ont (l'écran nomme ceux qui manquent, `409
  two_factor_missing` avec leur liste) ; un invité qui n'a pas encore choisi son mot de passe ne bloque pas. Ensuite, un compte
  qui ne l'a pas l'active juste après son mot de passe, son lien ou sa clé d'accès, avant d'entrer.
- **Téléphone perdu** : il n'y a pas de codes de secours. Un propriétaire la réinitialise dans Paramètres › Utilisateurs (bouton
  sur la ligne d'un autre compte qui l'a activée) ; s'il est le seul propriétaire et que c'est son compte, la console (écran
  Instances, ou `reset-2fa`). Cela retire aussi appareils de confiance et clés d'accès, et ferme les sessions ; le mot de passe
  ne change pas. S'assurer que la demande vient bien de la personne.
- **PC GalWin** : relier un PC avec un compte qui a la double authentification demande un code de moins de 10 minutes
  ([GalWin](galwin.md#atelier-partagé)). Un PC déjà relié continue avec son jeton.
- **Journal de la photothèque** : connexions, échecs d'un compte connu, blocages, activation, désactivation, réinitialisation,
  appareils et clés ajoutés ou retirés. Jamais un code, un jeton, ni un identifiant inconnu.

Le secret est chiffré (AES-256-GCM) et lié à son compte.

| Route | Rôle |
|---|---|
| `POST /api/auth/login`, `/api/auth/link/password`, `/api/auth/passkey` | Rendent `step` : `full` (connecté, avec le compte), `totp` (code attendu) ou `enroll` (activation attendue) |
| `GET /api/auth/status` | `step` : l'étape en cours, pour reprendre après un rechargement |
| `POST /api/auth/totp` | `{"code"}` ; session en attente du code seulement |
| `POST /api/auth/enroll/setup`, `/enable` | Activation obligatoire ; session en attente de l'activation seulement |
| `POST /api/auth/trust` | Faire confiance à cet appareil ; `403 second_factor_required` si le code a plus de 10 minutes |
| `GET /api/account/security` | État, appareils de confiance |
| `POST /api/account/totp/setup`, `/enable`, `/disable` | Activer (`{"password"}` puis `{"code"}`), désactiver (`{"password"}`) |
| `DELETE /api/account/devices/{id}` | Retirer un appareil de confiance |

### Clé perdue

Galadriel **refuse de démarrer** si `GALADRIEL_TOTP_KEY` manque ou a changé alors que des comptes ont la double
authentification (ou qu'une photothèque l'impose) : il ne pourrait plus vérifier aucun code. Remettre la clé d'origine suffit.
Si elle est vraiment perdue :

1. dans la console, qui n'en a pas besoin, réinitialiser **chaque** compte qui l'avait :
   `docker compose exec console python -m app.console reset-2fa <compte>` ;
2. mettre une nouvelle clé dans `.env` (`openssl rand -hex 32`), puis `docker compose up -d` ;
3. chacun l'active de nouveau.

## Clés d'accès

Dans **Mon compte** (homelab#419), une clé d'accès (WebAuthn) permet de se connecter avec l'empreinte, le visage ou le code
d'un appareil, ou une clé USB, **sans identifiant, mot de passe ni code** : l'appareil vérifie la personne, elle vaut donc les
deux facteurs.

- Elles sont **liées à l'adresse publique** enregistrée dans la console, écran Réglages (la variable `GALADRIEL_PUBLIC_URL` de
  la console ne suffit pas), en `https` et avec un nom, pas une adresse IP (`http://localhost` accepté en
  développement). Elles ne sont proposées que si la page est ouverte à cette adresse. **Changer d'adresse rend inutilisables
  les clés déjà ajoutées.**
- Plusieurs clés par compte, chacune avec un nom ; mot de passe redemandé pour en ajouter une. Un e-mail et le journal gardent
  la trace de chaque ajout et retrait. Appareil perdu : retirer sa clé ici.
- Refusées si l'instance est désactivée ou si un mot de passe temporaire est à remplacer. Un nouveau mot de passe ne les
  retire pas ; la réinitialisation de la double authentification, si.
- Elles n'ont pas besoin de `GALADRIEL_TOTP_KEY`, ne remplacent pas l'application d'authentification là où la double
  authentification est obligatoire, et n'existent pas dans GalWin.

| Route | Rôle |
|---|---|
| `POST /api/auth/passkey/options`, puis `POST /api/auth/passkey` (sans session) | Défi à usage unique, valable 5 minutes, puis `{"credential"}` signé par l'appareil |
| `GET /api/account/passkeys`, `DELETE /api/account/passkeys/{id}` | Lister, retirer |
| `POST /api/account/passkeys/options`, puis `POST /api/account/passkeys` | Ajouter : `{"password"}`, puis `{"name", "credential"}` |

## Sessions

Cookie `galadriel_session`, `HttpOnly` et `SameSite=Strict` ; le serveur ne conserve que l'**empreinte** du jeton. Une
session se termine après **12 h** sans utilisation et dans tous les cas **7 jours** après la connexion. Une requête qui modifie quelque chose et que le navigateur dit venir d'un autre site est refusée.

Dans **Mon compte**, chacun voit ses sessions ouvertes (navigateur, adresse, dernière utilisation) et peut en fermer une.
Le sondage de l'état d'indexation par l'interface ne prolonge pas la session.

## Tentatives de connexion

Le serveur compte les **échecs** de connexion de trois façons :

| Compteur | Seuil | Effet |
|---|---|---|
| un compte depuis une adresse IP | 5 échecs | refus de 2 s, qui double à chaque nouvel échec (15 min au plus) |
| une adresse IP, tous comptes confondus | 20 échecs en 15 min | refus de 15 min pour cette adresse |
| un compte, toutes adresses confondues | 50 échecs en 1 h | ralentissement (2 s, doublé, 5 min au plus) |

Une fois le mot de passe donné, les essais de code, d'activation, et de mot de passe redemandé à une
personne connectée (changer de mot de passe, remplacer un PC, désactiver…) sont comptés par compte : 5 libres, puis un refus de
2 s qui double, 1 h au plus. Qui connaît le mot de passe peut donc retarder un moment les codes du vrai propriétaire, pas les
deviner ; un changement de mot de passe l'arrête.

Un refus répond `429` avec l'en-tête `Retry-After`. Le dernier compteur ne fait que ralentir : un tiers qui tape de faux mots
de passe ne peut pas bloquer durablement le compte d'un propriétaire. Une adresse IPv6 compte pour son préfixe `/64`. Les compteurs
sont en mémoire : **redémarrer l'application les remet à zéro**.

## Derrière un proxy inverse

| Variable | Rôle |
|---|---|
| `GALADRIEL_TRUST_PROXY` | Adresse **exacte** du proxy. Seul ce client peut dicter l'adresse (`X-Forwarded-For`) et le schéma (`X-Forwarded-Proto`) ; sans elle, ces en-têtes sont ignorés |
| `GALADRIEL_COOKIE_SECURE` | `true` force l'attribut `Secure` (la connexion ne marche alors qu'en https), `false` ne le pose jamais. Vide : selon la requête |
| `GALADRIEL_SESSION_IDLE_HOURS` | Fin d'une session sans utilisation (défaut 12) |
| `GALADRIEL_SESSION_DAYS` | Fin absolue d'une session (défaut 7) |

Exposer l'application hors du réseau local suppose https devant elle : sans cela, le mot de passe et le cookie circulent en
clair.

## Ce qui n'existe pas encore

Écran du journal d'audit, clés d'API par compte et double authentification des gestionnaires de la console.
