---
id: index
title: Galadriel
description: Numérisation au téléphone, recadrage, métadonnées et consultation d'une bibliothèque de photos anciennes
sidebar_position: 0
---

# Galadriel

> *Le miroir de Galadriel montre ce qui fut.*

Galadriel sert à numériser de vieilles photos papier (tirages, diapositives) avec un téléphone, puis à consulter la
bibliothèque obtenue. On photographie (en RAW si on veut), Galadriel **redresse et recadre**, **efface l'EXIF de
la numérisation**, **injecte la vraie date, le lieu et la description**, et **range par groupe** dans des répertoires que
PhotoPrism ou Nextcloud indexent. Les photos prises avec le téléphone passent par le même atelier, en gardant leur EXIF.

- Déploiement : [Installation](installation.md).
- Variables d'environnement et ports : [Configuration](configuration.md).
- Indexation de la bibliothèque (règle de date, tags, rescan, miniatures) : [Bibliothèque et scan](bibliotheque.md).
- Index de la bibliothèque (schéma, dates, albums, sauvegarde) : [Base de données](base-de-donnees.md).
- Atelier d'import (JSON par photo, plan des groupes) : [Atelier d'import](atelier.md).
- Personnes sur les photos (visages, groupes, tags) : [Personnes](personnes.md).
- Doublons, dans l'atelier et dans la bibliothèque : [Doublons](doublons.md).
- Écrans de consultation (Explorer, chronologie, recherche) : [Interface](interface.md).
- Plusieurs instances étanches (console, rôles, partage, sauvegarde, chiffrement) : [Architecture multi-instance](architecture.md).
- Sauvegarde PBS par Homelab Manager (ce qui part, gel, restauration) : [Sauvegarde](sauvegarde.md).
- Commandes et conventions de code : [Développement](developpement.md).

## Fonctionnement

![Explorer : la bibliothèque par décennie et par année](./img/explorer.webp)

![Retoucher : le cadre posé sur un tirage photographié de travers](./img/atelier-retoucher.webp)

```
Téléphone ──Syncthing──► boîte d'arrivée ──► Galadriel (bords, recadrage, EXIF) ──► export/<groupe>/*.jpg
                                                                                      └─► PhotoPrism / Nextcloud
bibliothèque ──scan──► index (base) ──► consultation : Explorer, chronologie, dossiers, albums
```

Deux volets :

| Volet | Rôle |
|---|---|
| **Import** | Fichiers JPG, PNG, TIFF, DNG et autres RAW déposés dans la boîte d'arrivée : développement RAW, détection automatique des bords (tirage papier ou diapositive), 4 poignées pour corriger, rotation, date / lieu / description / mots-clés, export par lot |
| **Consultation** | Index de la bibliothèque dans une base (SQLite, PostgreSQL possible) et interface en thème sombre : Explorer par décennie, année et mois, puis dossiers, tags, albums définis par des règles sur les tags, favoris |

Les RAW sont développés avec LibRaw (`rawpy`). Les DNG du Galaxy S25 (« Linear Raw » compressé en JPEG XL, que
LibRaw ne lit pas) sont décodés par `imagecodecs` puis développés avec la balance des blancs et la matrice du DNG ; en
dernier recours l'aperçu JPEG intégré est utilisé et l'interface le signale.

## Principes

- **Non destructif** : les originaux ne sont jamais modifiés ni écrasés ; l'analyse de la boîte d'arrivée les déplace de la boîte
  d'arrivée vers l'atelier, et l'export écrit un nouveau JPEG. L'index de la bibliothèque ne modifie pas non plus les
  fichiers.
- **EXIF effacé ou conservé, au choix de chaque groupe** : effacé (`exiftool -all=`) pour des numérisations, seules les
  métadonnées saisies sont alors écrites ; conservé pour des photos du téléphone.
- **La bibliothèque est la référence** : la base n'est qu'un index, reconstructible par un rescan. Seuls les albums et
  les favoris n'existent que dans la base ; ils s'exportent en JSON.
- **L'atelier d'import est fait de fichiers** (JSON à côté de chaque photo, `plan.json`), sans table en base.

## Licence

[PolyForm Noncommercial 1.0.0](https://polyformproject.org/licenses/noncommercial/1.0.0/) : le code peut être lu,
exécuté, modifié et forké librement, **sauf pour un usage commercial**.

Les coordonnées des lieux viennent de [GeoNames](https://www.geonames.org/) (CC BY 4.0), importé hors ligne.
