---
title: Base de données
description: Index de la bibliothèque - schéma, dates avec précision et source, albums, sauvegarde et reconstruction
sidebar_position: 3
---

# Base de données

Galadriel a **trois bases**, chacune avec son schéma et son arbre de migrations Alembic
([Architecture multi-instance](architecture.md#données)) :

| Base | Fichier | Contenu |
|---|---|---|
| Commune (`core`) | `GALADRIEL_CONSOLE_DATA/core.db` | Registre des instances, comptes, sessions, navigateurs connus, e-mails (file et journal) et liens à usage unique, gestionnaires, réglages et journal de la console |
| GeoNames (`geo`) | `GALADRIEL_CONSOLE_DATA/geonames/geonames.db` | Lieux GeoNames, communs à toutes les instances, voir [Lieux GeoNames](atelier.md#lieux-geonames) |
| Instance (`instance`) | `GALADRIEL_INSTANCES/<id>/state/galadriel.db` | Index de la bibliothèque de l'instance, albums, favoris, partages, journal des opérations, audit |

Le reste de cette page décrit la base d'instance. Elle est un **index reconstructible** de la bibliothèque : les fichiers (et leurs métadonnées XMP / EXIF) restent
la référence. On peut la supprimer et la reconstruire par un rescan ; seuls les albums et les favoris, qui n'existent
que dans la base, passent par une sauvegarde JSON.

Les trois bases sont en SQLite ; le code n'utilise aucune fonction propre à SQLite et reste portable vers PostgreSQL.
Accès par SQLAlchemy 2, schémas versionnés par Alembic.

## Schéma

```mermaid
erDiagram
    folder ||--o{ folder : parent
    folder ||--o{ photo : contient
    photo ||--o{ photo_tag : ""
    tag ||--o{ photo_tag : ""
    album ||--o{ album_tag : ""
    tag ||--o{ album_tag : ""
    photo ||--o| favorite : ""
```

| Table | Contenu |
|---|---|
| `folder` | Arborescence de la bibliothèque : `rel_path` (relatif, séparateur `/`, `""` = racine), `name`, `parent_id` |
| `photo` | Une photo : `uid` (hash du chemin relatif, identifiant exposé par l'API), `rel_path`, `folder_id`, taille, `mtime_ns` et `sidecar_mtime_ns` (rescan incrémental), `raw_path` (RAW associé), dimensions, date, `description`, `place`, `lat` / `lon`, `search_text` (texte de [recherche](bibliotheque.md#recherche) normalisé) |
| `tag` | `name` et `category` (`theme`, `place`, `person`) ; unique par catégorie. Les personnes sont des tags (les visages reconnus par GalWin sont dans une base à part, voir [Personnes](personnes.md)) |
| `photo_tag` | Lien photo ↔ tag |
| `album` | `name`, `match` (`all` : tous les tags, `any` : l'un d'eux), période facultative `date_from` / `date_to` |
| `album_tag` | Tags demandés par un album |
| `favorite` | Photos favorites, avec la date d'ajout |

Index : (`year`, `month`) pour les comptes, (`taken_at`, `id`) pour le défilement par curseur, (`folder_id`,
`taken_at`) pour les dossiers, (`tag_id`, `photo_id`) pour les tags.

## Date de prise de vue

Beaucoup de photos anciennes ne sont datées qu'à l'année. Chaque date porte donc une **précision** et une **source** :

| Colonne | Valeurs |
|---|---|
| `date_precision` | `year`, `month`, `day`, `time` ; vide = date inconnue |
| `date_source` | `exif`, `path` (déduite du nom de dossier ou de fichier), `manual` (saisie), `unknown` |
| `taken_at` | Début de la période connue, heure locale sans fuseau (comme l'EXIF) : « 1985 » → `1985-01-01 00:00` |
| `year`, `month` | Renseignés jusqu'à la précision connue : « 1985 » → `year = 1985`, `month` vide |

`year` et `month` sont des colonnes à part pour que les comptes par décennie, année et mois soient de simples
`GROUP BY`, portables et indexés. Des contraintes `CHECK` refusent une date incohérente (année sans précision, mois
hors 1..12, etc.).

## Albums

Un album est **une règle sur des tags**, rien d'autre : tous les tags demandés ou l'un d'eux, limités à une période
si elle est donnée. La règle est évaluée à chaque requête : une photo qui reçoit les bons tags entre dans l'album sans
rien toucher à l'album. Une photo datée moins précisément que la période (« 1985 » pour un album de juillet 1985)
n'y entre pas.

## Sauvegarde et reconstruction

Les albums et les favoris s'exportent en JSON, avec des clés stables d'une base à l'autre : noms de tags et chemins
relatifs, jamais les identifiants internes.

```json
{
  "version": 1,
  "exported_at": "2026-11-28T15:00:11",
  "albums": [
    {"name": "Communions", "match": "any", "date_from": null, "date_to": null,
     "tags": [{"category": "theme", "name": "Communion"}]}
  ],
  "favorites": [{"path": "1977/1977 - Vacances/1977 - Vacances_004.jpg", "created_at": "2026-11-28T14:12:03"}]
}
```

| Commande | Effet |
|---|---|
| `make db-export [OUT=fichier]` | Exporte albums et favoris de l'instance `INSTANCE` (par défaut dans `instances/<id>/state/backups/`) |
| `make db-import IN=fichier` | Réimporte : albums remplacés par nom, favoris rattachés par chemin (les photos absentes de l'index sont comptées et ignorées) |
| `make db-rebuild` | Sauvegarde, vide la base de l'instance, la recrée, rescanne la bibliothèque ([scan](bibliotheque.md)), puis réimporte la sauvegarde |

Dans le conteneur : `python -m app.db export|import|rebuild --instance <id>` (même effet).

## Migrations

Les migrations des trois bases sont appliquées au démarrage de l'API (`make db-upgrade` pour le faire à la main) ;
`make db-check [SCHEMA=core|geo|instance]` vérifie que les modèles et les fichiers de migration concordent.

:::note Une migration par changement de schéma
Chaque changement des modèles ajoute une migration, appliquée au démarrage : une base existante se met à jour sans
être recréée, albums et favoris compris.

```bash
make db-revision SCHEMA=instance MSG="lieux récents"   # génère la migration depuis les modèles (à relire)
make db-check                                         # modèles et migrations concordent
```

Jusqu'au 2026-11-29, la migration initiale était régénérée à chaque changement ; depuis les lieux GeoNames
(homelab#414), les migrations se suivent. Le passage à trois bases (homelab#457, 2026-12-15) est reparti d'un schéma
initial par base : une base antérieure ne se migre pas, elle se reconstruit (rescan, puis `make db-import`).
:::
