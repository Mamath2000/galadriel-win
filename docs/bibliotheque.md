---
title: Bibliothèque et scan
description: Indexation de la bibliothèque - parcours, règle de date, tags, rescan incrémental, miniatures
sidebar_position: 4
---

# Bibliothèque et scan

Le scanner parcourt la bibliothèque d'une instance (`instances/<id>/library/`) et alimente
l'[index](base-de-donnees.md). Il **ne modifie jamais les fichiers** : il lit les métadonnées (exiftool) et prépare des
miniatures à côté, dans `instances/<id>/state/`.

```bash
make scan            # incrémental ; THUMBS=0 pour ne pas préparer les miniatures
```

Depuis l'interface ou un script : `POST /api/library/scan` lance un scan en tâche de fond (`409` si un scan est déjà en
cours), `GET /api/library/scan` donne la progression (`running`, `waiting` quand il attend son tour, `stats`, `error`). Le scan ne se lance pas tout seul
au démarrage. Le lancer est réservé au propriétaire et au PC GalWin (niveau `station`), qui le demande après chaque
[publication](galwin.md#publication). Dans GalWin, il est suivi du calcul des empreintes, voir [Doublons](doublons.md).

:::info Serveur visualiseur (homelab#509)
Le serveur ne modifie pas la bibliothèque : il la reçoit de GalWin, qui la publie par Syncthing, et l'indexe. Les
sections [Écriture dans les fichiers](#écriture-dans-les-fichiers) à [Historique, annulation et
corbeille](#historique-annulation-et-corbeille) décrivent le **moteur local de GalWin** (`GALADRIEL_ROLE=editor`) :
sur le serveur, ces routes n'existent pas (404) et l'interface ne les propose pas.
:::

## Fichiers indexés

- Images JPG, PNG, TIFF, WebP et RAW (DNG, CR2, CR3, NEF, ARW, ORF, RW2), dans toute l'arborescence.
- **Paire RAW + JPEG** du même nom dans le même dossier (`x.jpg` et `x.dng`) : **une seule photo**, le JPEG est
  affiché et le RAW est noté comme fichier d'origine.
- **XMP annexe** (`x.xmp` ou `x.dng.xmp`) : son XMP remplace celui du fichier. C'est là que vont les tags et les dates
  des RAW, qu'on ne modifie pas.
- **Vidéos** (`app/video.py` : MP4, MOV, M4V, 3GP, AVI, MKV, WebM, MTS…) : voir [Vidéos](#vidéos).
- Ignorés : dossiers et fichiers cachés (`.stfolder`, `.stversions`…), `@eaDir` (Synology), `#recycle`, corbeilles.

## Vidéos

Le fichier d'une vidéo n'est **jamais modifié ni converti** ; aucun outil de plus à installer (OpenCV lit l'image, exiftool les
métadonnées).

- **Photo animée** : une vidéo du même nom qu'une photo du dossier (`IMG_1.MOV` et `IMG_1.HEIC`) en est l'accompagnement ; elle ne
  forme pas une photo à part et la suit dans ses déplacements.
- **Miniature** : l'image à une seconde, sinon la première, sinon une image neutre.
- **Informations** : date, lieu, position, tags et description saisis vont dans le **XMP annexe** (`x.xmp`). Rotation et miroir sont
  refusés (`422`).
- **Lecture** : `GET …/photos/{uid}/video`, par morceaux (`Range`). L'appareil doit connaître le format : HEVC, AVI ou 3GP ne se
  lisent pas partout. Sinon l'image reste, avec un message et le téléchargement s'il est permis.
- **Partage au lieu masqué** : la vidéo est servie telle quelle si elle ne porte pas de position, sinon en copie sans métadonnées (sans
  ré-encodage), gardée dans `state/library-previews/` ; elle occupe donc sa taille une seconde fois sur le serveur. Si la position ne peut
  pas être retirée (exiftool n'écrit pas l'AVI), la vidéo est refusée (`409`) et son image reste visible.
- Les visages et les doublons ne sont pas cherchés dans les vidéos.

## Date de prise de vue

Chaque photo reçoit une date, sa **précision** (année, mois, jour, heure) et sa **source** (`exif`, `path`, `unknown`).
Dans l'ordre :

| # | Source | Retenue quand |
|---|---|---|
| 1 | XMP `photoshop:DateCreated` (`1970`, `1970:07`, `1970:07:14`…) | toujours : c'est la date saisie à l'export, avec sa précision |
| 2 | EXIF `DateTimeOriginal` (ou `CreateDate`) | elle concorde avec l'année du dossier à un an près, ou le chemin n'a pas d'année |
| 3 | Nom de dossier : `1977/`, `1977 - Noël/`, `1977-07 - Vacances/` | le dossier le plus profond qui porte une année (et éventuellement un mois) |
| 4 | Nom de fichier : `IMG_20050714_153012`, `2005-07-14 …` | rien d'autre |
| 5 | — | date inconnue : photo dans la file « sans date » |

La règle 2 distingue deux cas qui se ressemblent :

- **vraie photo numérique** rangée dans `2005 - Noël/` et datée du 1er janvier 2006 par l'appareil : l'EXIF est gardé
  (précision à la seconde) ;
- **photo papier scannée au téléphone** et rangée dans `1967/` : son EXIF est la date du scan (2026). Le dossier
  l'emporte (`1967`, précision année, source `path`) et **le GPS est ignoré** (c'est le lieu du scan).

Les fichiers produits par l'ancien export portent une date partielle complétée en `AAAA:01:01 12:00:00` (année seule)
ou `AAAA:MM:01 12:00:00` (mois seul) : ces motifs sont relus avec leur précision. L'export écrit désormais aussi la date
XMP partielle, qui ne laisse plus de place au doute.

## Tags, description, lieu

| Donnée | Lue dans |
|---|---|
| Tags | `XMP:HierarchicalSubject` : `Personnes\|Paul` → personne, `Lieux\|Bretagne` → lieu, autre → thème ; `XMP:Subject` et `IPTC:Keywords` → thème |
| Description | `XMP:Description`, sinon `EXIF:ImageDescription`, sinon `IPTC:Caption-Abstract` (les textes d'appareil comme « OLYMPUS DIGITAL CAMERA » sont ignorés) |
| Lieu | `XMP:Location`, sinon « ville, pays » |
| GPS | EXIF, seulement si la date EXIF est celle de la prise de vue (voir ci-dessus) |
| Dimensions | taille affichée, orientation EXIF appliquée |

Les fichiers sont la référence : à chaque relecture, les tags de la photo sont remplacés par ceux du fichier.

## Rescan incrémental

- Un fichier n'est relu que si sa taille, sa date de modification, celle de son XMP annexe ou son RAW associé ont
  changé ; une miniature manquante est refaite.
- Les écritures sont validées par lots de 500 : un **premier scan interrompu reprend** là où il s'était arrêté.
- Les photos disparues sont retirées de l'index seulement si le parcours est allé au bout. Les dossiers devenus vides et
  les tags qui ne servent plus à aucune photo ni à aucun album sont retirés aussi.
- **Rien ne disparaît sans trace** : dans GalWin, une photo que le scan ne trouve plus va dans la
  [corbeille](#corbeille) : sa fiche et sa miniature, le fichier ayant été supprimé hors de GalWin. Sur le serveur, ce qui
  disparaît a été supprimé par une publication ; il est dans la corbeille de Syncthing.
- **Renommée ou déplacée hors de GalWin** : une photo disparue et une photo ajoutée de même taille, même date et même
  extension sont la même. Elle est comptée « renommée », et ne va pas dans la corbeille.
- **Illisible n'est pas disparu** : les photos d'un dossier ou d'un fichier présent mais illisible (droits, coupure
  réseau, verrou) restent dans l'index, et le scan le compte dans ses erreurs.
- **Garde-fou** : si la bibliothèque paraît vide alors que l'index ne l'est pas (montage absent), rien n'est retiré et
  le scan se termine en erreur.

### Rapport de scan

**Rapport de scan** (à côté de « Mettre à jour l'index ») montre ce que le dernier scan a trouvé, avec les miniatures :
photos disparues, ajoutées, modifiées, renommées, dossiers renommés, et ses erreurs. Il est gardé dans
`state/scan-report.json`, 2 000 photos au plus par liste. Un scan qui n'a rien trouvé n'efface pas ce qu'avait trouvé
celui d'avant : le rapport donne les deux dates.

## Identité des dossiers et favoris

Chaque dossier de la bibliothèque peut porter un fichier caché, `.galadriel.json` (homelab#509) :

```json
{"id": "<identifiant stable du dossier, 32 caractères hexadécimaux>", "favorites": ["a.jpg", "b.jpg"]}
```

- **Écrit par le moteur local de GalWin seulement**, atomiquement, d'après sa base : pour tous les dossiers avant une
  publication, à chaque favori posé ou retiré, et après chaque opération sur les fichiers (et son annulation) pour les
  dossiers qui en ont déjà un. Les favoris se posent dans GalWin ; le serveur les lit.
- **Lu par le scan**, partout : un dossier dont l'identité est connue de l'index mais qui a changé de chemin est
  **renommé sur place** (le dossier et ses photos gardent leurs lignes : partages, favoris et tags tiennent ; les
  miniatures suivent). Les favoris de l'index suivent ensuite le fichier, pour les dossiers qui en ont un : en base, ils
  ne sont qu'un index reconstructible.
- **Incohérence** (fichier illisible, même identité dans deux dossiers, favori sans photo) : ignorée et signalée dans
  les erreurs du scan ou le journal, jamais bloquante ; l'élément concerné est perdu.

:::note Déplacement de fichiers hors de GalWin
Un dossier déplacé dans l'Explorateur garde son `.galadriel.json` et donc ses partages. Une photo déplacée ou renommée
hors de GalWin est vue comme une suppression suivie d'un ajout : elle perd ses favoris et ses tags propres à la base
(ceux du XMP restent).
:::

## API de consultation

| Route | Contenu |
|---|---|
| `GET /api/library/summary` | Total, photos sans date, favoris, première et dernière année, albums |
| `GET /api/library/years` | Par année : nombre, répartition sur les 12 mois (frise), photos datées de l'année seulement, 4 photos de couverture |
| `GET /api/library/map?zoom=&bbox=&year=` | [Carte](interface.md#carte) : photos de la vue (`bbox` : sud,ouest,nord,est) regroupées par zone selon le zoom, années qui ont des photos localisées ; absente des partages |
| `GET /api/library/map/folders?bbox=&year=` | Dossiers qui contiennent les photos d'une zone de la carte, avec leur nombre ; absente des partages |
| `GET /api/library/years/{année}` | Les 12 mois (nombre, 3 photos de couverture) et le « mois inconnu » (photos datées de l'année seulement) ; filtres `place`, `imprecise`, `favorites` |
| `GET /api/library/photos` | Photos dans l'ordre chronologique, sans date à la fin. Filtres `year`, `month` (`0` = mois inconnu), `undated`, `folder` (sous-dossiers compris), `tag`, `album`, `favorites`, `place` (lieu ou GPS), `imprecise` (date à l'année ou au mois), `bbox` (zone de la carte, refusé dans un partage) ; tri `sort=date` (défaut) ou `sort=name` (chemin) ; chaque photo porte son dossier (`folder_id`, `folder`) ; pagination par curseur opaque (`next`), `limit` ≤ 500 |
| `GET /api/library/folders` | Tous les dossiers : nombre de photos directes (`count`), sous-dossiers compris (`total`), nombre de sous-dossiers ; `?parent=` pour un seul niveau |
| `GET /api/library/folders/{id}` | Un dossier : fil d'Ariane, sous-dossiers (total, 4 photos de couverture), tags de ses photos avec leur nombre, première et dernière date (sous-dossiers compris) |
| `PATCH /api/library/photos/{uid}` | Modifie `date`, `place`, `description` (champ absent : inchangé ; `null` : effacé), écrits dans le fichier ; rend le détail à jour |
| `PUT` / `DELETE /api/library/photos/{uid}/favorite` | Pose / retire le favori (base seulement) |
| `POST /api/library/tags/apply` | Ajoute (`add`) et retire (`remove`) des tags `{name, category}` sur des photos (`uids`) ou tout un dossier (`folder`, sous-dossiers compris), 5 000 photos au plus ; `409` pendant un scan |
| `GET /api/library/albums` | Albums (règle, nombre de photos, 3 photos, années, dossiers) ; `?sort=name\|count\|recent` |
| `GET /api/library/albums/{id}` | Un album |
| `POST /api/library/albums/preview` | Ce que donnerait une règle `{match, tags, year_from, year_to}` : nombre, 8 photos, années, dossiers |
| `POST /api/library/albums`, `PUT` / `DELETE /api/library/albums/{id}` | Créer (`{name, match, tags, year_from, year_to}`), modifier, supprimer ; `409` si le nom est pris. Base seulement |
| `GET /api/library/tags` | Tags avec leur nombre de photos ; `?category=theme\|place\|person` |
| `GET /api/library/search?q=` | Recherche (voir ci-dessous), paginée comme `photos` ; la première page porte des suggestions (années, dossiers, tags) |
| `GET /api/library/photos/{uid}` | Détail : fichier, dossier, RAW associé, dimensions, date (précision, source), description, lieu, GPS, tags, favori, albums dont la photo fait partie |
| `GET /api/library/photos/{uid}/thumb/{320\|1280}` | Miniature WebP |
| `GET /api/library/photos/{uid}/image` | Image complète : le fichier lui-même (JPEG, PNG, WebP), sinon un JPEG de 2560 px développé une fois et gardé dans `state/library-previews/` (RAW, TIFF) |
| `GET /api/library/photos/{uid}/video` | Fichier de la vidéo, par morceaux (`Range`) ; `404` pour une photo |
| `GET /api/library/photos/{uid}/original` | Téléchargement du fichier d'origine ; `?raw=true` pour le RAW associé |
| `POST` / `GET /api/library/scan` | Lancer un scan, suivre sa progression |
| `GET /api/library/scan/report` | Ce que le dernier scan a trouvé, photo par photo (propriétaire) |
| `GET /api/library/trash`, `GET /api/library/trash/{op}/{uid}/thumb/{320\|1280}` | Contenu de la corbeille et ses miniatures (GalWin) |
| `POST /api/library/trash/empty` | Supprime pour de bon les entrées données (`{ids}`) ; propriétaire seulement |

Miniatures, images et originaux : gardés par le navigateur, revalidés par `ETag` à chaque affichage (`no-cache`, 304), car
l'adresse d'une photo suit son nom de fichier : après un changement d'ordre, elle sert une autre photo. Les photos de couverture
sont choisies dans l'ordre de leur identifiant (un hash) : un échantillon étalé et stable d'un appel à l'autre.

## Recherche

La requête est lue ainsi :

| Dans la requête | Compris comme |
|---|---|
| `1977` | année |
| `1970s`, `70s`, `années 70`, `années 1970` | décennie |
| `juillet` (les douze mois en français) | mois |
| tout autre mot (hors `de`, `la`, `et`…) | doit apparaître dans le texte de la photo : noms des dossiers du chemin, nom du fichier, description, lieu, tags |

Tous les critères se cumulent (`juillet 1977 plage`). Les mots sont cherchés sans accents ni majuscules, et en début de
mot comme au milieu (`bret` trouve « Bretagne »). Le texte de chaque photo est normalisé au scan dans
`photo.search_text`, ce qui ramène la recherche à un `LIKE` portable entre SQLite et PostgreSQL.

## Écriture dans les fichiers

Les fichiers sont la référence : un tag, une date, un lieu ou une description modifiés depuis l'interface sont **écrits
dans le fichier**, puis relus, et l'index recalcule la photo exactement comme au scan (un rescan ne relit rien).

| Photo | Où l'on écrit |
|---|---|
| JPEG, PNG, TIFF, WebP sans XMP annexe | dans le fichier |
| photo qui a déjà un XMP annexe (`x.xmp`, `x.jpg.xmp`, `x.dng.xmp`) | dans l'annexe (le fichier n'est pas touché) |
| RAW seul (DNG…) | dans un XMP annexe créé à côté (`x.xmp`) ; **le RAW n'est jamais modifié** |

| Champ | Valeur |
|---|---|
| `XMP-dc:Subject` | le nom du tag |
| `XMP-lr:HierarchicalSubject` | `Personnes\|Paul`, `Lieux\|Bretagne`, ou le nom seul pour un thème |
| `IPTC:Keywords` | le nom du tag (dans les fichiers, pas dans les annexes) |

| Donnée | Champs écrits |
|---|---|
| Date | `XMP-photoshop:DateCreated` à sa précision (`1985`, `1985:07`, `1985:07:14`…) ; dans les fichiers aussi `EXIF:DateTimeOriginal` et `CreateDate` (date complétée, voir [règle de date](#date-de-prise-de-vue)) |
| Lieu | `XMP-iptcCore:Location` (l'effacer efface aussi ville et pays) |
| Description | `XMP-dc:Description` ; dans les fichiers aussi `EXIF:ImageDescription` et `IPTC:Caption-Abstract` |

| Position | `GPSLatitude` / `GPSLongitude` (et leurs références) ; l'effacer retire tout le groupe GPS. Dans les fichiers seulement ; l'index ne reprend un GPS que si l'EXIF est celui de la prise (une date EXIF existe), comme au scan |
| Rotation, miroir | `EXIF:Orientation` (1 à 8) : **les pixels ne sont jamais touchés**. JPEG et TIFF, dans le fichier seulement ; refusé pour une photo qui a un XMP annexe. Les miniatures sont refaites (aussi à l'annulation) |

Une date saisie est notée « saisie » (`manual`) dans l'index ; après une reconstruction complète de la base, elle est
relue du fichier et notée « métadonnées du fichier » (`exif`), avec la même valeur et la même précision.

`PATCH /api/library/photos/{uid}` accepte `date`, `place`, `description`, `lat` + `lon` (ensemble ; `null` et `null`
efface), `rotate` (0, 90, 180, 270, sens horaire) et `flip` (miroir horizontal après la rotation). `rotate` et `flip` sont
relatifs à l'image **telle qu'elle s'affiche** : le serveur relit l'orientation actuelle du fichier et écrit la nouvelle.
Un miroir vertical est un miroir horizontal suivi d'un demi-tour. Tout est inscrit à l'historique et annulable.

Tags : ce sont les champs que relit le scan ([Tags, description, lieu](#tags-description-lieu)) ; PhotoPrism lit
`dc:Subject`. exiftool écrit dans un fichier temporaire puis le substitue (jamais de fichier à moitié écrit), par lots
de 200 fichiers avec un seul processus (~280 fichiers/s mesurés). Un tag retiré de sa dernière photo, et qu'aucun album
n'utilise, disparaît de l'index. Pas d'écriture pendant un scan, ni de scan pendant une écriture.

## Dater et localiser par lot

![À dater : les photos sans date d'un dossier](./img/a-dater.webp)

Écran **À dater** (`#/a-dater`) : les photos sans date ni dans les métadonnées ni dans le chemin, **regroupées par
dossier d'origine** (les plus nombreuses d'abord, 4 photos de couverture). On choisit un dossier, puis on date une
**sélection** ou **tout le dossier** (photos sans date de ce dossier). Pour les photos d'un dossier précis, passer par
[Modifier le dossier](#modifier-le-dossier).

- **Date** à la précision connue : année, mois, jour ou heure (`1978`, `1978-08`, `1978-08-15`, `1978-08-15 14:30`).
- **Lieu** : le même champ que dans l'[atelier](atelier.md), lieux déjà nommés puis communes ; seul le nom est écrit, sans position.
- **Piste de date** : d'après les photos **datées du même dossier**, la précision commune à toutes (« du 1985-07-14 au
  1985-07-14 » donne `1985-07-14` ; deux mois différents d'une même année donnent l'année). Un bouton la reprend.
- **Conserver** les dates déjà renseignées (par défaut) et / ou les lieux déjà renseignés (sinon ils sont remplacés).
  Une photo écartée par ces options n'est pas touchée (comptée « conservée »).

Écriture : comme [ci-dessus](#écriture-dans-les-fichiers) (fichier, XMP annexe, ou XMP créé à côté d'un RAW qui n'est
jamais modifié), relue, puis index mis à jour avec la précision et la source « saisie ». L'opération est inscrite à
l'[historique](#historique-annulation-et-corbeille) et **s'annule** (« Annuler » dans la notification qui suit). Quand les
options séparent le lot en deux jeux de photos (par exemple dater toutes les photos mais ne remplacer le lieu que de
certaines), il y a une écriture, donc une entrée d'historique, par jeu ; « Annuler » les défait dans l'ordre inverse.

| Route (opérateur sauf indication) | Rôle |
|---|---|
| `GET /api/library/undated` (lecteur) | File « À dater » : groupes par dossier, couverture, piste |
| `GET /api/library/places?q=` | Lieux déjà utilisés, avec leur nombre de photos |
| `POST /api/library/edit` | `uids` ou `folder` (+ `direct`), `date` et / ou `place`, `keep_dates`, `keep_places` ; renvoie `op_ids` |

## Modifier le dossier

![Modifier le dossier : deux photos sélectionnées](./img/modifier-dossier.webp)

Dans GalWin, écran Dossiers, le bouton **Modifier le dossier** ouvre un écran où l'on prépare tout avant de l'écrire
(homelab#533). Rien ne change dans les fichiers avant « Enregistrer ».

- **Grille ou liste** (miniatures réduites, une ligne par photo). Les sous-dossiers sont en haut, un seul est ouvert à la
  fois ; ce qui est préparé dans l'un reste quand on passe à l'autre.
- **Pictos** sous chaque photo : date, heure, position GPS, personnes, tags. En couleur : renseigné (ou photo analysée) ;
  estompé : absent (ou à analyser) ; barré : détection des personnes coupée. La valeur s'affiche au survol.
- **Sélection** : un clic choisit la photo seule, à la place de la précédente ; Ctrl + clic ou la case en haut à gauche en ajoute
  ou en retire une, Maj + clic prend toute la suite. Dès deux photos choisies, chaque clic ajoute ou retire. Un clic dans le vide
  désélectionne tout. Boutons « Tout », « Sans date », « Sans heure », « Sans GPS », « À analyser », « Sans tag ». Pour voir
  une photo en grand : double-clic dans la grille, clic sur la miniature dans la liste.
- **Panneau de droite** : date, heure, position GPS, nom du lieu, [détection des
  personnes](personnes.md#couper-la-détection), tags, rangement. Une donnée absente de toutes les photos choisies se saisit
  directement ; la même partout, elle s'affiche ; sinon elle est notée « Différentes », avec l'étendue. Le crayon la modifie.
- **Date et heure** se modifient séparément : changer le jour garde l'heure de chaque photo, sauf si la nouvelle date n'a
  pas de jour. Choisir un lieu proposé donne sa position aux photos qui n'en ont pas.
- **Position GPS**, à côté du crayon : **copier** la position (la même sur toutes les photos choisies), la **coller** sur une autre
  photo ou une sélection, dans ce dossier ou un autre (elle remplace celle qu'elles avaient), ou la
  [choisir sur la carte](interface.md#choisir-une-position-sur-la-carte).
- **Analyser** cherche tout de suite les personnes sur les photos choisies qui ne l'ont pas encore été. On peut continuer à
  préparer pendant ce temps ; « Enregistrer » attend la fin de l'analyse. Une photo dont la détection vient d'être réactivée
  s'analyse après l'enregistrement.
- **Glisser** une photo ou la sélection : entre deux photos pour changer l'ordre, sur un sous-dossier pour l'y ranger, sur
  « Nouveau sous-dossier » pour en créer un. Le panneau permet la même chose sans glisser. « Trier par date » ordonne le dossier ouvert.
- **Photo en grand** : informations du fichier, le même panneau pour elle seule, flèches pour passer à la suivante. Les
  visages y sont encadrés et se nomment, se corrigent ou s'ignorent comme dans la visionneuse. **Passer à la photo suivante**
  (flèche à l'écran ou touche →), ou « Terminer » sur la dernière, accepte les noms sûrs affichés ; un nom suivi d'un « ? » attend
  un « Oui ». Revenir en arrière, cliquer dans la frise ou garder la touche enfoncée n'accepte rien. Ces noms sont écrits tout
  de suite, sans attendre « Enregistrer », et s'annulent dans l'écran Personnes. Pas de cadres quand la détection est coupée.
- **Voir le détail** : avant et après pour chaque photo, avec « Rétablir ».

À l'enregistrement, tout est contrôlé d'abord (nom déjà pris, position GPS sur une photo avec XMP annexe, qui est refusée…).
Les étapes suivent : sous-dossiers créés, détection, métadonnées, déplacements, ordre. Si une étape échoue, les
précédentes sont défaites ; une photo dont seules les métadonnées n'ont pas pu être écrites est signalée. « Annuler », dans
la notification, défait tout. L'historique garde une ligne par étape. Une analyse des personnes lancée entre-temps empêche
d'annuler les réglages de détection.

Une position GPS écrite sur une photo sans date fiable est dans le fichier, mais pas affichée
([Tags, description, lieu](#tags-description-lieu)).

| Route (moteur local de GalWin, opérateur) | Rôle |
|---|---|
| `GET /api/library/folder-edit/{id}` | Photos du dossier, sous-dossiers, état de la détection |
| `POST /api/library/folder-edit/names/preview` | Personnes identifiées sur les photos que l'on va couper |
| `POST /api/library/folder-edit/preview` | Ce qui empêcherait d'enregistrer |
| `POST /api/library/folder-edit` | Enregistre ; rend `steps` |
| `POST /api/library/folder-edit/undo` | Défait un enregistrement (`steps`) |

## Organiser la bibliothèque

Depuis le menu **Dossier ▾** de l'écran Dossiers et la barre de sélection (opérateur et propriétaire). Chaque opération passe
par une fenêtre qui montre un **aperçu** (fichiers touchés, photos renommées, collisions) ; rien n'est modifié tant
qu'on n'a pas confirmé, et l'exécution est refusée s'il y a la moindre collision.

| Opération | Effet sur les fichiers |
|---|---|
| Nouveau sous-dossier | Dossier créé sur disque (il reste affiché, même vide) |
| Renommer | Dossier renommé ; ses photos nommées d'après lui (`<ancien nom> - 001.jpg`) sont renommées avec lui |
| Déplacer | Dossier déplacé avec son contenu, sous le même nom |
| Fusionner dans… | Photos, sous-dossiers et autres fichiers passent dans le dossier choisi, puis le dossier disparaît ; les photos nommées d'après lui sont renumérotées après le plus grand numéro du dossier d'arrivée |
| Changer l'ordre des photos ([Modifier le dossier](#modifier-le-dossier)) | Les photos du dossier (sans ses sous-dossiers) sont renumérotées `<nom du dossier> - 001…` dans cet ordre, celui de l'écran Dossiers et des galeries (tri par défaut « ordre du dossier », par nom de fichier : donc l'ordre de l'atelier) |
| Déplacer vers… (sélection) | Photos déplacées ; celles nommées d'après leur dossier sont renumérotées à la suite dans le dossier d'arrivée |
| Supprimer (dossier ou sélection) | Fichiers déplacés dans la **corbeille** |

Une photo voyage avec ses fichiers du même nom : RAW, XMP annexe, vidéo d'une photo animée (`IMG_1.MOV`), `.aae`.
Les fichiers qui ne suivent pas la convention de nom (`IMG_9.jpg`) gardent leur nom, sauf pour l'ordre, qui renumérote
tout le dossier. L'index est mis à jour sur place : les tags et métadonnées (dans les fichiers) restent, les favoris
suivent, les miniatures sont renommées.

**Sûreté.** Rien n'est jamais écrasé (un fichier est déplacé par lien dur puis suppression, refusé si le nom est pris).
Chaque pas est inscrit au journal *avant* d'être fait : une erreur au milieu remet tous les fichiers en place, et une
opération interrompue par un arrêt de l'application est défaite au démarrage suivant. Une seule opération à la fois,
jamais pendant un scan, une écriture de métadonnées ou l'exécution du plan de l'atelier.

## Historique, annulation et corbeille

![Historique : ce que chaque opération a changé](./img/historique.webp)

**Bibliothèque › Historique** (et **Historique du dossier**, **Modifications de cette photo** dans la
visionneuse) montre les opérations sur les fichiers et les modifications de date, de lieu, de description et de tags, la
plus récente d'abord, jour par jour. Chaque carte dit ce que l'opération a changé, donc ce que l'annuler rétablirait :

- les **miniatures** de ses photos (24 au plus, et leur nombre), à ouvrir d'un clic. Une photo déplacée ou supprimée depuis
  est retrouvée en suivant les opérations suivantes ; renommée hors de Galadriel, elle est « sans miniature » ;
- les **valeurs avant → après** : date, lieu, description, position, orientation, tags ajoutés et retirés. Quand les photos
  n'avaient pas toutes la même, seul le nombre de valeurs différentes est donné ;
- les **dossiers** de départ et d'arrivée ;
- qui l'a faite et, si elle a été annulée, quand et par qui (la carte est grisée ; l'annulation n'a pas de carte à elle).

On peut n'afficher que les informations, les dossiers et déplacements, ou les suppressions. L'écran montre les 100 dernières
opérations, 500 avec **Voir plus loin**.

- **Annuler** une opération la défait, tant que ses fichiers n'ont pas changé depuis : l'annulation est simulée avant
  d'être jouée, et refusée avec la liste des problèmes sinon (fichier modifié, nom repris, opération suivante à annuler
  d'abord). Juste après une opération, la notification propose aussi **Annuler**.
- Une modification de métadonnées s'annule tant que les champs qu'elle a écrits ont encore la valeur qu'elle leur a
  donnée : les valeurs d'avant sont rétablies dans le fichier, puis relues.
- **Restaurer** une suppression, c'est l'annuler : les fichiers reviennent en place, sont réindexés et retrouvent leurs
  favoris, tant que la corbeille n'a pas été vidée.

### Corbeille

![Corbeille](./img/corbeille.webp)

**Bibliothèque › Corbeille**, dans GalWin, montre avec leurs miniatures :

- les photos **supprimées dans GalWin** : leurs fichiers sont dans le dossier caché `.galadriel/corbeille/`, à la racine de
  la bibliothèque (même disque : déplacement instantané ; ignoré par le scan et par la publication). « Restaurer » les
  remet en place ;
- les photos **disparues du PC**, qu'un scan n'a plus trouvées : leur fichier a été supprimé hors de GalWin, il n'y a rien à
  restaurer. Il reste leur fiche (dossier, date, lieu, description, tags, favori) et leur miniature. Remise à sa place, une
  photo quitte cette liste au scan suivant. Si elle avait été publiée, le serveur a encore son fichier jusqu'à la prochaine
  publication, puis 30 jours dans sa propre corbeille (`.stversions/`, à récupérer à la main).

**Rien ne s'efface tout seul** : seul le propriétaire vide la corbeille, en entier ou une suppression à la fois, après une
confirmation. C'est définitif. `GALADRIEL_TRASH_DAYS` n'a pas d'effet dans GalWin. Les miniatures de la corbeille sont dans
`state/corbeille/`.

Les connecteurs (PhotoPrism, Nextcloud) devront réindexer après une opération : les chemins ont changé. Ils seront
prévenus par le moteur quand ils existeront (homelab#402, homelab#403).

## Temps de réponse

`make bench [PHOTOS=50000]` mesure l'API sur une bibliothèque fictive (index seul, base SQLite jetable : 50 000 photos,
2 047 dossiers, 191 tags, ~100 000 liens photo-tag, 5 % sans date, 60 % datées à l'année). Médiane de 7 appels sur le
poste de développement :

| Requête | Temps |
|---|---:|
| Résumé | 10 ms |
| Années (Explorer) | 81 ms |
| Mois d'une année | 4 ms |
| Photos d'une année, 1re page / page suivante (200) | 14 ms / 7 ms |
| Photos d'un dossier, sous-dossiers compris | 9 ms |
| Photos d'un tag | 21 ms |
| Dossiers (arbre complet, 250 Ko) | 32 ms |
| Tags avec comptes | 13 ms |
| Recherche (un ou plusieurs mots, avec année ou décennie) | 23 à 45 ms |
| Détail d'une photo | 9 ms |

## Miniatures

Deux tailles, 320 et 1280 px (plus grand côté), en **WebP** qualité 75 : `state/thumbs/<uid[:2]>/<uid>-<taille>.webp`.
Le WebP est deux fois plus léger que le JPEG sur des scans (environ 85 Ko par photo pour la grande taille, soit ~4 Go
pour 48 000 photos). Les JPEG sont décodés directement à échelle réduite ; la génération est parallélisée.

Ordre de grandeur mesuré : 335 scans (1,4 Mo chacun) indexés avec miniatures en 15 s, rescan sans changement en 0,1 s.
