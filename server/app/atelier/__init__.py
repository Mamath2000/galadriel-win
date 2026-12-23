"""Atelier d'import : zone de travail entre la boîte d'arrivée et la bibliothèque, faite de **fichiers**.

Aucune table en base : chaque photo a un JSON à côté d'elle (réglages, tags, état), les groupes et l'ordre de leurs
photos sont dans `plan.json` à la racine de l'atelier.

```
GALADRIEL_ATELIER/
  plan.json                 # groupes et leurs options, photos dans l'ordre (`<lot>/<nom de base>`)
  2026-11 - Vacances/       # un lot : mois de prise de vue et dossier de la boîte d'arrivée
    20261128_140512.jpg
    20261128_140512.dng     # RAW de même nom de base : même photo
    20261128_140512.json    # JSON de la photo
```

- `groups` : date partielle, groupe, chemin `<YYYY>/<YYYY-MM-DD - Label>` et plan ;
- `files` : JSON d'une photo, lecture / écriture atomique des fichiers de l'atelier ;
- `values` : date, lieu, tags et EXIF d'une photo, entre ses saisies, son groupe et l'EXIF d'origine ;
- `inbox` : ouverture d'un lot (boîte d'arrivée → atelier) ; `api` : routes `/api/atelier`.
"""

from .files import Atelier, Inherited, InvalidFile, PhotoEntry, PhotoFile, PhotoState, Source, write_json_atomic
from .groups import Group, PartialDate, PhotoTag, Plan, RetouchOptions, check_photo_key, merge_tags

__all__ = [
    "Atelier",
    "Group",
    "Inherited",
    "InvalidFile",
    "PartialDate",
    "PhotoEntry",
    "PhotoFile",
    "PhotoState",
    "PhotoTag",
    "Plan",
    "RetouchOptions",
    "Source",
    "check_photo_key",
    "merge_tags",
    "write_json_atomic",
]
