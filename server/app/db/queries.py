"""Requêtes de base de l'index, portables SQLite / PostgreSQL (aucune fonction de date propre à un moteur)."""

from __future__ import annotations

from datetime import date, datetime, time

from sqlalchemy import Select, and_, func, select
from sqlalchemy.orm import Session

from .models import Album, AlbumMatch, AlbumTag, Photo, PhotoTag


def count_by_year(s: Session) -> list[tuple[int | None, int]]:
    """[(année, nombre)] trié ; `None` = photos sans date."""
    q = select(Photo.year, func.count()).group_by(Photo.year).order_by(Photo.year.is_(None), Photo.year)
    return [(y, n) for y, n in s.execute(q)]


def count_by_month(s: Session, year: int) -> list[tuple[int | None, int]]:
    """[(mois, nombre)] d'une année ; `None` = photos datées de l'année seulement."""
    q = (
        select(Photo.month, func.count())
        .where(Photo.year == year)
        .group_by(Photo.month)
        .order_by(Photo.month.is_(None), Photo.month)
    )
    return [(m, n) for m, n in s.execute(q)]


def count_by_decade(s: Session) -> list[tuple[int, int]]:
    """[(décennie, nombre)] : 1960 regroupe 1960..1969 (division entière portable)."""
    decade = (Photo.year - Photo.year % 10).label("decade")
    q = select(decade, func.count()).where(Photo.year.is_not(None)).group_by(decade).order_by(decade)
    return [(d, n) for d, n in s.execute(q)]


def rule_condition(tag_ids, wanted, match: AlbumMatch, date_from: date | None, date_to: date | None):
    """Condition « la photo suit la règle » : tous les tags (`all`) ou l'un d'eux (`any`), période facultative.

    `tag_ids` : liste d'identifiants ou sous-requête ; `wanted` : leur nombre (entier ou sous-requête scalaire).
    Une photo datée moins précisément que la période (« 1985 » pour juillet 1985) en reste exclue.
    """
    matched = select(PhotoTag.photo_id).where(PhotoTag.tag_id.in_(tag_ids))
    if match is AlbumMatch.ALL:
        matched = matched.group_by(PhotoTag.photo_id).having(func.count(PhotoTag.tag_id) == wanted)
    cond = [Photo.id.in_(matched)]
    if date_from:
        cond.append(Photo.taken_at >= datetime.combine(date_from, time.min))
    if date_to:
        cond.append(Photo.taken_at <= datetime.combine(date_to, time.max))
    return and_(*cond)


def album_condition(album: Album):
    """Condition de la règle d'un album enregistré (ses tags lus en base à chaque requête)."""
    tags = select(AlbumTag.tag_id).where(AlbumTag.album_id == album.id)
    wanted = select(func.count()).select_from(AlbumTag).where(AlbumTag.album_id == album.id).scalar_subquery()
    return rule_condition(tags, wanted, album.match, album.date_from, album.date_to)


def album_photos(album: Album) -> Select[tuple[Photo]]:
    """Photos d'un album, règle évaluée à chaque requête : l'album suit tout seul les tags posés sur les photos."""
    return select(Photo).where(album_condition(album)).order_by(Photo.taken_at.is_(None), Photo.taken_at, Photo.id)
