---
title: Personnes
description: Identifier les personnes sur les photos dans GalWin - groupes de visages, rattachements, tags, sauvegarde
sidebar_position: 8
---

# Personnes

GalWin retrouve les personnes sur les photos d'un dossier, à la demande, et sur celles qui arrivent dans l'atelier. Tout se passe **sur le PC** : aucune photo n'est envoyée, et le
serveur n'a ni l'écran ni les routes (`/api/people*`, moteur local seulement).

## Vocabulaire

| Mot | Sens |
|---|---|
| Visage | Un cadre sur une photo, et son empreinte (128 nombres) |
| Groupe de détection | Des visages que le moteur juge semblables ; son numéro ne sert qu'une fois |
| Personne | Un nom, et les groupes qu'on lui a rattachés (enfant et adulte font souvent deux groupes) |

## Utilisation

![Groupes de visages sans nom, à rattacher](./img/personnes-a-rattacher.webp)

![Une personne : un groupe confirmé, un autre à confirmer](./img/personnes.webp)

1. **Dossiers**, menu du dossier, « Identifier les personnes » (sous-dossiers compris), ou la même action sur des photos
   sélectionnées. Jamais lancé tout seul sur la bibliothèque (l'[atelier](#dans-latelier), si). Une photo déjà analysée ne l'est pas une seconde fois.
2. L'écran **À vérifier** du dossier s'ouvre, montre l'avancement, puis tous les groupes qui attendent une réponse et ont un visage
   dans ce dossier : à confirmer (réunis par personne), sans nom, visages isolés. Chacun se traite sur place et disparaît ;
   « Détail » donne les autres actions. Un groupe reste entier : la réponse vaut aussi pour ses visages d'autres dossiers.
   « Retour à « … » », en haut, ramène au dossier depuis toutes les vues de Personnes.
3. L'écran **Personnes** (`#/personnes`) s'ouvre sur « À vérifier » pour toute la bibliothèque. Son panneau donne aussi :
   - **À rattacher** : les groupes sans nom ;
   - **Visages sans nom** : les visages isolés, à nommer ou à exclure par lot (Ctrl + clic pour en choisir plusieurs) ; le nom d'une personne ressemblante est
     proposé sous le visage, à confirmer d'un clic, et « Voir la photo » l'ouvre en entier avec ses informations ;
   - une page **par personne**, avec ses groupes ; ceux que GalWin lui a rattachés attendent une confirmation ;
   - **Visages exclus** : plus jamais proposés, récupérables.
4. Sur un groupe : confirmer, rattacher à une autre personne (ou le glisser sur elle), retirer, séparer. « Séparer… »
   propose une coupure en deux, à corriger d'un clic. On peut aussi choisir des visages (Ctrl + clic pour en choisir plusieurs), puis les sortir du groupe ou les
   rattacher ailleurs.

5. Dans la **visionneuse**, les visages connus sont encadrés sur la photo : un clic sur le nom le change, la croix ignore le
   visage, « Oui » confirme un nom proposé. Si la photo n'a jamais été analysée, « Identifier les personnes » le fait pour elle
   seule. Un bouton masque les cadres. Une photo tournée garde ses cadres ; une image remplacée est à identifier de nouveau.

6. Dans [Modifier le dossier](bibliotheque.md#modifier-le-dossier), photo en grand : passer à la photo suivante accepte les noms
   sûrs affichés ; seuls les noms suivis d'un « ? » demandent un « Oui ».

**Un nom n'est écrit dans les photos qu'une fois confirmé.** Il devient un tag `Personnes|<nom>`, comme un tag posé à la
main, inscrit à l'historique. Les photos taguées apparaissent comme modifiées dans « Publier ».

## Dans l'atelier

- Les visages sont cherchés **dès l'arrivée des photos**, en tâche de fond : les visages trouvés
  défilent dans l'écran Lots, et on peut trier pendant ce temps.
- **Boîte de départ de la retouche** : l'interrupteur « Identifier les personnes », activé au départ, puis repris du
  dernier choix fait dans le lot. Coupé, GalWin oublie les visages du groupe ; « Détecter sur cette photo » les cherche
  sur une seule.
- **Retoucher** : chaque visage est encadré avec le nom proposé, en couleur s'il est sûr, suivi d'un « ? » s'il est douteux. Un clic sur le nom le change, la croix ignore le visage,
  un second clic le reprend. « Valider, suivante » accepte les noms sûrs affichés ; un nom douteux attend un « Oui ».
- « Valider tout le groupe » n'accepte aucun nom : les photos n'ont pas été vues. Ils restent à confirmer dans Personnes.
- À l'export, les noms confirmés deviennent des tags, et les visages suivent la photo dans la bibliothèque. Un visage dont
  le centre est hors du recadrage ne donne ni tag ni visage.

:::note Partages
Un destinataire ne voit aucun nom, ni à l'écran ni dans les fichiers, sauf si le partage a l'option « Montrer le nom des
personnes » ([Partages](comptes.md#partages)).
:::

## Couper la détection

[Modifier le dossier](bibliotheque.md#modifier-le-dossier) coupe la détection pour un dossier ou pour des photos
(homelab#533). Le réglage se voit sur le dossier et sur chaque photo, et se change quand on veut.

- Un sous-dossier suit son parent et une photo suit son dossier, sauf réglage contraire. Régler un dossier efface les
  réglages propres aux photos qui y sont directement, pas ceux de ses sous-dossiers.
- Une photo coupée n'est jamais analysée, même ajoutée plus tard ou par « Identifier les personnes » sur un dossier parent.
- Ses visages non identifiés disparaissent, noms seulement proposés compris.
- Si des personnes y sont identifiées, GalWin demande quoi en faire. **Garder** : les noms et leurs tags restent, et ne sont
  plus réévalués. **Supprimer** : les tags écrits par GalWin sont retirés, jamais ceux posés à la main.
- Réactivée, la photo est « à analyser » : « Analyser » dans « Modifier le dossier », une fois enregistré, ou « Identifier les
  personnes ». Les noms gardés restent.

## Règles

- Deux visages d'une même photo ne sont jamais dans le même groupe.
- Une personne n'est proposée qu'une fois par photo, au visage qui lui ressemble le plus ; l'autre reçoit la suivante si
  elle lui ressemble assez, avec un « ? ». On peut toujours la choisir à la main (reflet, montage). Un groupe garde
  toutefois sa personne si elle est déjà ailleurs sur 10 % de ses photos au plus.
- Un groupe confirmé n'est jamais modifié par une analyse. Les nouveaux visages qui ressemblent à une personne forment un
  groupe « à confirmer » ; une fois confirmé, il est réuni au groupe de cette personne qui lui ressemble.
- « Ce n'est pas elle » et « séparés » sont retenus : jamais reproposé, jamais réuni.
- Une photo à un seul visage et un seul tag de personne posé à la main donne le nom à son groupe (à confirmer).
- Retirer un groupe à une personne retire des photos les noms que GalWin y avait écrits, jamais un tag posé à la main.
- Un nom annulé depuis l'historique n'est pas réécrit.
- « Annuler » défait la dernière action (50 au plus), noms compris. Une analyse qui ajoute des visages vide cette liste.

## Moteur

YuNet (détection) et SFace (empreinte), par OpenCV, sur le processeur. Les deux modèles (39 Mo) sont téléchargés de
`huggingface.co` au premier usage (l'arrivée de photos dans l'atelier compte), vérifiés par leur SHA-256, et gardés dans `<data>/shared/models/`. Réglages dans
`app/people/engine.py` (image réduite à 1600 px, visage de 40 px au moins) et `app/people/cluster.py` (ressemblance
moyenne d'au moins 0,36 entre deux groupes).

## Fichiers

| Emplacement (PC) | Contenu |
|---|---|
| `instances/<id>/state/people/people.db` | Visages, groupes, personnes, refus, exclusions, détection coupée (par dossier et par photo). **Pas reconstructible** : à part de l'index, `make db-rebuild` n'y touche pas |
| `instances/<id>/state/people/faces/` | Vignettes, refaites au besoin |
| `<atelier>/.personnes/people.db` | Copie, écrite quelques secondes après un changement |

L'atelier est partagé avec le serveur par Syncthing : la copie y arrive, et part dans sa [sauvegarde](sauvegarde.md). Le
serveur ne s'en sert pas. Sans serveur relié, cette copie ne protège pas de la perte du PC. Sur un PC réinstallé puis relié, elle est reprise à l'ouverture de l'écran Personnes si rien n'y
a encore été analysé : attendre la fin de la synchronisation avant la première identification. Sinon la copie reçue est
gardée à côté (`people-<identifiant>.db`), jamais écrasée.

Une photo de l'atelier est suivie par son lot et son nom ; rien n'est ajouté à son JSON ni à `plan.json`. Dans la
bibliothèque, une photo est suivie par l'empreinte de son image, sans ses métadonnées : la taguer, la renommer ou la déplacer ne lui
fait pas perdre ses visages.
