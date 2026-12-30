---
title: Atelier d'import
description: Atelier d'import - parcours en quatre étapes (lots, trier et grouper, retoucher, groupes et export), JSON par photo, plan des groupes, chemin et nom des groupes
sidebar_position: 6
---

# Atelier d'import

L'atelier est la zone de travail entre la boîte d'arrivée et la bibliothèque : on y trie et on y groupe les photos d'un lot
(sens, ordre, mise de côté), on les retouche une par une (recadrage, couleurs, tags), on complète les groupes, puis on
exécute le plan, qui exporte chaque groupe dans la bibliothèque.

```
inbox ──────analyse──────► ATELIER (images + JSON à côté) ──exécution du plan──► bibliothèque (JPEG + XMP) ─► index
                                                                    └───────────► archive (originaux, RAW, JSON)
```

**L'atelier est fait de fichiers, sans table en base** : un JSON à côté de chaque photo, un `plan.json` pour les
groupes. La base reste un index reconstructible de la bibliothèque.

:::info L'atelier n'existe plus que dans GalWin (homelab#509)
Le serveur est un visualiseur : il n'a ni atelier ni écran d'import, et ses routes `/api/atelier/*` ne sont pas montées
(404). Tout ce qui suit se fait dans le **moteur local de [GalWin](galwin.md)** (`GALADRIEL_ROLE=editor`), sur le PC
du propriétaire. Le serveur garde la réception des téléphones et le **transfert** de la boîte d'arrivée vers l'atelier
partagé avec le PC ([Atelier partagé](galwin.md#atelier-partagé)) ; l'export écrit dans la bibliothèque du PC, que la
[publication](galwin.md#publication) envoie au serveur. Une instance sans PC GalWin ne peut pas importer.
:::

## Arborescence

```
inbox/<id>/.atelier/            # dans la boîte d'arrivée, cachée : Syncthing la partage avec le PC GalWin (homelab#507)
  plan.json                     # les groupes, leurs options et l'ordre de leurs photos
  2026-11 - Pixel/              # un lot : photos de novembre 2026 du dossier « Pixel » de la boîte d'arrivée
    20261128_140512.jpg
    20261128_140512.dng         # RAW de même nom de base : même photo
    20261128_140512.json        # JSON de la photo
```

Une photo est identifiée par sa clé `<lot>/<nom de base>` (`2026-11 - Pixel/20261128_140512`). Les fichiers et
dossiers cachés (`.stfolder`, `.stversions`, fichiers temporaires) sont ignorés.

Les noms qui entrent dans l'atelier sont **portables sous Windows** (homelab#507) : un nom refusé (`:`, `?`, `*`, `"`,
`<`, `>`, `|`, espace ou point final, nom réservé comme `CON` ou `COM1`) est remplacé (`12:30.jpg` → `12_30.jpg`,
`CON.jpg` → `_CON.jpg`), et un nom qui ne diffère d'un autre que par la casse est un conflit : toute la photo prend
`(2)`. Avec un PC GalWin, le serveur ne fait plus l'analyse lui-même : voir [GalWin](galwin.md#atelier-partagé).

## Analyse de la boîte d'arrivée

L'écran Lots annonce le nombre de nouvelles photos de la boîte d'arrivée et, à part, les fichiers encore en cours de
réception. **Analyser** (homelab#481) traite d'un coup tous les dossiers : les fichiers prêts sont **déplacés** dans
l'atelier, la boîte d'arrivée reste une simple zone de dépôt.

**Un lot de l'atelier par mois de prise de vue** (homelab#480) : chaque photo va dans `atelier/<YYYY-MM> - <dossier>/`
(`<YYYY-MM>` seul pour les fichiers de la racine). Le mois vient de l'EXIF
(`DateTimeOriginal`, sinon `CreateDate`) lu sur le JPEG, sinon sur le RAW, sinon de la date de modification du fichier
(Syncthing la conserve). Tous les fichiers d'une photo (même nom de base) vont ensemble : le RAW suit son JPEG, même
s'il est daté d'un autre jour.

**RAW et JPEG dans deux dossiers** : pour un même compte (dossiers `<compte> - <partage>`), un RAW et un JPEG de même
nom de base forment une seule photo, rangée dans le lot du JPEG. Arrivés l'un après l'autre, le second rejoint le
premier là où il est (un JPEG tardif va donc dans le lot du RAW). Un RAW sans JPEG reste dans le lot de son dossier.

Ainsi un dossier de téléphone permanent ne retombe pas toujours dans le même lot.

**Dossiers à toute profondeur** : chaque dossier de la boîte d'arrivée qui contient des fichiers est analysé, quelle que soit
sa profondeur, et nommé par son chemin avec ` › ` (` - ` reste réservé aux dossiers `<compte> - <partage>` des
téléphones). Un dossier qui ne contient que d'autres dossiers n'est pas un lot ; vidé par l'analyse, il est supprimé
avec ses parents vides (jamais la racine).

**Date tirée du chemin**, pour les dossiers rangés à la main (`<année>/<événement>/`) :

| Chemin dans la boîte d'arrivée | Lot de l'atelier | Groupe proposé | Photo sans EXIF de date |
|---|---|---|---|
| `2019/Noël/` | `2019 › Noël` | 2019, « Noël » (année seulement si aucune photo n'a d'EXIF de date) | datée de 2019 |
| `2025/2025-02-16 - Tableaux/` | `2025-02-16 - Tableaux` | 2025-02-16, « Tableaux », même si les photos ont un EXIF de date | datée du 16 février 2025 |
| `2025/2025-xx-xx - Bricolage/` | `2025-xx-xx - Bricolage` | 2025, « Bricolage » | datée de 2025 |
| `2019/` | `2019` | 2019, sans nom | datée de 2019 |

Un tel dossier donne **un seul lot**, sans découpe par mois, même si ses photos sont prises sur plusieurs mois. Un dossier
d'année a quatre chiffres (1800 à l'an prochain) ; un dernier dossier nommé comme un groupe (`AAAA-MM-JJ - Nom`, `xx`
pour un mois ou un jour inconnu, voir [Chemin et nom d'un groupe](#chemin-et-nom-dun-groupe)) donne sa date et son nom ;
une date impossible (`2019-02-30`) n'en garde que le nom. Le groupe proposé est celui de départ d'un **nouveau** lot,
s'il n'a encore ni date ni nom ; tout reste modifiable à l'étape Trier et grouper. Les dossiers des téléphones et les
dossiers sans date gardent un lot par mois de prise de vue.

| Fichier | À l'ouverture |
|---|---|
| Image prête (JPG, PNG, TIFF, WebP, DNG et autres RAW) | Déplacée ; un RAW et un JPEG de même nom de base forment une seule photo |
| Modifiée depuis moins de 30 s, temporaire Syncthing (`.syncthing.*.tmp`), image illisible ou tronquée | **Laissée** dans la boîte d'arrivée, reprise à l'analyse suivante |
| Vidéo (MP4, MOV, AVI…) | Déplacée à sa date ; du même nom qu'une photo, elle la suit (photo animée). Incomplète (MP4, MOV, 3GP) : laissée, reprise plus tard |
| Non pris en charge (`.txt`, HEIC…) | Déplacé avec le lot et signalé |
| `.json` | Laissé (nom réservé aux JSON des photos) et signalé |
| Dossier vide, fichier caché | Laissé ; les dossiers vides sont signalés (`subfolders`) |

- **Lot du mois déjà présent dans l'atelier** : il reste ouvert jusqu'à l'export, les fichiers **s'y ajoutent**. Un
  RAW arrivé après son JPEG rejoint donc sa photo. Les **nouvelles photos** arrivent « à vérifier » et **s'insèrent à
  leur date** sans retrier le lot : chacune juste avant la première photo du lot datée après elle (EXIF, sinon date du
  fichier), à la fin s'il n'y en a pas ; l'ordre réglé à la main est gardé. Si un nom de fichier existe déjà, toute la photo change de
  nom de base : `b.jpg` + `b.dng` → `b (2).jpg` + `b (2).dng`. Rien n'est jamais écrasé.
- **Déplacement** fichier par fichier : lien dur puis suppression sur un même système de fichiers, sinon copie,
  `fsync`, contrôle de la taille, puis suppression (cas de deux montages Docker distincts). Une copie qui échoue laisse
  l'original en place. Le dossier du lot est supprimé une fois vide.
- **Lisibilité** vérifiée à l'analyse seulement : JPEG décodé en taille réduite (tout le flux est lu), RAW TIFF
  (DNG, NEF, CR2, ARW) dont toutes les données référencées sont présentes dans le fichier.
- **Syncthing** : le dossier doit être en « Envoi seul » sur le téléphone et « Réception seule » sur le serveur, sinon
  déplacer les fichiers hors de la boîte d'arrivée les supprimerait du téléphone.
- **En tâche de fond, avec sa progression** (homelab#475) : vérification des images, lecture des dates de prise de vue,
  déplacement, place des nouvelles photos dans l'ordre de leur lot, puis préparation des **miniatures**, qui défilent à
  l'écran à mesure qu'elles sont prêtes. Les lots apparaissent, avec le compte rendu, dès la fin du déplacement.
  L'avancement est en mémoire, propre à l'instance : il se retrouve en revenant sur l'écran Lots (30 min après la fin),
  et un redémarrage ne perd rien. Une seule analyse à la fois.

**Téléphone ou numérisation** : rien n'est demandé à l'analyse ; le choix se fait groupe par groupe, au début de la
retouche (voir [Écrans](#écrans), options avant retouche).

API :

| Route | Rôle |
|---|---|
| `GET /api/atelier/inbox` | Dossiers de la boîte d'arrivée : `id`, `name` (`null` = racine), `photos`, `files`, `pending` (nom, raison), `unsupported`, `subfolders` |
| `POST /api/atelier/inbox/analyze` | Lance l'analyse : `202` et la tâche (ci-dessous) ; `409` rien à analyser ou analyse déjà en cours |
| `GET /api/atelier/jobs` | Analyses en cours et récentes : `id`, `lot`, `name`, `phase` (`waiting`, `check`, `move`, `dates`, `thumbs`, `done`, `error`), `done` / `total` de l'étape, `result` (compte rendu : `lots`, un par mois, `[{lot, merged, moved, photos}]`, puis `moved`, `photos`, `renamed`, et ce qui reste, `pending`…), `atelier_lot` (le mois le plus récent), `atelier_lots` (tous), `error`, `recent` (dernières vignettes prêtes), `failed` (vignettes impossibles), `running` |

## Lots et photos (API)

Les lots et les photos sont désignés par une empreinte (`id`) de leur nom et de leur clé `<lot>/<nom de base>`,
jamais par un chemin fourni par le client.

| Route | Rôle |
|---|---|
| `GET /api/atelier/lots` | Lots de l'atelier, le dernier arrivé d'abord, photos dans l'ordre choisi à l'étape Trier : `total`, `checked`, `discarded`, `todo`, `grouped` (dans un autre groupe que celui de départ), `next` (rang de la première photo à valider), `errors` (JSON illisibles), `cover` (4 photos), `origins` (`mobile`, `inbox`) ; `plan_error` si `plan.json` est illisible |
| `GET /api/atelier/lots/{id}` | Le lot, ses photos dans leur ordre (fichiers, réglages du JSON, groupe, `error`) et ses `groups` : celui de départ d'abord, puis par ordre de création (mêmes champs que `GET …/plan`) |
| `PATCH /api/atelier/photos/{id}` | Modifie les champs envoyés du JSON (les autres restent tels quels) : `422` valeur invalide, `409` JSON ou `plan.json` illisible (jamais écrasés) |
| `POST /api/atelier/photos/discard` | Met des photos de côté d'un coup (`ids`), en une seule écriture du plan ; `409` si un JSON est illisible, sans rien modifier |
| `GET /api/atelier/photos/{id}/thumb` | Vignette WebP 320 px (aperçu intégré pour un RAW seul) |
| `GET /api/atelier/photos/{id}/image` | Aperçu JPEG 2000 px **dans le repère de l'original** (orientation EXIF appliquée, sans rotation) ; `X-Galadriel-Source` : `image`, `raw`, `raw-jxl` ou `preview` (RAW non développé). `?wb=&exposure=` : réglages RAW à essayer à la place de ceux du JSON |
| `GET /api/atelier/photos/{id}/video` | Fichier de la vidéo, par morceaux ; `404` pour une photo |
| `GET /api/atelier/photos/{id}/exif` | Toutes les données EXIF, en lecture seule : `file` (fichier lu), `sections` (champs utiles mis en forme) et `others` (le reste, par groupe exiftool) ; `422` fichier illisible, `503` exiftool absent |
| `POST /api/atelier/photos/{id}/detect?mode=` | Bords détectés, coins dans le repère de l'original ; `null` si rien de convaincant |
| `GET /api/atelier/tags` | Tags utilisés dans l'atelier, avec leur nombre de photos |
| `PUT /api/atelier/lots/{id}/order` | Ordre des photos du lot (`ids` : exactement toutes ses photos) ; `409` liste incomplète |
| `GET /api/atelier/plan` | `waiting` (identifiants des photos en zone d'attente) et groupes : `name` (provisoire sans label), `label`, `start` (groupe de départ d'un lot), `date` et `date_origin` (`group` saisie, `photo` ou `exif` héritée), `options`, `started` (retouche commencée), `path` (`null` sans nom ou sans date), `blocked` (ce qui empêche l'export), photos |
| `POST /api/atelier/groups` | Crée un groupe, tout est facultatif : `label`, `date`, `place`, `geo`, `tags`, `options`, `photos` (identifiants), `keep` |
| `PATCH /api/atelier/groups/{id}` | Modifie les champs envoyés ; `date` ou `label` à `null` : date héritée, nom provisoire ; `409` si l'EXIF ou le cadre changent après le début de la retouche |
| `POST /api/atelier/groups/{id}/start` | Commence la retouche : `options` (obligatoire), `preset` (`phone` ou `scans`, proposé ensuite aux autres groupes du lot), et `label`, `date`, `place`, `geo`, `tags` s'ils changent |
| `POST /api/atelier/groups/{id}/check` | Valide d'un coup ses photos à vérifier : `updated`, `failed` ; `409` si ses options restent à choisir |
| `POST /api/atelier/groups/{id}/merge` | Réunit des groupes validés (`groups`) dans celui-ci ; `keep` comme pour un déplacement ; `409` si l'un d'eux n'est pas validé |
| `POST /api/atelier/groups/{id}/reset` | Annule la retouche (voir [Écrans](#écrans)) ; un groupe par lot s'il en réunit plusieurs |
| `DELETE /api/atelier/groups/{id}` | Ses photos reviennent au groupe de départ de leur lot ; `409` pour un groupe de départ |
| `POST /api/atelier/groups/{id}/photos` | Ajoute des photos (`ids`), retirées de leur groupe, ou reprises si elles étaient mises de côté ; `keep` (vrai par défaut) : elles gardent les valeurs de l'ancien. `…/photos/remove` les renvoie au groupe de départ, `PUT …/order` règle leur ordre, repris dans celui du lot |
| `POST /api/atelier/waiting` | Sort des photos (`ids`) de leurs groupes vers la zone d'attente ; toutes ou aucune, `409` si un groupe n'est pas validé. On les repose avec `POST …/groups` ou `…/groups/{id}/photos` ; la photo porte `waiting` (`group`, `name` : le groupe quitté) |

- **Écarter** une photo la retire de son groupe ; la reprendre (`state: todo`) la remet au groupe de départ de son lot, l'ajouter à un groupe la reprend dans celui-ci. Une date ou un lieu égal à celui du groupe n'est pas répété dans le JSON.
- Vignettes et aperçus sont générés à la demande et gardés dans `instances/<id>/state/atelier-previews/` (régénérés quand
  la source change) ; ce cache peut être supprimé.

## Écrans

**Atelier**, dans le [menu](interface.md#menu). Le parcours se fait en quatre étapes, rappelées en haut de chaque écran :

```
1 Lots ─► 2 Trier et grouper ─► 3 Retoucher ─► 4 Groupes (et export)
```

![Étape 1, les lots](./img/atelier-lots.webp)

**1. Lots** (`#/atelier`) : en haut, la boîte d'arrivée (nombre de nouvelles photos, fichiers en cours de réception,
bouton **Analyser**, progression, puis compte rendu) ; dessous, les lots de l'atelier, un par mois et par dossier, avec
leur avancement (validées, mises de côté). **Traiter le lot** reprend là où on s'est arrêté : Trier et grouper si aucune
photo n'est encore validée, sinon Retoucher, au choix du groupe. Un lot entièrement validé propose à la place **Revoir**
(Trier et grouper) et **Groupes**. Tout est enregistré au fil de l'eau : revenir aux lots laisse le lot en l'état, on le
reprend plus tard.

**Archiver** un lot sans intérêt : tant qu'aucune de ses photos n'est validée, le bouton **Archiver** envoie tout le lot
(originaux, RAW et JSON) dans `archive/<lot>/<exécution>/`, sans l'exporter, après confirmation. Les photos quittent leurs groupes
et le lot disparaît de l'atelier. L'interface ne permet pas d'annuler : les fichiers se récupèrent à la main dans
l'archive.

![Étape 2, trier et grouper](./img/atelier-trier.webp)

**2. Trier et grouper** (`#/atelier/lot/<id>`, homelab#486) : le lot **groupe par groupe**. Le groupe affiché est à gauche,
en mosaïque ; la zone **Nouveau groupe**, les autres groupes du lot et les photos **mises de côté** restent visibles à
droite.

- **Clic** : sélectionner ou désélectionner une photo ; **Maj + clic** : une plage. **Clic droit** : un quart de tour vers
  la droite, pour cette photo seulement.
- **Glisser** une photo, ou toute la sélection en partant d'une de ses photos : sur **Nouveau groupe** (« Groupe N »), sur un
  autre groupe du lot (à la fin), sur **Mises de côté**, ou à une autre place dans le groupe. La sélection a aussi des
  boutons en bas de l'écran : Nouveau groupe, Déplacer vers…, Mettre de côté.
- Cliquer un groupe à droite l'affiche. Un groupe vidé où rien n'a été saisi disparaît.
- **Nommer** un groupe : le champ s'ouvre dans sa carte dès qu'il est créé, puis par le crayon de la carte ou le bouton
  **Nommer** / **Renommer** de l'en-tête. Entrée ou un clic ailleurs enregistre, Échap annule ; un nom vide rend le nom
  provisoire. C'est facultatif : le nom se donne aussi au début de la retouche et à l'étape Groupes.
- **Mises de côté** : cliquer une photo la reprend dans le groupe affiché ; on peut aussi la glisser dans un groupe. Les
  photos mises de côté ne sont pas exportées ; elles partent à l'archive à l'exécution du plan.
- **Loupe** : agrandir (← → pour naviguer, R / Maj+R pour tourner, X pour mettre de côté, Échap pour fermer), avec aussi
  **⇆** / **⇅** pour retourner la photo (miroir horizontal / vertical).
- **Retoucher ce groupe** ouvre l'étape suivante. L'ordre des groupes est repris dans celui du lot.
- **Retouche commencée** (options choisies et une photo validée, homelab#487) : le groupe reste visible, mais ne se
  modifie plus ici ; **Continuer la retouche** y retourne, **Annuler la retouche…** le rend modifiable. Une photo mise de
  côté qu'on reprend alors va au groupe de départ du lot, ou dans un nouveau groupe.
- Les groupes sont **propres au lot** : un groupe qui contient aussi des photos d'autres lots est montré, mais ne se
  modifie pas ici ; annuler sa retouche en fait un groupe par lot.
- Taille des vignettes réglable (gardée dans le navigateur) ; chaque changement est enregistré aussitôt. Tant que les
  miniatures d'un lot qu'on vient d'ouvrir se préparent, leur barre de progression s'affiche en haut.

| Raccourci | Action, sur la sélection ou sur la photo qui a le focus |
|---|---|
| ← → | Tourner à gauche / à droite |
| Alt+← → | Déplacer d'une place |
| X, Suppr | Mettre de côté |
| Espace, Maj+Espace | Sélectionner la photo, une plage |
| Entrée | Agrandir la photo |
| Ctrl+A, Échap | Sélectionner tout le groupe, rien |

![Étape 3, retoucher](./img/atelier-retoucher.webp)

**3. Retoucher** (`#/atelier/retoucher/<id>`) : on choisit d'abord le **groupe** à retoucher, puis on le traite photo par
photo, dans son ordre (`#/atelier/retoucher/<id>/<groupe>?n=<rang>`). **Valider, suivante** rend la photo **vérifiée** :
seules les vérifiées s'exportent.

![Options d'un groupe, avant la retouche](./img/atelier-options.webp)

**Options avant retouche** (homelab#487) : une boîte de dialogue s'ouvre au début de la retouche d'un groupe. Tout y est
facultatif et vaut pour toutes ses photos.

| | Téléphone | Numérisation |
|---|---|---|
| EXIF d'origine | conservé | effacé |
| Cadre | fixe, image entière | fixe, au format reconnu (3:2, 4:3…) |
| Détection des bords | non | oui |

- **Préréglage proposé** : le dernier choisi dans le lot, sinon Téléphone. Chaque option se règle ensuite à part : EXIF,
  cadre **Fixe** (proportion conservée) ou **Dynamique** (quatre coins libres), format, détection, nom, date, lieu, tags.
- **Date** : celle de la première photo est montrée, sans être enregistrée. Une date saisie n'est écrite dans les photos
  que si on coche **Écrire cette date dans les photos** ; EXIF effacé, elle l'est toujours.
- **GPS du lieu** : seulement s'il manque, ou à la place de celui des photos ; EXIF effacé, il est toujours écrit.
- Une valeur saisie ici passe avant celle qu'une photo avait gardée d'un ancien groupe. Les photos déjà validées gardent
  leur option EXIF et leurs valeurs.
- Tant qu'aucune photo n'est validée, la boîte se rouvre avec les options choisies, et le groupe reste modifiable dans
  Trier et grouper.
- **Cadre de départ** de chaque photo, selon ces options (homelab#488) :

| | Sans détection | Avec détection |
|---|---|---|
| **Fixe**, sans format choisi | image entière | format reconnu, dans les bords détectés |
| **Fixe**, 3:2 par exemple | 3:2 centré | 3:2 dans les bords détectés |
| **Dynamique** | image entière, coins libres | coins sur les bords détectés |

**Annuler la retouche…** renvoie le groupe à l'étape Trier et grouper, après confirmation ; les options seront
redemandées.

| Conservé | Effacé |
|---|---|
| rotations, miroirs et cadres | validations |
| tags du groupe et des photos | nom du groupe |
| descriptions | dates, lieux et GPS, du groupe et des photos |
| ordre et mises de côté | options EXIF et recadrage |

**Disposition** (la même que l'éditeur de photo de la bibliothèque, [maquette 13](interface.md#visionneuse)) : à gauche une
barre d'outils (quarts de tour, demi-tour, miroirs, cadre, détection des bords, noir et blanc), l'image, les
raccourcis et la bande de vignettes ; à droite le fichier, les propriétés, les tags et le développement du RAW, avec
**Mettre de côté**, **Valider** et **Tags de la précédente** toujours visibles en bas.

- **Propriétés** (homelab#488) : date, lieu, GPS et description **tels qu'ils seront exportés**, en lecture, avec leur
  origine : **EXIF**, **Groupe**, **Ancien groupe** ou **Photo**. **Modifier** les change pour cette photo seulement
  (date à l'année, au mois ou au jour ; latitude et longitude, reprises du lieu choisi dans GeoNames ou saisies). Seul ce
  qui a changé devient propre à la photo : corriger le lieu garde la date et l'heure de l'EXIF. **Valeurs héritées** retire la
  date et le lieu propres à la photo. Une saisie en cours est enregistrée en changeant de photo ; si elle est invalide, on
  reste sur la photo.
- **Données EXIF** (homelab#489) : le bouton **(i)**, à côté du nom du fichier, ou la touche **I**, ouvre toutes les données EXIF en
  lecture seule, gardées ou non à l'export : prise de vue, appareil, position et fichier, puis **Toutes les autres données**,
  repliées, avec les libellés français d'exiftool (traduction partielle). Avec un RAW et un JPEG, ce sont celles du
  JPEG, que l'export recopie. Le dossier, les droits et les dates d'accès du fichier sur le serveur ne sont pas montrés.
- **Cadre** : toujours ajustable photo par photo, en partant de celui des options : **Origine** (la proportion du fichier
  lui-même, homelab#478 ; puis 3:2, 4:3, 1:1, 16:9), ou **Dynamique** (4 coins déplaçables à la
  souris, au doigt ou au clavier ; flèches, Maj : pas plus grand). Cadre fixe : glisser pour le déplacer, un coin pour
  le redimensionner depuis le coin opposé, **molette** pour l'agrandir ou le réduire autour de son centre, sans
  déformation. **Maj + molette** fait tourner le cadre (fixe ou libre) autour de son centre, 0,5° par cran, pour
  redresser une photo prise de travers : il rétrécit au besoin pour rester dans l'image, et l'export le remet droit.
  L'inclinaison est affichée, avec **Redresser** pour revenir à 0°. La proportion suit le sens de la photo (3:2 devient 2:3 en portrait) ; **Pivoter le cadre** passe en
  portrait ou en paysage.
- **Chaque photo a son propre cadre** : rien n'est repris de la précédente (homelab#488). Avec la détection, les bords sont
  cherchés sur **chaque** photo, d'avance pour la suivante, et le cadre fixe s'y place avec une marge de 4 % pour ne pas
  mordre sur le fond ou la bordure du tirage ; **Valider** attend que le cadre soit posé. Une photo validée ou déjà
  recadrée n'est jamais recalculée. **Détecter** relance la détection à la demande, **Image entière** annule le recadrage.
  Les coins restent dans le repère de l'original : tourner l'image ne les change pas. Pour des numérisations, le noir et
  blanc de la photo précédente est repris.
- **Image** : noir et blanc, **quarts de tour** et demi-tour, miroir horizontal (gauche ↔ droite) et vertical
  (haut ↔ bas), pour un négatif ou une diapositive scannés à l'envers. Appliqués à l'affichage, rendus à l'exécution
  du plan.
- **Tags** : une seule zone, avec la saisie d'un nouveau tag (et sa catégorie) puis tous les tags
  connus rangés par catégorie (Thème, Personne, Lieu) ; un clic ajoute ou retire un tag ; chaque catégorie se replie
  (elle ne montre alors que les tags appliqués). Un tag créé sur une photo est proposé aussitôt sur les suivantes, en tête
  de sa catégorie. Les tags du groupe sont affichés grisés. **Tags de la précédente** les ajoute à ceux de la photo.
- **Personnes** (GalWin) : visages encadrés avec le nom proposé, à changer ou ignorer d'un clic, voir
  [Personnes](personnes.md#dans-latelier).
- **Peut-être déjà dans la bibliothèque** (GalWin) : la photo ressemblante, à comparer d'un clic, voir [Doublons](doublons.md).
- **Mettre de côté** reste possible ; quand toutes les photos du groupe sont validées : **Groupes du lot →**, puis
  **Groupes →** quand tous le sont.
- **Photo mise de côté** : elle reste à sa place dans la bande de vignettes, **grisée** ; ‹ ›, Entrée et **Valider,
  suivante** la sautent, et elle ne compte pas dans « Photo X sur N ». Un clic l'affiche grisée, sans réglage possible :
  **Reprendre cette photo** (ou Entrée) la remet « à vérifier » à sa place dans ce groupe, à valider ensuite comme les
  autres. Le groupe quitté est retenu dans `plan.json` (`aside`) dès que ses options sont choisies ; à l'étape Trier,
  une photo reprise retourne au groupe de départ de son lot.
- **Valider tout le groupe** (sur la carte du groupe et en haut de l'écran de retouche) valide d'un coup les photos restantes, pour celles qu'on ne retouche pas : une photo jamais
  recadrée reste entière.
- Enregistrement au fil de l'eau dans le JSON de la photo (400 ms après la dernière modification, et avant de changer
  de photo).

| Raccourci | Action |
|---|---|
| Entrée | Valider, suivante |
| X | Mettre de côté |
| ← → | Photo précédente / suivante (sans valider) |
| B | Noir et blanc |
| T | Saisir un tag |
| P | Tags de la précédente |
| Maj+Entrée | Tags de la précédente, puis valider, suivante |

Les raccourcis sont ignorés pendant une saisie (Échap quitte le champ).

![Étape 4, les groupes validés](./img/atelier-groupes.webp)

**4. Groupes** (`#/atelier/groupes`, homelab#490) : les **groupes validés** de tous les lots, c'est-à-dire ceux dont toutes les
photos sont validées ; les autres sont comptés, avec un lien pour les reprendre. Chaque carte montre le nom, la date, le
lieu, les tags, l'EXIF conservé ou effacé, et les photos ; un point bleu marque celles qui ont leurs propres valeurs.
**À compléter** rappelle le nom ou l'année qui manque pour exporter.

- **Modifier** un groupe : nom, date, lieu, tags. Ce qui change vaut pour toutes ses photos, y compris celles venues d'un autre
  groupe, **sauf ce qui a été saisi à la main sur l'une d'elles**. EXIF conservé : **Écrire cette date dans les photos** et
  **Remplacer le GPS** se règlent aussi ici ; sinon, la date ne sert qu'au dossier et le lieu complète ce qui manque.
- **EXIF et cadre** ne changent plus : il faut **annuler la retouche**. Un groupe qui réunit plusieurs lots est alors séparé,
  un groupe par lot, pour redevenir modifiable dans Trier et grouper.
- **Fusionner** : cocher des groupes, choisir celui qui reste. Il garde son nom, sa date, son lieu, ses tags et ses options ; les
  photos des autres viennent à la suite, chacune avec son option EXIF.
- **Glisser** une photo, ou toute la sélection en partant d'une de ses photos (homelab#491) : sur un autre groupe (à la fin), sur
  **Nouveau groupe** ou sur la **zone d'attente**. La sélection (Maj + clic : une plage), dans un ou plusieurs groupes, a aussi des
  boutons : Nouveau groupe, Déplacer vers…, Sortir du groupe.
- **Zone d'attente** (homelab#491), en bas de l'écran : des photos sorties de leur groupe, à reposer dans un autre ou dans un nouveau.
  Chaque miniature rappelle le groupe quitté. Elles restent là tant qu'on ne les repose pas, même après avoir fermé la page, et
  **ne sont ni exportées ni archivées** ; leur lot reste dans l'atelier. N'y vont que des photos de groupes validés, qui ne se
  reposent que dans un groupe validé. Passer par là ne change rien : la photo arrive comme par un déplacement direct, et
  reposée dans le groupe quitté, elle est comme avant (à la fin du groupe).
- Un groupe nommé qu'on a vidé reste affiché : on peut y glisser des photos, ou le supprimer.
- Les cartes sont rangées par date, puis par nom, à l'ouverture de l'écran. Elles ne changent plus de place ensuite : un groupe
  créé s'ajoute à la fin, ouvert pour être nommé, et un groupe renommé ou redaté reste où il est.
- Pour une fusion ou un déplacement, les photos **gardent leurs propriétés** (date, lieu, tags de leur groupe), ou **prennent celles
  du groupe** d'arrivée : le choix est dans la zone d'attente. Dans un nouveau groupe, elles les gardent toujours. Échap
  désélectionne.
- **Ordre** (`#/atelier/groupe/<id>`) : l'ordre des photos du groupe, par glisser-déposer ou Alt+← →, qui donne les numéros des
  fichiers ; aperçu de la photo choisie et lien pour la retoucher.

**Lieu et coordonnées GPS** : le champ Lieu propose, dès qu'on clique dedans et même s'il est rempli, les **lieux déjà
nommés**, une ligne par nom : les derniers choisis avec des coordonnées (gardés dans `instances/<id>/state/places.json`), puis
ceux des groupes de l'atelier et de la bibliothèque, les plus fréquents d'abord. À la frappe, il garde ceux qui répondent (sans
casse ni accents, mots dans n'importe quel ordre), puis ajoute les lieux **GeoNames** hors ligne (« Neuville-de-Poitou — Vienne », « London — England, United
Kingdom »). Choisir une suggestion donne les coordonnées, marquées **GPS** dans le champ, écrites dans le fichier à
l'export (`GPSLatitude` / `GPSLongitude`, relues comme le reste) et dans l'index. Un texte libre (« Chez Mamie ») reste
possible : un lieu sans coordonnées, sans GPS. Modifier le texte après un choix retire les coordonnées, sauf si le point vient de la
[carte](interface.md#choisir-une-position-sur-la-carte), ouverte par le bouton à côté du champ. Le GPS du
téléphone n'est jamais repris pour un scan : c'est le lieu du scan. Les lieux GeoNames se
téléchargent une fois, depuis ce champ (voir [Lieux GeoNames](#lieux-geonames)).

![Exporter : les dossiers qui seront créés](./img/atelier-exporter.webp)

**Exporter** se lance depuis Groupes : les groupes cochés, sinon tous. Une boîte de dialogue montre pour chacun le dossier, les numéros
des fichiers et l'EXIF. Un groupe sans nom, sans année, ou qui vise le même dossier qu'un autre reste dans l'atelier : la
raison est affichée, avec un bouton pour le compléter. Les photos en zone d'attente sont rappelées : elles restent aussi. Les mises de côté des lots qui n'ont plus rien à valider partent à
l'archive avec l'export ; s'il ne reste qu'elles, le bouton les archive.

L'exécution produit les JPEG dans `library/<YYYY>/<YYYY-MM-DD - Label>/`, garde ou
efface l'EXIF d'origine selon l'option de chaque photo, écrit puis relit les métadonnées saisies, met à jour l'index et les miniatures sans rescan, et déplace les originaux
(RAW compris) et JSON vers `archive/<lot>/<AAAA-MM-JJ HHhMMmSS>/`, un dossier par exécution. Le suivi montre les fichiers réussis, les échecs et les
avertissements. Une photo en échec reste dans l'atelier avec son original. Les exports ne remplacent jamais un
fichier existant ; la numérotation continue après le plus grand rang du dossier. Une date héritée est inscrite dans le
groupe au début de son export : les photos qui restent dans l'atelier garderont le même dossier.

Chaque JPEG exporté porte dans son XMP une référence à son original : son chemin dans l'archive et son empreinte
(homelab#521, voir [Photo et original](galwin.md#photo-et-original)).

## Groupes

On **groupe avant de retoucher** (homelab#485) : toute photo de l'atelier est dans un groupe, mise de côté, ou en
[zone d'attente](#écrans) le temps de changer de groupe.

- **Groupe de départ** : chaque lot en a un, avec les photos qui ne sont dans aucun autre. Il porte le nom du lot en
  attendant, suit l'ordre choisi à l'étape Trier et disparaît une fois vide. Les photos qui arrivent ensuite s'y
  insèrent à leur date ; si une de ses photos est déjà validée, elles forment un nouveau groupe. Une photo retirée d'un
  groupe y revient. Nommé, il devient un groupe comme les autres.
- **Nom et date facultatifs** : sans nom, « Groupe N » (numéro propre au lot). Sans date saisie, celle de la **première
  photo** : sa date propre, sinon son EXIF ; elle suit l'ordre du groupe. Rien si l'EXIF doit être effacé : celui d'un
  scan donne le jour de la numérisation. Un groupe vidé où rien n'a été saisi disparaît.
- **Options de retouche**, portées par le groupe : EXIF gardé ou effacé, écriture de la date et du GPS, cadre, détection.
  Choisies au début de la retouche (voir [Écrans](#écrans)), elles sont nécessaires à l'export. L'option EXIF **reste
  attachée à chaque photo** qui change de groupe : un scan mis dans un groupe de photos du téléphone perd toujours son EXIF.

**D'où vient une valeur** (date, lieu et coordonnées, tags) :

1. ce qui est saisi **sur la photo** ;
2. ce qu'elle a **gardé du groupe quitté** (`inherited`), figé au moment où elle en sort ;
3. les valeurs **de son groupe**, lues en direct ;
4. l'**EXIF**, s'il est gardé. La date et le GPS de l'EXIF passent avant ceux d'un groupe, sauf si ses options demandent
   de les remplacer (`write_date`, `gps: replace`) ; le groupe complète alors seulement ce qui manque.

Une photo du téléphone qui rejoint un autre groupe **garde la date et le GPS de son EXIF**, même si ce groupe écrit les siens
(des numérisations, par exemple) : il ne fait que compléter. Dans un groupe à EXIF conservé, « Prendre celles du groupe » ou
une modification ultérieure de la date ou du lieu lèvent cette protection. Modifier une valeur du groupe remplace aussi
celle qu'une photo avait gardée de l'ancien (les tags gardés passent sur la photo).

**Verrou de la retouche** (homelab#490), vérifié par le serveur (`409`) : dès que la retouche d'un groupe a commencé, son EXIF et
son cadre sont figés, et il ne se supprime plus. Ses photos ne partent pas, et d'autres n'y entrent pas, tant qu'elles ne
sont pas toutes validées ; ensuite, il n'échange des photos qu'avec d'autres groupes validés, ou la zone d'attente. Mettre une photo de côté
reste possible.

## Photos du téléphone

Les options d'un groupe disent si ses photos sont des numérisations ou des photos prises avec le téléphone (voir
[Écrans](#écrans), options avant retouche). Il n'y a plus de profil de lot (homelab#487).

| | Scans | Photos du téléphone |
|---|---|---|
| EXIF d'origine | **effacé** (`-all=`), seules les métadonnées saisies sont écrites | **gardé** (appareil, date et heure, GPS, réglages) ; tags, description et lieu saisis s'y ajoutent |
| Date écrite | celle du groupe (précision tirée des `xx`) | celle de la prise de vue (EXIF) ; celle du groupe seulement si la photo n'en a pas ; une date propre à la photo prime |
| GPS écrit | celui du lieu du groupe ou de la photo | **celui de la photo** s'il existe ; sinon celui du lieu du groupe |
| Ordre du lot | par date à l'ouverture (EXIF, sinon date du fichier), puis celui des groupes, réglé à l'étape Trier et grouper | **par date de prise de vue** à l'ouverture ; « Ordre par date » (écran Lots) le refait (sans date EXIF : à la fin, par nom) |
| Recadrage (préréglage) | bords détectés, cadre placé dedans | **photo entière**, cadre **Origine** : pas de détection ; on le réduit et le déplace sans le déformer |
| Date et lieu à l'étape Retoucher | ceux du groupe | ceux de l'**EXIF** (prise de vue, GPS), avec l'appareil et les dimensions ; dans les deux cas, **Modifier** ouvre la saisie |
| Fichier exporté | image rendue (JPEG qualité 95) | JPEG ni recadré ni en noir et blanc : **copié tel quel, sans ré-encodage** ; sinon image rendue, EXIF d'origine recopié |

- **Rotation et miroir sans perte** : sur une photo copiée, le sens corrigé est écrit dans l'**orientation EXIF** (en tenant
  compte de celle de la prise de vue), les pixels ne changent pas. Une photo recadrée, en noir et blanc, ou tirée d'un RAW est
  rendue : son EXIF est recopié avec l'orientation remise à 1 (la taille d'origine, devenue fausse, n'est pas recopiée).
- **EXIF en lecture seule** (homelab#477) : Retoucher montre la prise de vue et le GPS gardés, marqués **EXIF**. Une date
  ou un lieu saisi avec **Modifier** les **remplace à l'export** (un lieu sans coordonnées garde le GPS de la photo) ;
  **Valeurs héritées** les rétablit.
- **Repères de jour** (homelab#476) : dans le bandeau de Retoucher, ils marquent le changement de jour.
- **Récapitulatif d'export** : chaque groupe dit combien de photos gardent leur EXIF et combien sont copiées sans ré-encodage.
- Sont inchangés : le nom des fichiers exportés (`<groupe> - 001.jpg`, comme pour les scans), les formats pris en charge
  (**HEIC ne l'est pas** : il reste signalé à l'ouverture et part avec le lot), l'archivage des originaux.

## Vidéos

Une vidéo suit le parcours des photos (`video: true`), mais son fichier est **gardé tel quel** : pas de recadrage, de rotation, de noir
et blanc ni de copie (`422`, `409`), et aucun visage cherché. Elle se lit dans l'aperçu du lot, la mosaïque, Retoucher et l'ordre d'un groupe.

À l'export, elle est **déplacée** dans la bibliothèque sous le nom et le numéro de son groupe, avec son extension
(`<groupe> - 012.mp4`) : l'original y est en un seul exemplaire, seul son JSON part à l'archive. Date, lieu, tags et description
sont écrits dans un XMP annexe. Mise de côté, elle part à l'archive comme une photo. « EXIF effacé » n'enlève rien au fichier de
la vidéo. Plus de détails : [bibliotheque.md](bibliotheque.md#vidéos).

| Route | Rôle |
|---|---|
| `POST /api/atelier/lots/{id}/sort-by-date` | remet le lot dans l'ordre de prise de vue |
| photos | `kind` (`phone` : EXIF gardé, `scans` : effacé) ; `taken` (date et heure EXIF), `gps`, et `exif` (`lat`, `lon`, `camera`, `width`, `height`) si l'EXIF est gardé |

## Développer un RAW

Quand la photo a un RAW et que c'est lui qui sert (RAW seul, ou **RAW** choisi à côté d'un JPEG de même nom), l'écran
Retoucher propose, sous **Fichier et développement** :

| Réglage | Valeurs | Effet |
|---|---|---|
| `wb` : balance des blancs | `camera` (d'origine : celle de la prise de vue), `auto` (moyenne grise), `daylight` (lumière du jour, sans correction) | couleur dominante |
| `exposure` : exposition | -3 à +3 EV, par pas de 0,25 | +1 EV double la lumière ; appliquée en lumière linéaire, les hautes lumières écrêtent |

Les réglages sont gardés dans le JSON de la photo (`raw`, les valeurs d'origine ne sont pas écrites), l'aperçu les suit
au fil du curseur (ils passent dans l'adresse de l'aperçu, sans attendre l'enregistrement) et **l'export développe le
RAW avec eux** : seul le JPEG rendu va à la bibliothèque, le RAW part intact à l'archive. Sans effet sur un JPEG ; sans
effet non plus quand seul l'aperçu intégré du RAW est lisible. Les aperçus développés avec d'autres réglages sont des
fichiers de cache distincts.

**Aperçu rapide** : pendant qu'on retouche une photo, les deux suivantes de la liste se chargent en arrière-plan, pour
enchaîner sans attendre le développement d'un RAW (une à deux secondes).

## JSON d'une photo

```json
{
  "version": 1,
  "state": "checked",
  "corners": [[0.08, 0.11], [0.93, 0.09], [0.94, 0.9], [0.07, 0.92]],
  "crop_ratio": null,
  "rotate": 90,
  "flip": false,
  "detect_mode": "paper",
  "bw": true,
  "source": null,
  "raw": {},
  "tags": [{"category": "person", "name": "Paul"}, {"category": "theme", "name": "plage"}],
  "description": "Sur la jetée",
  "date": {"year": 1987, "month": 7, "day": 14},
  "place": null
}
```

| Champ | Contenu |
|---|---|
| `version` | Version du format (1) |
| `state` | `todo` (à vérifier), `checked` (vérifiée), `discarded` (écartée) |
| `corners` | Coins normalisés (0..1) dans le repère de l'original, HG HD BD BG ; `null` = image entière |
| `crop_ratio` | `null` = coins libres ; proportion verrouillée parmi `orig` (celle du fichier), `1:1`, `4:3`, `3:2`, `16:9` |
| `rotate` | 0, 90, 180 ou 270, appliquée après le recadrage |
| `flip` | Miroir horizontal, appliqué après la rotation ; le miroir vertical est enregistré comme miroir + 180° |
| `detect_mode` | Détection des bords : `auto`, `paper` (tirage), `slide` (diapositive) |
| `bw` | Rendu en noir et blanc |
| `source` | `jpeg`, `raw`, ou `null` = automatique (le JPEG s'il y en a un, sinon le RAW) |
| `raw` | Développement du RAW (voir [Développer un RAW](#développer-un-raw)) : `wb`, `exposure` ; vide = réglages d'origine |
| `tags` | Catégorie `person`, `place` ou `theme`, et nom |
| `description` | Texte libre |
| `date`, `place` | **Seulement s'ils diffèrent de ceux du groupe** ; sinon `null`, la photo reprend ceux du groupe |
| `exif` | `keep` ou `erase` : option attachée à la photo, seulement si elle diffère de celle de son groupe |
| `inherited` | Valeurs gardées du groupe quitté : `group` (son identifiant), `date`, `write_date`, `place`, `geo`, `gps`, `tags` ; effacé quand la photo y revient |

`exif` et `inherited` sont absents du fichier tant qu'ils ne servent pas.

- **JSON absent** : la photo est à vérifier, avec les réglages par défaut.
- **JSON illisible** (syntaxe, champ inconnu, valeur hors limites, version non prise en charge) : signalé, **jamais
  écrasé** ; il faut le corriger ou le supprimer à la main.
- **Écriture atomique** : fichier temporaire caché dans le même dossier, `fsync`, puis renommage. Une écriture
  interrompue laisse l'ancien fichier intact.

## plan.json

```json
{
  "version": 2,
  "groups": [
    {
      "id": "3f9a1c0b2d4e",
      "start": null,
      "number": 1,
      "date": {"year": 1987, "month": 7, "day": null},
      "label": "Vacances",
      "options": {"exif": "erase", "write_date": true, "gps": "replace", "crop": "fixed", "ratio": null, "detect": true},
      "place": "Carnac",
      "geo": {"lat": 47.58, "lon": -3.08, "id": 3028960, "label": "Carnac — Morbihan"},
      "tags": [{"category": "person", "name": "Paul"}, {"category": "theme", "name": "vacances"}],
      "photos": ["2026-11 - Pixel/20261128_140512", "2026-11 - Pixel/20261128_140530"]
    }
  ],
  "waiting": [],
  "aside": [{"photo": "2026-11 - Pixel/20261128_140601", "group": "3f9a1c0b2d4e"}],
  "lots": {
    "2026-11 - Pixel": ["20261128_140530", "20261128_140512", "20261128_140601"]
  },
  "presets": {"2026-11 - Pixel": "scans"},
  "arrived": {"2026-11 - Pixel": "2026-11-28T15:02:11Z"},
  "origins": {"2026-11 - Pixel": ["mobile"]}
}
```

| Champ d'un groupe | Contenu |
|---|---|
| `start` | Nom du lot dont c'est le groupe de départ ; `null` pour les autres |
| `number` | Numéro du nom provisoire « Groupe N » |
| `date`, `label` | `null` tant que rien n'est saisi ; une date héritée n'est pas écrite |
| `options` | `null` tant qu'elles n'ont pas été choisies : le groupe n'est pas exporté |
| `options.exif` | `keep` ou `erase` |
| `options.write_date` | EXIF gardé : la date du groupe remplace celle des photos (sinon, seulement si elle manque) |
| `options.gps` | EXIF gardé : `missing` (le lieu du groupe complète le GPS) ou `replace` |
| `options.crop`, `ratio`, `detect` | Cadre `fixed` ou `free`, proportion (`null` : format reconnu ou image entière), détection des bords |
| `place`, `geo`, `tags` | Valent pour toutes les photos du groupe ; `geo` jamais sans lieu |
| `photos` | Dans l'ordre d'export |

Règles vérifiées à chaque lecture et écriture : une photo appartient à un groupe au plus, deux groupes nommés et datés ne
visent pas le même dossier (sans tenir compte de la casse, ni des groupes vides), identifiants uniques. Si le conflit vient d'une date
héritée, il est signalé à l'export.

`waiting` est la zone d'attente (homelab#491) : pour chaque photo, sa clé (`photo`) et une copie du groupe quitté, sans ses
photos (`source`), d'où viennent ses valeurs tant qu'on ne l'a pas reposée. Son JSON ne change qu'à ce moment-là. Une photo qui n'est
plus validée (JSON modifié à la main) retourne au groupe de départ de son lot. Une version de
Galadriel antérieure à ce champ ne sait pas lire ce `plan.json`.

`aside` : photos mises de côté pendant la retouche (options du groupe choisies), avec le groupe quitté (`group`) :
l'écran Retoucher les montre grisées à leur place (`GET /api/atelier/groups/{id}?aside=true`), et une photo reprise y
revient au rang que lui donne l'ordre de son lot. L'entrée est oubliée quand la photo est reprise, ou quand le groupe est
exporté ou disparaît. Une version de Galadriel antérieure à ce champ ne sait pas lire ce `plan.json`.

`lots` garde l'ordre des photos de chaque lot (noms de base), que suit l'étape Retoucher. Régler l'ordre d'un groupe y
échange les places de ses photos, sans déplacer les autres. Les photos qui n'y figurent pas
(arrivées ensuite) viennent après, par nom. Une photo exportée ou archivée en est retirée, comme le lot quand il quitte
l'atelier. `presets` : dernier préréglage choisi dans le lot (`scans` ou `phone`).

`arrived` : dernière arrivée de photos dans chaque lot (analyse, ou réception depuis le serveur). L'écran Lots montre en
haut le dernier lot arrivé ; un lot sans cette date y est placé selon son fichier le plus récent. Une version de Galadriel
antérieure à ce champ ne sait pas lire ce `plan.json`.

`origins` : d'où viennent les photos de chaque lot, que l'écran Lots montre par une icône : `mobile` (reçues du serveur par
Syncthing), `inbox` (boîte d'arrivée du PC), ou les deux. Un lot arrivé avant ce champ n'en a pas. Une version de
Galadriel antérieure à ce champ ne sait pas lire ce `plan.json`.

Consulter l'atelier n'écrit rien : les groupes de départ sont inscrits à l'analyse ou à la première modification.

**Plan de version 1** (avant homelab#485) : repris sans perte à la lecture (groupes, ordre, profils des lots), puis copié
dans `plan.v1.json` avant d'être réécrit. Le profil d'un lot donne les options de ses groupes ; elles restent à choisir
pour les photos encore au groupe de départ et pour un groupe à cheval sur des lots de profils différents.
Pour revenir à une version antérieure de Galadriel, remettre cette copie à la
place de `plan.json` ; les groupes faits depuis sont perdus, et les JSON de photo où figurent `exif` ou `inherited` sont
signalés illisibles tant qu'on n'en retire pas ces deux champs.

## Chemin et nom d'un groupe

Un groupe devient un dossier de la bibliothèque, calculé à partir de sa date (saisie ou héritée) et de son nom (`label`) :

| Date connue | Dossier | Fichiers exportés |
|---|---|---|
| au jour | `1987/1987-07-14 - Vacances` | `1987-07-14 - Vacances - 001.jpg` |
| au mois | `1987/1987-07-xx - Vacances` | `1987-07-xx - Vacances - 001.jpg` |
| à l'année | `1987/1987-xx-xx - Vacances` | `1987-xx-xx - Vacances - 001.jpg` |

- Le **nom et l'année sont obligatoires à l'export** ; mois et jour inconnus s'écrivent `xx`, et la précision de la date s'en déduit.
- Le label est nettoyé (espaces) et ne peut contenir ni `/`, ni `\`, ni caractère interdit sous Windows, ni finir par
  un point ; le chemin passe par `safe_group`.
- Le rang des fichiers a 3 chiffres (4 au-delà de 999 photos).

## Répertoires

`inbox/<id>/.atelier/` (atelier) et `archives/<id>/` (originaux, RAW et JSON après export, jamais
modifiés) : voir [Configuration](configuration.md#répertoires).

## Lieux GeoNames

Les coordonnées des lieux viennent de [GeoNames](https://www.geonames.org/) (licence CC BY 4.0), importé **hors ligne**
dans l'index : rien ne sort du homelab à la saisie, seuls les fichiers publics de GeoNames sont téléchargés à l'import.

**Dans GalWin**, une fois par PC : tant que les lieux manquent, la liste du champ Lieu propose **Télécharger les lieux** (24 Mo,
France et villes du monde). L'import se fait en tâche de fond, puis les suggestions apparaissent. En cas d'échec, la
raison s'affiche avec **Réessayer**.

**Le serveur n'en a pas besoin** : la recherche de lieux fait partie de l'atelier et de l'édition des photos, que le serveur
visualiseur n'a pas. Les photos publiées portent déjà leurs coordonnées.

**Depuis le dépôt**, avec le choix des pays :

```bash
make geonames-import                     # France (lieux habités) + villes du monde de plus de 500 habitants
make geonames-import COUNTRIES=FR,BE     # autres pays complets
make geonames-import REFRESH=1           # retélécharge les fichiers (mise à jour)
```

| Fichier | Contenu gardé |
|---|---|
| `<PAYS>.zip` (`FR.zip`, 7 Mo) | Lieux habités (classe P : villes, villages, hameaux) |
| `cities500.zip` (13 Mo) | Villes du monde de plus de 500 habitants (ou chefs-lieux), pour les voyages |
| `admin2Codes.txt`, `admin1CodesASCII.txt`, `countryInfo.txt` | Département, région, pays : pour distinguer les homonymes |

Le PC doit pouvoir joindre `download.geonames.org` ; aucun redémarrage n'est nécessaire.

Les fichiers restent en cache à côté de la base (`%LOCALAPPDATA%\GalWin\data\shared\geonames` pour GalWin) ; l'import remplace les tables `geoplace` et `geoname`
(environ 300 000 lieux, une dizaine de secondes). `make db-rebuild` les réimporte depuis ce cache, avec les mêmes pays. Recherche par le début d'un nom, sans accents ni casse ; les variantes
de nom (« Londres ») ne sont gardées que pour les villes de plus de 100 000 habitants. Ordre : nom exact, grandes villes,
France, puis les plus peuplés. Vérification en ligne de commande : `cd server && .venv/bin/python -m app.geo search Neuville`.

| Route | Rôle |
|---|---|
| `GET /api/atelier/places?q=&limit=` | Lieux déjà nommés (`geo` nul sans position, `count` photos), puis `limit` lieux GeoNames (`q` vide : les déjà nommés) ; `available` faux tant que GeoNames n'est pas importé ; `importing` et `error` : où en est l'import |
| `POST /api/atelier/places/import` | Télécharge et importe les lieux GeoNames en tâche de fond (`202`) |

