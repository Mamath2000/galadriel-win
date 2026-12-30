---
title: Interface
description: Écrans de consultation de Galadriel - Explorer, chronologie, recherche, dossiers et tags
sidebar_position: 5
---

# Interface

Thème sombre, un [menu à gauche](#menu) commun à tous les écrans et la recherche en haut. Chaque écran a sa propre adresse (`#/…`), qu'on peut mettre en favori ou partager ; le retour arrière du
navigateur fonctionne.

:::info Serveur visualiseur (homelab#509)
Le front est le même sur le serveur et dans GalWin ; il lit le rôle du processus (`editor` de `GET /api/auth/status`).
Sur le serveur, l'Atelier, l'historique et toutes les actions de modification (tags, dates, lieux, favoris, dossiers)
sont masqués et leurs adresses affichent un message ; ils sont dans GalWin. **Publier** (`#/publier`) n'apparaît que
dans la fenêtre de GalWin ([Publication](galwin.md#publication)). Les **albums sont désactivés** partout.
:::

![Explorer](./img/explorer.webp)

| Écran | Adresse | Contenu |
|---|---|---|
| Explorer | `#/explorer` | Décennies puis années : 4 photos, nombre de photos, frise des 12 mois. Sur grand écran, chaque année est à sa place dans la décennie (une année manquante laisse un vide) |
| Mois d'une année | `#/explorer/1977` | Les 12 mois (vides en pointillés), plus « Mois inconnu » pour les photos datées de l'année seulement |
| Chronologie | `#/chronologie/1977[/7][?filtre=…]` | Voir ci-dessous |
| Carte | `#/carte[?annee=1977]` | Voir ci-dessous |
| Recherche | `#/recherche?q=…` | Ce que la requête a compris, suggestions (années, dossiers, tags), photos trouvées. Syntaxe : [Recherche](bibliotheque.md#recherche) |
| Dossiers | `#/dossiers`, `#/dossier/<id>` | Voir ci-dessous |
| Tag | `#/tag/<id>` | Photos d'un tag |
| Albums | `#/albums`, `#/albums?modifier=nouveau\|<id>` | Voir ci-dessous |
| Album | `#/album/<id>` | Règle de l'album, puis ses photos ; « Modifier la règle » |
| À dater | `#/a-dater` | Photos sans date par dossier ; dater une sélection ou un dossier : [Dater et localiser par lot](bibliotheque.md#dater-et-localiser-par-lot) |
| Doublons | `#/doublons` | GalWin : photos de la bibliothèque qui se ressemblent, par paires, voir [Doublons](doublons.md) |
| Personnes | `#/personnes[/<id>\|a-verifier\|a-rattacher\|sans-nom\|exclus][?dossier=<id>]` | GalWin : groupes de visages et rattachements, voir [Personnes](personnes.md) |
| Atelier | `#/atelier` | Analyse de la boîte d'arrivée et lots en cours : voir [Atelier d'import](atelier.md#écrans) |
| Trier et grouper | `#/atelier/lot/<id>[/<groupe>]` | Le lot groupe par groupe : sens, ordre, groupes, mise de côté |
| Retoucher | `#/atelier/retoucher/<id>[/<groupe>?n=<rang>]` | Choix du groupe et de ses options, puis photo par photo : cadre, couleurs, propriétés, tags ; valider |
| Groupes | `#/atelier/groupes` | Groupes validés : compléter, fusionner, créer, exporter (`#/atelier/regrouper` et `…/exporter` y mènent aussi) |
| Revoir un groupe | `#/atelier/groupe/<id>` | L'ordre de ses photos, qui donne les numéros des fichiers ; modifier ses propriétés |
| Partagés avec moi | `#/mes-partages` | Les partages ouverts au compte, de son instance et des autres, avec leur origine (tous les rôles) : voir [Galerie de partage](#galerie-de-partage) |

![Recherche : années, dossiers et tags proposés, puis les photos](./img/recherche.webp)

## État et lancement

![État : ce qui attend, puis les nombres](./img/galwin-etat.webp)

GalWin s'ouvre sur **État** (`#/etat`) ; le site, sur Explorer. Le logo du menu y ramène. Le même contenu est dans
Paramètres › État, sur le site aussi. En tête, **À faire** réunit ce qui
attend, chaque carte menant à l'écran qui s'en occupe :

- photos et vidéos de la boîte d'arrivée, fichiers des téléphones encore en route depuis le serveur, lots de l'Atelier ;
- photos ou modifications à publier, publication en cours ou bloquée ;
- serveur injoignable, index en erreur.

« Tout est à jour » ne s'affiche qu'une fois tout vérifié. Dessous, les nombres : les vidéos y sont comptées à part des photos.

## Menu

Le même sur tous les écrans (homelab#536), en trois groupes : **Regarder** (Explorer, Chronologie, Dossiers, Carte, Personnes),
**Travailler** (Atelier, À dater, Doublons, Corbeille, Historique) et **Partager** (Partages, Partagés avec moi). Chaque
entrée suit le rôle du compte ; celles de l'atelier et des modifications ne sont que dans GalWin, celles des partages
demandent un PC relié au serveur.

En bas, sur tous les écrans :

- **Publier** (GalWin relié, propriétaire) : le nombre de photos en attente, ou « Tout est publié ». Un clic ouvre l'écran
  Publier, qui montre ce qui partira ; rien n'est envoyé depuis le menu. Le nombre est recalculé au lancement, après une modification et à la fin d'une
  publication ; « Modifications à publier », sans nombre : des favoris ou des dossiers seulement.
- **Index** : son état et l'heure du dernier scan, sa progression pendant un scan. Au clic, le détail et, pour le
  propriétaire, **Mettre à jour** (scan de la bibliothèque) et **Voir le rapport**.
- **Paramètres** (propriétaire).

Le chevron réduit le menu en icônes, avec le nom au survol ; c'est le cas d'office dans une fenêtre de moins de 1280 px.

**Panneau de l'écran** : les dossiers, les années et les personnes sont dans un panneau à côté du menu. On règle sa largeur
en glissant son bord, ou avec les flèches gauche et droite ; un double-clic (ou Entrée) l'ajuste pour lire les noms en
entier. Il se masque, et un bouton à gauche de la recherche le rouvre. Largeur et masquage sont gardés écran par écran, dans
le navigateur, comme l'état du menu.

À 900 px et moins (téléphone), le menu et le panneau sont des tiroirs, ouverts par les boutons du haut.

## Galerie de partage

![Galerie ouverte par un lien secret](./img/galerie.webp)

![La même galerie sur un téléphone](./img/galerie-telephone.webp)

Ce que voit la personne qui reçoit un [partage](comptes.md#galerie-du-destinataire). `<g>` vaut `#/galerie/<id>`
(compte nommé) ou `#/partage/<jeton>` (lien secret).

| Écran | Adresse | Contenu |
|---|---|---|
| Dossiers | `<g>`, `<g>/dossier/<id>` | Racine du partage ou dossier : sous-dossiers et photos (date et lieu au survol) |
| Années | `<g>/annees`, `<g>/annee/<année>` | Décennies et années, puis les mois |
| Mois | `<g>/annee/<année>/<mois>` | Photos du mois ; `0` : mois inconnu |
| Sans date | `<g>/sans-date` | Photos sans date |
| Recherche | `<g>/recherche?q=…` | Dans le partage seulement |

La visionneuse ajoute `?photo=<uid>`. Sur téléphone, un bouton menu ouvre les parcours, la recherche et
l'arborescence ; mosaïque sur 3 colonnes.

Si le partage autorise le téléchargement et que la personne est **propriétaire d'une autre photothèque**, un bouton
« Copier dans ma photothèque » (dossier, sous-dossiers compris, 500 photos au plus) et « Copier chez moi » (visionneuse)
déposent une copie dans sa boîte d'arrivée, comme un lot à ranger depuis l'Atelier (homelab#461).

## Dossiers

![Dossiers : l'arborescence, les tags et les photos](./img/dossiers.webp)

- **Arborescence** dans le [panneau](#menu), repliable (les dossiers dépliés sont mémorisés dans le navigateur) ; le dossier courant
  et ses parents sont dépliés. Chaque dossier affiche son nombre de photos, sous-dossiers compris.
- **Ordre des dossiers**, dans l'arborescence comme dans les cartes : du plus récent au plus ancien d'après la date en tête
  du nom (`xx` compte comme le début de la période), puis les dossiers sans date, par ordre alphabétique.
- **Fil d'Ariane**, nom du dossier, étendue des dates, nombre de photos et de sous-dossiers.
- **Tags du dossier** : les tags de ses photos (sous-dossiers compris) avec leur nombre. « × » retire le tag de toutes
  les photos du dossier (après confirmation).
- **Modifier le dossier** (GalWin) : dater, localiser, taguer, ranger, ordonner les photos et régler la détection des
  personnes, en une fois. Voir [Modifier le dossier](bibliotheque.md#modifier-le-dossier).
- **Sous-dossiers** en cartes (4 photos), puis les **photos** du dossier, sous-dossiers compris : taille réglable
  (5 crans), tri par date ou par nom, réglages mémorisés dans le navigateur.
- **Ouvrir une photo** : un clic sur le site ; dans GalWin, un double-clic ou le bouton en haut à droite de la photo.
- **Sélection** (GalWin) : un clic choisit la photo seule, à la place de la précédente ; Ctrl + clic ou la case en haut à gauche
  en ajoute ou en retire une, Maj + clic prend toute la suite. Dès deux photos choisies, chaque clic ajoute ou retire. Un clic
  dans le vide désélectionne tout. Barre d'actions : **Ajouter un tag**, **Identifier les personnes**, **Déplacer vers…**,
  **Supprimer…** (corbeille), Tout sélectionner, Désélectionner.
- **Dossier ▾** (opérateur, propriétaire) : identifier les personnes, nouveau sous-dossier, déplacer, fusionner, historique du dossier, supprimer. Voir [Organiser la bibliothèque](bibliotheque.md#organiser-la-bibliothèque).

Un tag a un nom et une catégorie (thème, personne, lieu) ; un tag existant proposé à la saisie reprend sa catégorie.
**Les tags sont écrits dans les fichiers** : voir [Écriture dans les fichiers](bibliotheque.md#écriture-dans-les-fichiers).

## Carte

![Carte : les photos regroupées par zone](./img/carte.webp)

Sur le site et dans GalWin (homelab#405). La carte du monde montre les photos qui ont des coordonnées GPS, regroupées par zone :
une miniature et le nombre de photos.

- **Zoomer** divise les zones, jusqu'à la position exacte. Un clic sur une zone s'en approche ; si ses photos sont toutes au même
  endroit (commune choisie à la main, par exemple), il ouvre leur liste à côté de la carte. Liste déjà ouverte : elle suit chaque
  zone cliquée.
- **Voir les photos affichées** ouvre la liste de toutes les photos de la vue ; un clic sur l'une d'elles ouvre la visionneuse.
- **Dossiers** : au-dessus de ces photos, les dossiers où elles sont rangées, les plus fournis d'abord ; un clic ouvre le dossier. Le retour
  arrière ramène à la carte au même endroit, liste ouverte.
- **Une image par dossier** : quand une zone qui ne se divise plus réunit plusieurs dossiers, le clic montre aussi sur la carte une image pour
  chacun des 4 plus fournis. Un clic sur l'une limite la liste à ce dossier et ne laisse qu'elle sur la carte ; sa flèche ramène aux autres.
  Cliquer à côté ou zoomer les referme.
- **Année** : facultative ; seules les années qui ont des photos localisées sont proposées. Sans choix, les photos sans date y sont aussi.
- En haut, le nombre de photos sur la carte et de celles qui n'ont pas de position (un lieu écrit sans coordonnées n'y suffit pas).
- **Partages** : pas de carte, et la recherche par zone y est refusée : elle ferait retrouver un lieu exact masqué.
- Le fond vient d'OpenStreetMap, comme la carte de la visionneuse : ce service voit les zones regardées, jamais les photos.

### Choisir une position sur la carte

Un bouton en forme de repère ouvre la même fenêtre partout où une position se modifie : « Modifier le dossier », éditeur de photo,
champs Lieu de l'atelier (`library/PositionPicker.tsx`, `pickPosition()`). Un clic place le repère, qu'on peut ensuite glisser ;
le champ du haut amène à une commune ou à un lieu déjà nommé (tous listés dès le clic). Dans l'atelier, ce champ est aussi le nom du lieu, obligatoire :
des coordonnées n'y sont jamais enregistrées sans nom. Sans position au départ, la carte s'ouvre là où on l'a quittée.

## Albums

:::note Désactivés (homelab#509)
Les albums n'existent qu'en base et ne voyagent pas avec la publication : l'écran n'est plus proposé. La section
décrit le code, gardé dans le moteur local.
:::

Un album est **une règle sur des tags**, rien d'autre : il se remplit tout seul, taguer une photo suffit pour qu'elle
y entre. Les personnes sont des tags ; GalWin aide à les poser en reconnaissant les visages, voir [Personnes](personnes.md).

- **Tags** à gauche, groupés en Thèmes, Lieux et Personnes, avec leur nombre de photos et un filtre ; un clic ouvre
  les photos du tag.
- **Albums** en cartes : 3 photos, nombre de photos, règle (« Noël et Paul », « Bretagne ou Normandie ») et période ;
  tri par nom, par nombre de photos ou du plus récent.
- **Nouvel album** / **Modifier la règle** : panneau à droite.

| Champ | |
|---|---|
| Nom | unique (sans tenir compte des majuscules) |
| Tags demandés | parmi les tags existants (pour en créer un, taguer d'abord une photo) |
| Les photos doivent avoir tous ces tags | coché : tous les tags ; décoché : l'un d'eux suffit |
| De / À | années, facultatives ; une photo datée moins précisément que la période en reste exclue |

L'aperçu (nombre de photos, 8 photos, années, nombre de dossiers) suit la saisie. Un album n'existe que dans la base,
sauvegardé par l'export JSON : le créer, le modifier ou le supprimer ne touche à aucun fichier ni à aucun tag.

## Visionneuse

![Visionneuse dans GalWin, avec les personnes reconnues](./img/visionneuse.webp)

Un clic sur une photo (chronologie, dossier, recherche, tag, « date à préciser ») l'ouvre en grand, par-dessus l'écran.
L'adresse prend `?photo=<uid>` : le retour arrière ferme la visionneuse, le lien peut être partagé (il parcourt alors
le dossier de la photo).

- **Précédente / suivante** dans la liste d'où l'on vient (chargée au fur et à mesure), bande de miniatures autour de
  la photo, frise des mois de son année avec son mois en évidence (« mois inconnu » pour une date à l'année).
- **Écran tactile** : balayage vers la gauche (suivante) ou la droite (précédente).
- **Clavier** : ← et → (photo précédente / suivante), Échap (fermer), F (favori).
- **Modifier la photo** (crayon, opérateur et propriétaire) : éditeur plein écran. Rotation (quarts de tour, demi-tour) et
  miroirs par l'**orientation EXIF**, sans toucher aux pixels (JPEG et TIFF sans XMP annexe) ; date à sa précision
  (année, mois, jour, heure), lieu et coordonnées, description, tags. Rien n'est écrit avant **Enregistrer** (« Fermer sans
  enregistrer » demande confirmation s'il y a des changements) ; **Ctrl+Z** annule la dernière rotation ou le dernier
  miroir ; tout est inscrit à l'historique. Pas de recadrage dans la bibliothèque : il se fait à l'Atelier.
- **Informations**, modifiables :

| | |
|---|---|
| Date | à sa précision, avec sa source (fichier, dossier, saisie). **Modifier** : `1985`, `1985-07`, `1985-07-14` ou `1985-07-14 15:30` ; vide efface la date |
| Lieu | texte libre ; coordonnées GPS et lien vers OpenStreetMap quand la photo en a |
| Description | texte libre (Entrée enregistre, Échap annule) |
| Tags | « × » retire, « + tag » ajoute |
| Albums | ceux dont la règle retient la photo (d'après ses tags) |
| Fichier | nom (téléchargement de l'original), dimensions, RAW conservé (téléchargement), dossier |

Date, lieu, description et tags sont **écrits dans le fichier** ([Écriture dans les fichiers](bibliotheque.md#écriture-dans-les-fichiers)).
Le **favori** (étoile) reste dans la base, sauvegardé par l'export JSON ([Base de données](base-de-donnees.md#sauvegarde-et-reconstruction)).

Dans GalWin, les visages déjà cherchés sont encadrés sur la photo, avec leur nom (`people/PhotoFaces.tsx`) : voir
[Personnes](personnes.md). Le bouton « Cadres et noms des personnes » les masque, et ce choix est gardé. Rien de cela n'existe dans un
partage ni sur le serveur.

## Diaporama

Bouton **Présentation** d'un dossier (bibliothèque et galerie de partage : ses photos, sous-dossiers compris) ou de la
visionneuse (opérateur, propriétaire et galeries de partage : la liste affichée, à partir de la photo en cours). Il couvre la
fenêtre, en plein écran quand le navigateur le permet.

| Réglage | Choix |
|---|---|
| Durée | 3, **5**, 8 ou 15 s |
| Ordre | depuis un dossier : **celui du dossier** (ordre des noms de fichiers), par date, aléatoire ; depuis la visionneuse : **liste affichée**, aléatoire |
| Légendes | **date, lieu, description** ; date seulement ; aucune |
| Mouvement | **aucun**, léger, marqué (lent zoom avec déplacement) ; désactivé si le système demande de réduire les animations |
| Boucler | coché par défaut ; décoché, pause sur la dernière photo |

Durée, légendes, mouvement et boucle sont mémorisés dans le navigateur.

- **Clavier** : Espace (pause / reprise), ← et → (précédente / suivante), I (légendes), Échap (quitter).
- **Écran tactile** : balayage gauche / droite ; un appui montre ou masque les contrôles.
- Pendant la lecture, les contrôles se masquent après 3 s sans activité.
- L'adresse prend `?diaporama=<uid>` : le rechargement reprend sur le dossier, le retour arrière ferme le diaporama.
- **Écran maintenu allumé** : seulement en https ou sur `localhost`, si le navigateur le permet.
- En aléatoire, toute la liste se charge en tâche de fond ; les photos pas encore vues sont retirées au sort à chaque
  arrivée, aucune ne revient avant que toutes soient passées.

## Chronologie

![Chronologie d'une année, avec la frise des mois](./img/chronologie.webp)

Les photos d'une année, **par mois puis par dossier** (l'événement : « 1977 - Noël · du 24 au 26 décembre · 18 photos »).

- **Mois inconnu** en tête : les photos datées de l'année seulement.
- **Frise** à droite : les mois et leur densité ; le mois à l'écran est signalé par une bulle, un clic y mène.
- **Ordre des mois** : janvier en premier ; le bouton au-dessus de la frise l'inverse (décembre en premier, « Mois inconnu »
  à la fin), et le choix est gardé dans le navigateur. Les dossiers d'un mois s'inversent aussi, mais les photos de chaque
  dossier restent dans l'ordre chronologique. Un mois ne s'affiche alors qu'une fois entièrement chargé.
- **Années** : précédente et suivante dans l'en-tête, toutes les années dans le [panneau](#menu), de la plus
  récente à la plus ancienne.
- **Filtres** (gardés dans l'adresse, appliqués aussi aux comptes et à la frise) :

| Filtre | `?filtre=` | Photos |
|---|---|---|
| Avec lieu | `lieu` | un lieu saisi ou des coordonnées GPS |
| Date à préciser | `a-preciser` | date connue à l'année ou au mois seulement |
| Favoris | `favoris` | favorites |

Chargement progressif : un mois n'est chargé qu'à l'approche de l'écran, par pages de 200 photos, et sa hauteur est
estimée d'ici là. La frise mène donc directement à décembre sans tout charger, même avec plusieurs milliers de photos
dans l'année.
