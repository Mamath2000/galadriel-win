---
title: Doublons
description: Doublons de photos dans GalWin - avertissement dans l'atelier, liste des paires de la bibliothèque, empreintes, seuil, limites
sidebar_position: 9
---

# Doublons

GalWin prévient dans l'atelier qu'une photo est peut-être déjà dans la bibliothèque, et liste les photos de la bibliothèque qui se ressemblent.
Rien n'est bloqué, et rien n'est supprimé tout seul. Tout se passe **sur le PC** : aucune photo n'est envoyée, et le serveur n'a pas les routes
(`/api/duplicates*`, moteur local seulement).

## Première analyse

GalWin doit d'abord calculer l'empreinte de chaque photo de la bibliothèque. **Mettre à jour l'index** la lance, à la suite du scan :

- la première fois, tout est à faire : compter de l'ordre de 40 minutes pour 26 000 photos, selon le PC. On peut travailler pendant ce temps ;
- ensuite, seules les photos nouvelles ou dont l'image a changé sont calculées, au scan suivant et après chaque export. Taguer, renommer ou déplacer une
  photo ne refait rien ;
- l'avancement est dans la bulle **Index**, en bas du menu, avec **Arrêter l'analyse**. Arrêtée, ou GalWin fermé, elle reprend où elle en était au lancement suivant.

Tant que cette analyse n'a jamais été lancée, rien n'est signalé, et Trier et grouper le rappelle.

## Dans l'atelier

- **Trier et grouper** : la vignette porte « Déjà là ? ».
- **Retoucher** : un encadré « Peut-être déjà dans la bibliothèque » donne le dossier de la photo trouvée.

Un clic montre les deux photos côte à côte, jusqu'à quatre photos ressemblantes, et **Mettre de côté**. Une photo mise de côté n'est plus signalée.
Les photos de l'atelier ne sont pas comparées entre elles.

## Dans la bibliothèque

![Doublons : les photos qui se ressemblent, deux par deux](./img/doublons.webp)

**Bibliothèque › Doublons** (`#/doublons`) montre les photos qui se ressemblent, deux par deux, les plus ressemblantes d'abord : dossier, date,
dimensions, poids, tags et favori. « Même image » : seules les métadonnées diffèrent. Un clic ouvre la photo en grand.

**Ressemblance minimale**, en haut de l'écran, règle la sensibilité, de 40 à 95 % (60 % au départ) : plus haut, moins de paires et moins de fausses ;
plus bas, on retrouve aussi les recadrages forts et les secondes numérisations. Rien n'est recalculé, et le réglage est gardé sur ce PC. L'alerte de
l'atelier n'en dépend pas.

Pour chaque paire :

- **Supprimer celle-ci** : la photo va à la [corbeille](bibliotheque.md#corbeille), avec son RAW et son XMP. Ses tags et son favori ne passent pas à
  l'autre ;
- **Pas un doublon** : la paire n'est plus proposée, même si les photos sont renommées, déplacées ou taguées. Pour des copies exactes, la réponse vaut
  pour toutes les copies de cette image.

Les deux s'annulent aussitôt dans le bandeau ; une suppression, plus tard, depuis la corbeille. Trois photos semblables donnent trois paires. Une copie
faite avec « Dupliquer » pour recadrer autrement est proposée elle aussi.

## Fonctionnement

- **Empreinte** : [SSCD](https://github.com/facebookresearch/sscd-copy-detection), un modèle de détection de copies (Meta, licence MIT), par OpenCV, sur
  le processeur. Le modèle (98 Mo) est téléchargé de Hugging Face à la première analyse et vérifié par son SHA-256.
- **Seuil** : `THRESHOLD` (`app/duplicates/service.py`), 0,40, pour l'atelier ; c'est aussi le minimum du réglage de l'écran Doublons. Il a été réglé sur 1 000 photos publiques modifiées artificiellement (recadrage, rotation,
  noir et blanc, seconde numérisation simulée) : plus de 99 % retrouvées, sans fausse alerte. Il reste à vérifier sur de vraies photos ; deux photos
  d'une même rafale peuvent être signalées.
- **Images unies** (ciel, page blanche) : pas d'empreinte, elles se ressembleraient toutes.
- **Stockage** : `state/duplicates/prints.db`, environ 2 Ko par photo. Il se recalcule : ni sauvegardé, ni copié sur le serveur, et peut être supprimé
  GalWin fermé (la prochaine mise à jour de l'index refait tout). Les « Pas un doublon » sont à part, dans `refused.db`, sur ce PC seulement : ne pas
  le supprimer.
