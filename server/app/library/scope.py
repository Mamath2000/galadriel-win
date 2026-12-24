"""Ce qu'un partage ouvre de la bibliothèque (homelab#426, #427). Un compte de l'instance, lui, la voit en entier, quel
que soit son rôle (homelab#460) : pour n'en montrer qu'une partie, on fait un partage.

Le filtre est appliqué **côté serveur** à chaque requête qui touche des photos : listes, comptes (années, mois,
dossiers, tags), recherche, détail, miniature, image. Une photo hors périmètre n'est ni listée ni comptée ni
atteignable en devinant son identifiant (404, comme si elle n'existait pas).

Périmètre = les photos de certains dossiers (sous-dossiers compris) **et** celles qui portent certains tags.
"""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import Request
from sqlalchemy import and_, exists, false, or_, select
from sqlalchemy.orm import Session, aliased

from ..db.models import Folder, Photo, PhotoTag, Tag, TagCategory


def _like_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@dataclass(frozen=True)
class Scope:
    """`restricted` faux : tout est visible. Sinon, les photos des dossiers `folder_ids` (sous-dossiers compris) et
    celles qui portent l'un des tags `tag_ids`."""

    restricted: bool = False
    folder_ids: tuple[int, ...] = ()
    tag_ids: tuple[int, ...] = ()
    hide_gps: bool = False  # partage : ni coordonnées GPS dans les réponses, ni dans les fichiers servis
    hide_people: bool = False  # partage : aucun tag de personne, ni dans les réponses, ni dans les fichiers servis
    allow_download: bool = False  # partage : téléchargement des JPEG autorisé (jamais les RAW ni les originaux)

    def tags(self) -> list:
        """Condition sur `Tag` : les tags que l'on peut nommer."""
        return [Tag.category != TagCategory.PERSON] if self.hide_people else []

    @property
    def empty(self) -> bool:
        return self.restricted and not self.folder_ids and not self.tag_ids

    def condition(self, s: Session):
        """Condition SQL sur `Photo`, ou None quand tout est visible."""
        if not self.restricted:
            return None
        parts = []
        if self.folder_ids:
            roots = list(s.scalars(select(Folder.rel_path).where(Folder.id.in_(self.folder_ids))))
            if "" in roots:
                return None  # la racine : toute la bibliothèque
            if roots:
                under = [Folder.rel_path.like(f"{_like_escape(r)}/%", escape="\\") for r in roots]
                sub = select(Folder.id).where(or_(Folder.id.in_(self.folder_ids), *under))
                parts.append(Photo.folder_id.in_(sub))
        if self.tag_ids:
            pt = aliased(PhotoTag)  # alias : la condition sert aussi dans des requêtes qui joignent déjà `photo_tag`
            parts.append(exists().where(pt.photo_id == Photo.id, pt.tag_id.in_(self.tag_ids)))
        return or_(*parts) if parts else false()

    def where(self, s: Session) -> list:
        """La condition sous forme de liste, à passer à `.where(*scope.where(s))`."""
        cond = self.condition(s)
        return [] if cond is None else [cond]

    def sees(self, s: Session, photo_id: int) -> bool:
        cond = self.condition(s)
        if cond is None:
            return True
        return s.scalar(select(Photo.id).where(Photo.id == photo_id, cond)) is not None

    def sees_folder(self, s: Session, folder_id: int) -> bool:
        """Le dossier (sous-dossiers compris) contient au moins une photo visible."""
        cond = self.condition(s)
        if cond is None:
            return True
        f = s.get(Folder, folder_id)
        if f is None:
            return False
        if f.rel_path:
            sub = select(Folder.id).where(
                or_(Folder.id == f.id, Folder.rel_path.like(f"{_like_escape(f.rel_path)}/%", escape="\\"))
            )
            inside = Photo.folder_id.in_(sub)
        else:
            inside = Photo.id.is_not(None)
        return s.scalar(select(Photo.id).where(and_(inside, cond)).limit(1)) is not None


EVERYTHING = Scope()


def request_scope(request: Request) -> Scope:
    """Le périmètre de la requête : celui d'un partage ouvert (posé par sa garde), sinon toute la bibliothèque pour un
    compte de l'instance, et rien pour personne (la garde exige déjà une session)."""
    shared = getattr(request.state, "scope", None)
    if shared is not None:
        return shared
    return EVERYTHING if getattr(request.state, "user", None) is not None else Scope(restricted=True)
