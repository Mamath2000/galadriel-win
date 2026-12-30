"""Droits par rôle (homelab#460), décidés sur le motif de la route (`/api/library/photos/{uid}`), jamais sur l'adresse
brute.

**Tout ce qui n'est pas classé ici est refusé, propriétaire compris** : une nouvelle route doit recevoir un niveau
explicite, et `tests/test_auth_policy.py` échoue tant qu'une route de l'API n'est pas classée.

Niveaux :
  public    sans session : santé, connexion, état de l'authentification, lien reçu par e-mail, lien de partage
  totp, enroll  une connexion en attente (homelab#419) : du code, ou de l'activation de la double authentification. Une
            session en attente n'ouvre que la route de son étape, et une session complète n'ouvre pas celles-ci
  leaving   se déconnecter : une session, complète ou en attente
  session   tout compte connecté : son compte, son mot de passe, ses sessions
  shared    un partage : la garde du partage décide (compte nommé, propriétaire ou cookie d'un lien secret)
  station   le PC GalWin (homelab#507) : son jeton de poste (`Authorization: Bearer`), ou la session du propriétaire ;
            l'archive, le transfert de la boîte d'arrivée, l'appairage (et se délier, homelab#518), le scan après
            publication et la gestion des partages (homelab#519), rien d'autre
  reader    consultation de la bibliothèque : tous les rôles
  operator  écritures de la bibliothèque, albums, corbeille, originaux, atelier d'import : opérateur et propriétaire
  owner     utilisateurs, paramètres, état et journal de l'instance, partages : propriétaire seulement

Chaque rôle a les droits du précédent : lecteur (`reader`), opérateur (`operator`), propriétaire (`owner`).

Rôle du processus (homelab#509, `Settings.role`) : le serveur (`viewer`) n'a pas les routes de `EDITOR_ONLY`, qui ne
sont pas montées (404) : atelier, opérations sur les fichiers, écritures de métadonnées, favoris, albums. Elles
n'existent que dans le moteur local de GalWin (`editor`). Le classement par rôle de compte ci-dessous vaut pour les
deux.

La gestion des instances n'est pas ici : elle appartient à la console, une autre application (docs/architecture.md).
"""

from __future__ import annotations

from typing import Literal

Level = Literal["public", "totp", "enroll", "leaving", "session", "shared", "station", "reader", "operator", "owner"]

# Rôles (`UserProfile`), du moins au plus de droits ; un rôle inconnu n'en a aucun.
ROLES = ("reader", "operator", "owner")

# (méthode, motif de route) -> niveau
ROUTES: dict[tuple[str, str], Level] = {}


def _add(level: Level, methods: str, *patterns: str) -> None:
    for pattern in patterns:
        for method in methods.split(","):
            ROUTES[(method, pattern)] = level


_add("public", "GET", "/api/health", "/api/auth/status")
_add("public", "POST", "/api/auth/login")
# Mot de passe oublié et liens reçus par e-mail (homelab#458) : le jeton du lien fait foi, essais limités par adresse.
_add("public", "POST", "/api/auth/forgot", "/api/auth/link", "/api/auth/link/password")

# Clés d'accès (homelab#419) : la clé signe un défi à usage unique ; demandes limitées par adresse.
_add("public", "POST", "/api/auth/passkey", "/api/auth/passkey/options")

# Double authentification (homelab#419) : étapes de connexion, puis « Mon compte ».
_add("totp", "POST", "/api/auth/totp")
_add("enroll", "POST", "/api/auth/enroll/setup", "/api/auth/enroll/enable")

_add("leaving", "POST", "/api/auth/logout")
_add("session", "POST", "/api/account/password")
_add("session", "GET", "/api/auth/me", "/api/account/sessions", "/api/account/security")
_add("session", "DELETE", "/api/account/sessions/{session_id}", "/api/account/devices/{trusted_id}")
_add("session", "POST", "/api/auth/trust")
_add("session", "POST", "/api/account/totp/setup", "/api/account/totp/enable", "/api/account/totp/disable")
_add("session", "GET,POST", "/api/account/passkeys")
_add("session", "POST", "/api/account/passkeys/options")
_add("session", "DELETE", "/api/account/passkeys/{passkey_id}")

# Partages (homelab#426, #427). L'ouverture d'un lien secret est publique : le jeton est dans le corps, le mot de passe
# et la limitation des essais sont contrôlés par la route. Les routes `/api/shared/{id}/*` laissent la garde du
# partage décider (compte nommé, propriétaire, cookie d'un lien) ; elles ne font que lire, sauf l'import ci-dessous.
_add("public", "POST", "/api/shared/open")
_add(
    "shared",
    "GET",
    *(
        f"/api/shared/{{share_id}}/{part}"
        for part in (
            "info",
            "summary",
            "years",
            "years/{year}",
            "photos",
            "photos/{uid}",
            "photos/{uid}/thumb/{size}",
            "photos/{uid}/image",
            "photos/{uid}/video",
            "photos/{uid}/download",
            "folders",
            "folders/{folder_id}",
            "tags",
            "search",
        )
    ),
)
# Copie de photos d'un partage dans sa propre boîte d'arrivée (homelab#461) : la garde du partage donne l'accès, la
# route n'accepte que le propriétaire d'une autre instance, et seulement si le partage autorise le téléchargement.
_add("shared", "POST", "/api/shared/{share_id}/import")
_add("reader", "GET", "/api/shares/mine")
# Gestion des partages : le propriétaire, ou son PC GalWin (homelab#519), qui crée les partages sur le serveur sans
# redemander le mot de passe. Contrepartie acceptée : un jeton de poste volé permettrait d'ouvrir des liens ; le retrait
# du poste le révoque. Un lecteur ou un opérateur n'y a jamais accès.
_add("station", "GET,POST", "/api/shares")
_add("station", "GET", "/api/shares/choices")
_add("station", "POST", "/api/shares/preview", "/api/shares/recipient")
_add("station", "GET,PATCH,DELETE", "/api/shares/{share_id}")
_add("station", "GET,POST,DELETE", "/api/shares/{share_id}/secret")  # GET : le lien réaffiché (homelab#520)

# Préférences d'e-mail du propriétaire : photos en attente dans la boîte d'arrivée (homelab#472).
_add("owner", "PUT", "/api/account/notifications")

# Synchro du téléphone (homelab#471) : opérateur pour son téléphone et ses partages.
_add("operator", "GET", "/api/sync")
_add("operator", "POST,DELETE", "/api/sync/pairing")
_add("operator", "DELETE", "/api/sync/devices/{device_id}", "/api/sync/folders/{sync_folder}")
_add("operator", "POST", "/api/sync/folders/{sync_folder}/accept")

# PC GalWin du propriétaire (homelab#507) : appairage (jeton de poste), état, « traiter maintenant ». Le délai
# demande la session du propriétaire.
_add("station", "GET", "/api/sync/station")
_add("station", "POST", "/api/sync/station/pair", "/api/sync/station/process")
_add("station", "DELETE", "/api/sync/station")  # le PC se délie lui-même (homelab#518)
_add("station", "GET", "/api/sync/station/files")
_add("station", "POST", "/api/sync/station/aside")  # vers la corbeille de 30 jours, jamais supprimé
_add("owner", "PATCH", "/api/sync/station")

# Paramètres de l'instance : synchro de tous les téléphones, état et journal.
_add("owner", "GET,PUT", "/api/settings/sync")
_add("owner", "GET,PUT", "/api/settings/security")  # double authentification obligatoire (homelab#419)
_add("owner", "GET", "/api/settings/status", "/api/settings/log")

_add("owner", "GET,POST", "/api/users")
_add("owner", "POST", "/api/users/{user_id}/send-link", "/api/users/{user_id}/reset-2fa")
_add("owner", "PATCH,DELETE", "/api/users/{user_id}")

# Archive envoyée par GalWin (homelab#507) : originaux et RAW du PC du propriétaire, en ajout seulement.
_add("station", "POST", "/api/archive/check")
_add("station", "PUT", "/api/archive/files")

# Consultation : lecture seule, ouverte à tous les rôles.
_add(
    "reader",
    "GET",
    "/api/library/albums",
    "/api/library/albums/{album_id}",
    "/api/library/folders",
    "/api/library/folders/{folder_id}",
    "/api/library/map",
    "/api/library/map/folders",
    "/api/library/photos",
    "/api/library/photos/{uid}",
    "/api/library/photos/{uid}/image",
    "/api/library/photos/{uid}/video",
    "/api/library/photos/{uid}/thumb/{size}",
    "/api/library/scan",
    "/api/library/search",
    "/api/library/summary",
    "/api/library/tags",
    "/api/library/years",
    "/api/library/years/{year}",
    "/api/library/undated",
)

# Scan de la bibliothèque : le poste GalWin le demande après une publication (homelab#508), le propriétaire aussi.
_add("station", "POST", "/api/library/scan")
_add("owner", "GET", "/api/library/scan/report")  # nomme aussi les photos retirées
# Publication de la bibliothèque (homelab#508), dans le moteur local de GalWin : aperçu, préparation, fin.
_add("owner", "GET", "/api/library/publish", "/api/library/publish/photos")
_add("owner", "POST", "/api/library/publish/prepare", "/api/library/publish/done")

# Écritures de la bibliothèque et fichiers d'origine : opérateur.
_add("operator", "GET", "/api/library/photos/{uid}/original")
_add(
    "operator",
    "POST",
    "/api/library/albums",
    "/api/library/albums/preview",
    "/api/library/tags/apply",
    "/api/library/edit",
)
_add("operator", "GET", "/api/library/places")
_add("operator", "PUT,DELETE", "/api/library/albums/{album_id}")
_add("operator", "PATCH", "/api/library/photos/{uid}")
_add("operator", "PUT,DELETE", "/api/library/photos/{uid}/favorite")

# Opérations sur les fichiers (dossiers, ordre, corbeille, annulation) et leur journal : opérateur (homelab#421-423).
_add("operator", "GET", "/api/library/ops")
_add("operator", "POST", "/api/library/ops", "/api/library/ops/preview")
_add("operator", "POST", "/api/library/ops/{op_id}/undo", "/api/library/ops/{op_id}/undo/preview")

# Écran « Modifier le dossier » (homelab#533) : tout enregistré, ou annulé, en une fois.
_add("operator", "GET", "/api/library/folder-edit/{folder_id}")
_add(
    "operator",
    "POST",
    "/api/library/folder-edit",
    "/api/library/folder-edit/names/preview",
    "/api/library/folder-edit/preview",
    "/api/library/folder-edit/undo",
)

# Corbeille : la consulter, comme le journal ; la vider est définitif, donc au propriétaire.
_add("operator", "GET", "/api/library/trash", "/api/library/trash/{op_id}/{uid}/thumb/{size}")
_add("owner", "POST", "/api/library/trash/empty")

# Personnes sur les photos : opérateur (il nomme les visages, ce qui écrit des tags dans les photos).
_add(
    "operator",
    "GET",
    "/api/people",
    "/api/people/atelier/{uid}",
    "/api/people/excluded",
    "/api/people/faces/{face_id}/image",
    "/api/people/groups",
    "/api/people/groups/{group_id}/cut",
    "/api/people/job",
    "/api/people/persons/{person_id}",
    "/api/people/photos/{uid}",
    "/api/people/review",
)
_add(
    "operator",
    "POST",
    "/api/people/actions",
    "/api/people/analyze",
    "/api/people/atelier/{uid}/detect",
    "/api/people/stop",
    "/api/people/undo",
)

# Doublons (homelab#515) : empreintes, et photos de l'atelier peut-être déjà dans la bibliothèque.
_add("operator", "GET", "/api/duplicates/atelier", "/api/duplicates/job", "/api/duplicates/pairs")
_add("operator", "POST", "/api/duplicates/refuse", "/api/duplicates/stop")

# Atelier d'import : opérateur (il manipule les fichiers bruts de la boîte d'arrivée).
_add(
    "operator",
    "GET",
    "/api/atelier/execute",
    "/api/atelier/execute/preview",
    "/api/atelier/groups/{gid}",
    "/api/atelier/inbox",
    "/api/atelier/jobs",
    "/api/atelier/lots",
    "/api/atelier/lots/{lid}",
    "/api/atelier/photos",
    "/api/atelier/photos/{uid}",
    "/api/atelier/photos/{uid}/exif",
    "/api/atelier/photos/{uid}/image",
    "/api/atelier/photos/{uid}/video",
    "/api/atelier/photos/{uid}/thumb",
    "/api/atelier/photos/{uid}/rendered",
    "/api/atelier/places",
    "/api/atelier/plan",
    "/api/atelier/tags",
)
_add(
    "operator",
    "POST",
    "/api/atelier/arrivals",
    "/api/atelier/execute",
    "/api/atelier/groups",
    "/api/atelier/groups/{gid}/check",
    "/api/atelier/groups/{gid}/merge",
    "/api/atelier/groups/{gid}/photos",
    "/api/atelier/groups/{gid}/photos/remove",
    "/api/atelier/groups/{gid}/reset",
    "/api/atelier/groups/{gid}/start",
    "/api/atelier/inbox/analyze",
    "/api/atelier/lots/{lid}/archive",
    "/api/atelier/lots/{lid}/sort-by-date",
    "/api/atelier/photos/discard",
    "/api/atelier/photos/{uid}/detect",
    "/api/atelier/photos/{uid}/duplicate",
    "/api/atelier/places/import",
    "/api/atelier/waiting",
)
_add("operator", "PATCH", "/api/atelier/groups/{gid}", "/api/atelier/photos/{uid}")
_add("operator", "DELETE", "/api/atelier/groups/{gid}")
_add(
    "operator",
    "PUT",
    "/api/atelier/groups/{gid}/order",
    "/api/atelier/lots/{lid}/order",
)

# Routes du seul moteur local de GalWin (homelab#509) : toute modification de la bibliothèque et l'atelier. Le serveur
# ne les monte pas. Albums désactivés : ils n'existent qu'en base, et la publication ne transporte que des fichiers.
EDITOR_ONLY: frozenset[tuple[str, str]] = frozenset(
    {
        key
        for key in ROUTES
        if key[1].startswith(
            (
                "/api/atelier/",
                "/api/duplicates/",
                "/api/people",
                "/api/library/ops",
                "/api/library/folder-edit",
                "/api/library/trash",
                "/api/library/albums",
                "/api/library/publish",
            )
        )
    }
    | {
        ("PATCH", "/api/library/photos/{uid}"),
        ("PUT", "/api/library/photos/{uid}/favorite"),
        ("DELETE", "/api/library/photos/{uid}/favorite"),
        ("POST", "/api/library/tags/apply"),
        ("POST", "/api/library/edit"),
        ("GET", "/api/library/places"),
    }
)

# Ce qu'un compte au mot de passe temporaire peut faire avant de le remplacer.
ALLOWED_BEFORE_PASSWORD_CHANGE = {
    ("GET", "/api/auth/me"),
    ("POST", "/api/account/password"),
}


def level_of(method: str, route: str) -> Level | None:
    """Niveau d'une route, ou None si elle n'est pas classée (donc refusée à tous). HEAD suit GET."""
    method = "GET" if method == "HEAD" else method
    return ROUTES.get((method, route))


def authorize(profile: str, method: str, route: str) -> bool:
    level = level_of(method, route)
    if level is None:
        return False
    if level in ("public", "leaving", "session", "shared"):
        return True
    if level == "station":  # une session : celle du propriétaire seulement (le jeton est vérifié par la garde)
        return profile == "owner"
    return profile in ROLES and ROLES.index(profile) >= ROLES.index(level)
