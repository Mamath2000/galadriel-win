"""API de consultation de la bibliothèque : `/api/library/*`.

Requêtes portables SQLite / PostgreSQL : `GROUP BY` sur `year` / `month`, `ROW_NUMBER() OVER` (SQL standard)
pour les photos de couverture, pagination par curseur sur (`taken_at`, `id`), recherche par `LIKE` sur un texte
normalisé au scan.
"""

from __future__ import annotations

import base64
import logging
import os
import shutil
import threading
from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response
from PIL import Image
from pydantic import BaseModel, Field
from sqlalchemy import Select, and_, bindparam, exists, func, or_, select
from sqlalchemy.orm import Session, joinedload, selectinload

from .. import fsutil
from ..audit import record
from ..db import Database, queries
from ..db.models import Album, AlbumMatch, DatePrecision, Favorite, Folder, Photo, PhotoTag, Tag, TagCategory
from ..images import load_image, orientation_for
from ..video import PositionKept, is_video, media_type, poster, without_position
from . import clusters, folder_meta, search, thumbs, writer
from .exiftool import ExifTool, run_once
from .job import ScanJob
from .scanner import photo_search_text
from .scope import Scope, request_scope

COVERS_PER_YEAR = 4
COVERS_PER_MONTH = 3
SUGGESTIONS = 8
log = logging.getLogger("galadriel.library")

# L'identifiant d'une photo suit son chemin : après un changement d'ordre, la même adresse sert une autre photo.
# Gardé par le navigateur mais revalidé à chaque affichage (ETag, 304).
CACHE = "private, no-cache"  # jamais « public » : l'accès dépend du compte ou du partage
# Formats affichés tels quels par les navigateurs ; les autres (RAW, TIFF) sont développés une fois en JPEG.
BROWSER_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
PREVIEW_SIDE = 2560


def _covers(s: Session, key, where, n: int) -> dict:
    """Jusqu'à `n` photos par valeur de `key`, choisies de façon stable (ordre du hash : un échantillon étalé)."""
    rn = func.row_number().over(partition_by=key, order_by=Photo.uid).label("rn")
    sub = select(key.label("k"), Photo.uid, rn).where(where).subquery()
    out: dict = {}
    for row in s.execute(select(sub.c.k, sub.c.uid).where(sub.c.rn <= n).order_by(sub.c.k, sub.c.rn)):
        out.setdefault(row.k, []).append(row.uid)
    return out


def _cursor_encode(key: str, pid: int) -> str:
    return base64.urlsafe_b64encode(f"{key}|{pid}".encode()).decode().rstrip("=")


def _cursor_decode(cursor: str) -> tuple[str, int]:
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
        key, pid = raw.rsplit("|", 1)
        return key, int(pid)
    except ValueError:
        raise HTTPException(422, "curseur invalide") from None


def _photo_item(p: Photo) -> dict:
    return {
        "uid": p.uid,
        "name": p.rel_path.rsplit("/", 1)[-1],  # nom du fichier (ordre d'un dossier, homelab#422)
        "taken_at": p.taken_at.isoformat() if p.taken_at else None,
        "precision": p.date_precision.value if p.date_precision else None,
        "width": p.width,
        "height": p.height,
        "folder_id": p.folder_id,
        "folder": p.folder.name,
        "place": p.place,
        "video": is_video(p.rel_path),
    }


def _view_filters(place: bool, imprecise: bool, favorites: bool) -> list:
    """Filtres de la chronologie, partagés par la liste de photos et les comptes d'une année.

    - `place` : un lieu saisi ou des coordonnées GPS ;
    - `imprecise` : date connue à l'année ou au mois seulement (« date à préciser ») ;
    - `favorites` : photos favorites.
    """
    cond = []
    if place:
        cond.append(or_(Photo.place.is_not(None), Photo.lat.is_not(None)))
    if imprecise:
        cond.append(Photo.date_precision.in_([DatePrecision.YEAR, DatePrecision.MONTH]))
    if favorites:
        cond.append(exists().where(Favorite.photo_id == Photo.id))
    return cond


def _in_box(box: clusters.Box):
    lon = (
        Photo.lon.between(box.west, box.east)
        if box.west <= box.east
        else or_(Photo.lon >= box.west, Photo.lon <= box.east)
    )
    return and_(Photo.lat.between(box.south, box.north), lon)


def _box(text: str) -> clusters.Box:
    try:
        return clusters.Box.parse(text)
    except ValueError:
        raise HTTPException(422, "zone invalide : sud,ouest,nord,est attendus") from None


def _page(s: Session, q: Select, cursor: str | None, limit: int, sort: str = "date") -> dict:
    """Une page de photos ; `next` reprend après la dernière.

    Tri `date` : datées d'abord (taken_at, id), puis sans date (id). Tri `name` : chemin relatif (rel_path, id).
    """
    if cursor:
        key, pid = _cursor_decode(cursor)
        if sort == "name":
            q = q.where(or_(Photo.rel_path > key, and_(Photo.rel_path == key, Photo.id > pid)))
        elif not key:
            q = q.where(Photo.taken_at.is_(None), Photo.id > pid)
        else:
            try:
                when = datetime.fromisoformat(key)
            except ValueError:
                raise HTTPException(422, "curseur invalide") from None
            q = q.where(
                or_(Photo.taken_at > when, and_(Photo.taken_at == when, Photo.id > pid), Photo.taken_at.is_(None))
            )
    order = (Photo.rel_path, Photo.id) if sort == "name" else (Photo.taken_at.is_(None), Photo.taken_at, Photo.id)
    items = list(s.scalars(q.options(joinedload(Photo.folder)).order_by(*order).limit(limit + 1)))
    nxt = None
    if len(items) > limit:
        last = items[limit - 1]
        key = last.rel_path if sort == "name" else (last.taken_at.isoformat() if last.taken_at else "")
        nxt = _cursor_encode(key, last.id)
    return {"items": [_photo_item(p) for p in items[:limit]], "next": nxt}


class _Skip:
    """Remplace le routeur pour les routes absentes d'un partage : le décorateur laisse la fonction telle quelle."""

    def _noop(self, *args, **kwargs):
        return lambda fn: fn

    get = post = put = patch = delete = _noop


def in_folder(s: Session, folder_id: int):
    """Condition « dans ce dossier ou ses sous-dossiers » ; None pour la racine (toute la bibliothèque)."""
    f = s.get(Folder, folder_id)
    if f is None:
        raise HTTPException(404, "dossier introuvable")
    if not f.rel_path:
        return None  # racine : toute la bibliothèque
    sub = select(Folder.id).where(or_(Folder.id == f.id, Folder.rel_path.like(f"{f.rel_path}/%")))
    return Photo.folder_id.in_(sub)


# Tout champ où un logiciel peut écrire le nom d'une personne : mots-clés (à plat ou en arbre), personnes et cadres de
# visage. Vidés en entier plutôt que triés : un nom oublié dans l'un d'eux serait diffusé.
PEOPLE_FIELDS = (
    "XMP-dc:Subject",
    "XMP-lr:HierarchicalSubject",
    "XMP-lr:WeightedFlatSubject",
    "XMP-digiKam:TagsList",
    "XMP-microsoft:LastKeywordXMP",
    "XMP-microsoft:LastKeywordIPTC",
    "XMP-MP:all",
    "XMP-MP1:all",
    "XMP-mwg-rs:all",
    "XMP-mwg-kw:all",
    "XMP-iptcExt:PersonInImage",
    "XMP-iptcExt:PersonInImageWDetails",
    "XMP-iptcExt:ImageRegion",
    "XMP-getty:Personality",
    "XMP-mediapro:People",
    "XMP-mediapro:CatalogSets",
    "XMP-acdsee:all",
    "XMP-acdsee-rs:all",
    "XMP-pdf:Keywords",
    "IPTC:Keywords",
    "EXIF:XPKeywords",
    "Photoshop:IPTCDigest",
)


def strip_private(src: Path, out: Path, *, gps: bool, keep_tags: list[tuple[TagCategory, str]] | None) -> None:
    """Copie de `src`, écrite de façon atomique, sans la référence à l'original (chemin dans l'archive, homelab#521),
    sans aucune coordonnée GPS (`gps`) et sans aucun nom de personne : `keep_tags`, les autres tags de la photo, sont
    alors les seuls mots-clés du fichier. `None` : mots-clés gardés."""
    args = ["-XMP-xmpMM:DerivedFrom="]
    if gps:
        args += ["-GPS:all=", "-XMP-exif:GPS*="]
    if keep_tags is not None:
        kept = {
            "XMP-dc:Subject": [n for _, n in keep_tags],
            "XMP-lr:HierarchicalSubject": [writer.hierarchical(c, n) for c, n in keep_tags],
        }
        if src.suffix.lower() in (".jpg", ".jpeg"):  # l'IPTC n'existe que là
            kept["IPTC:Keywords"] = kept["XMP-dc:Subject"]
        for f in PEOPLE_FIELDS:  # `=` répété : la liste entière est remplacée
            args += [f"-{f}={v}" for v in kept.get(f) or [""]]
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(f"{out.stem}.tmp{out.suffix}")
    shutil.copyfile(src, tmp)
    try:
        run_once(["-q", "-m", "-overwrite_original", *args, str(tmp)], timeout=60)
        fsutil.replace(tmp, out)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _etag(st: os.stat_result) -> str:
    return f'"{st.st_mtime_ns:x}-{st.st_size:x}"'


def _file(path: Path, request: Request, media_type: str | None = None, filename: str | None = None) -> Response:
    st = path.stat()
    # Vary : l'identifiant d'une photo est l'empreinte de son chemin relatif, donc deux instances peuvent donner la même
    # adresse à deux photos différentes. Le cache du navigateur ne doit pas servir celle d'une autre session.
    headers = {"Cache-Control": CACHE, "ETag": _etag(st), "Vary": "Cookie"}
    if headers["ETag"] in request.headers.get("if-none-match", ""):
        return Response(status_code=304, headers=headers)
    return FileResponse(path, media_type=media_type, headers=headers, filename=filename)


class TagRef(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    category: TagCategory = TagCategory.THEME


class TagRequest(BaseModel):
    uids: list[str] | None = Field(None, max_length=writer.MAX_PHOTOS)
    folder: int | None = None
    add: list[TagRef] = []
    remove: list[TagRef] = []


def _proposal(lo: datetime, hi: datetime) -> str:
    """Date à proposer pour un dossier dont les photos datées vont de `lo` à `hi` : la précision commune à toutes."""
    if (lo.year, lo.month, lo.day) == (hi.year, hi.month, hi.day):
        return lo.strftime("%Y-%m-%d")
    if (lo.year, lo.month) == (hi.year, hi.month):
        return lo.strftime("%Y-%m")
    return str(lo.year)


class BatchEdit(BaseModel):
    """Date et lieu de plusieurs photos ou d'un dossier entier : absent = inchangé, `null` ou "" = effacé."""

    uids: list[str] | None = Field(None, max_length=writer.MAX_PHOTOS)
    folder: int | None = None
    direct: bool = Field(False, description="avec `folder` : ce dossier seulement, sans ses sous-dossiers")
    date: str | None = Field(None, description="AAAA, AAAA-MM, AAAA-MM-JJ ou AAAA-MM-JJ HH:MM")
    place: str | None = Field(None, max_length=255)
    keep_dates: bool = Field(True, description="ne pas toucher aux photos qui ont déjà une date")
    keep_places: bool = Field(False, description="ne pas toucher aux photos qui ont déjà un lieu")


class PhotoEdit(BaseModel):
    """Champs modifiés d'une photo : absent = inchangé, `null` ou "" = effacé."""

    date: str | None = Field(None, description="AAAA, AAAA-MM, AAAA-MM-JJ ou AAAA-MM-JJ HH:MM")
    place: str | None = Field(None, max_length=255)
    description: str | None = Field(None, max_length=2000)
    lat: float | None = Field(None, ge=-90, le=90, description="latitude ; avec `lon`, `null` = effacer les deux")
    lon: float | None = Field(None, ge=-180, le=180)
    rotate: Literal[0, 90, 180, 270] | None = Field(
        None, description="rotation horaire (degrés) de l'image affichée, par l'orientation EXIF : pixels intacts"
    )
    flip: bool | None = Field(None, description="miroir horizontal, après la rotation")


class AlbumRule(BaseModel):
    """Règle d'un album : des tags existants (tous ou l'un d'eux), période facultative en années."""

    match: AlbumMatch = AlbumMatch.ALL
    tags: list[int] = Field(min_length=1, max_length=20)
    year_from: int | None = Field(None, ge=1800, le=2100)
    year_to: int | None = Field(None, ge=1800, le=2100)


class AlbumBody(AlbumRule):
    name: str = Field(min_length=1, max_length=100)


def _period(rule: AlbumRule) -> tuple[date | None, date | None]:
    if rule.year_from and rule.year_to and rule.year_from > rule.year_to:
        raise HTTPException(422, "période : « de » après « à »")
    return (
        date(rule.year_from, 1, 1) if rule.year_from else None,
        date(rule.year_to, 12, 31) if rule.year_to else None,
    )


def _rule(s: Session, rule: AlbumRule):
    ids = sorted(set(rule.tags))
    found = set(s.scalars(select(Tag.id).where(Tag.id.in_(ids))))
    if found != set(ids):
        raise HTTPException(422, "tag inconnu dans la règle")
    return queries.rule_condition(ids, len(ids), rule.match, *_period(rule))


def _stats(s: Session, cond, covers: int, vis: list | None = None) -> dict:
    vis = vis or []
    count, first, last, folders = s.execute(
        select(
            func.count(), func.min(Photo.year), func.max(Photo.year), func.count(func.distinct(Photo.folder_id))
        ).where(cond, *vis)
    ).one()
    cover = list(s.scalars(select(Photo.uid).where(cond, *vis).order_by(Photo.uid).limit(covers)))
    return {"count": count, "cover": cover, "first_year": first, "last_year": last, "folders": folders}


def _album_out(s: Session, a: Album, vis: list | None = None) -> dict:
    tags = a.tags
    if vis:  # compte restreint : seuls les tags de ses propres photos sont nommés
        seen = set(s.scalars(select(PhotoTag.tag_id).join(Photo, Photo.id == PhotoTag.photo_id).where(*vis)))
        tags = [t for t in a.tags if t.id in seen]
    return {
        "id": a.id,
        "name": a.name,
        "match": a.match.value,
        "year_from": a.date_from.year if a.date_from else None,
        "year_to": a.date_to.year if a.date_to else None,
        "tags": [{"id": t.id, "name": t.name, "category": t.category.value} for t in tags],
        "created_at": a.created_at.isoformat() if a.created_at else None,
        **_stats(s, queries.album_condition(a), 3, vis),
    }


def _photo_item_date(p: Photo | None) -> dict | None:
    if p is None:
        return None
    return {"taken_at": p.taken_at.isoformat(), "precision": p.date_precision.value if p.date_precision else None}


def folder_counts(s: Session, vis: list | None = None):
    """Dossiers, photos directes, photos sous-dossiers compris et nombre de sous-dossiers, en deux requêtes.

    `vis` : conditions de visibilité ; ne sont alors rendus que les dossiers qui contiennent une photo visible."""
    vis = vis or []
    direct = dict(s.execute(select(Photo.folder_id, func.count()).where(*vis).group_by(Photo.folder_id)).all())
    rows = s.execute(select(Folder.id, Folder.parent_id, Folder.rel_path, Folder.name, Folder.uid)).all()
    total = dict.fromkeys((f.id for f in rows), 0)
    parent_of = {f.id: f.parent_id for f in rows}
    for fid, n in direct.items():
        while fid is not None:  # remonte jusqu'à la racine
            total[fid] += n
            fid = parent_of.get(fid)
    if vis:
        rows = [f for f in rows if total[f.id] > 0]
    children = dict.fromkeys((f.id for f in rows), 0)
    for f in rows:
        if f.parent_id is not None and f.parent_id in children:
            children[f.parent_id] += 1
    return rows, direct, total, children


class ImportBody(BaseModel):
    uids: list[str] = Field(min_length=1, max_length=500)


def _parent_rel(rel: str) -> str:
    return rel.rsplit("/", 1)[0] if "/" in rel else ""


def create_router(
    db: Database,
    library: Path,
    thumbs_root: Path,
    previews: Path,
    scan_job: ScanJob | None = None,
    journal: Callable[[str | None, str], writer.Journal] | None = None,
    *,
    prefix: str = "/api/library",
    shared: bool = False,
    deliver: Callable[[Any, str, list[tuple[str, Path]]], dict] | None = None,
) -> APIRouter:
    """`journal(utilisateur, résumé)` : inscrit les modifications de métadonnées au journal des opérations, pour
    pouvoir les annuler (library.ops, homelab#423). `deliver(compte, nom du lot, fichiers)` : dépose une copie dans la
    boîte d'arrivée de l'instance du compte (`hub.Bridge.deliver`, homelab#461)."""
    r = APIRouter(prefix=prefix, tags=["partage" if shared else "bibliothèque"])
    # Partage (homelab#427) : la même consultation, en lecture seule, limitée au périmètre du partage. Les routes qui
    # écrivent, les albums, les originaux et les outils d'administration n'y existent pas (`w` ne les enregistre pas).
    w: Any = _Skip() if shared else r
    preview_lock = threading.Lock()
    video_lock = threading.Lock()  # à part : retirer la position d'une longue vidéo prend du temps

    def scope_of(request: Request) -> Scope:
        return request_scope(request)

    def vis(request: Request, s: Session) -> list:
        """Conditions de visibilité du compte (ou du partage) pour `.where(*vis(request, s))`."""
        return scope_of(request).where(s)

    def journal_for(request: Request, summary: str) -> writer.Journal | None:
        if journal is None:
            return None
        user = getattr(request.state, "user", None)
        return journal(user.username if user else None, summary)

    def get_photo(s: Session, uid: str, request: Request | None = None) -> Photo:
        """La photo, ou 404 : une photo hors périmètre n'existe pas pour ce compte."""
        cond = vis(request, s) if request is not None else []
        p = s.scalar(select(Photo).where(Photo.uid == uid, *cond)) if uid.isalnum() and len(uid) == 16 else None
        if p is None:
            raise HTTPException(404, "photo introuvable")
        return p

    def source_of(p: Photo) -> Path:
        path = (library / p.rel_path).resolve()
        if not path.is_relative_to(library.resolve()) or not path.is_file():
            raise HTTPException(404, "fichier absent de la bibliothèque (rescan nécessaire ?)")
        return path

    @r.get("/summary")
    def summary(request: Request):
        with db.session() as s:
            v = vis(request, s)
            total = s.scalar(select(func.count()).select_from(Photo).where(*v)) or 0
            no_date = s.scalar(select(func.count()).select_from(Photo).where(Photo.year.is_(None), *v)) or 0
            favorites = (
                s.scalar(
                    select(func.count()).select_from(Favorite).join(Photo, Photo.id == Favorite.photo_id).where(*v)
                )
                or 0
            )
            years = s.execute(select(func.min(Photo.year), func.max(Photo.year)).where(*v)).one()
            albums = [
                {"id": a.id, "name": a.name}
                for a in ([] if shared else s.scalars(select(Album).order_by(Album.name)))
                if not v or s.scalar(select(Photo.id).where(queries.album_condition(a), *v).limit(1)) is not None
            ]
        return {
            "total": total,
            "no_date": no_date,
            "favorites": favorites,
            "first_year": years[0],
            "last_year": years[1],
            "albums": albums,
        }

    @r.get("/years")
    def years(request: Request):
        """Années avec leur nombre de photos, la répartition par mois (frise) et 4 photos de couverture."""
        with db.session() as s:
            v = vis(request, s)
            rows = s.execute(
                select(Photo.year, Photo.month, func.count())
                .where(Photo.year.is_not(None), *v)
                .group_by(Photo.year, Photo.month)
            ).all()
            covers = _covers(s, Photo.year, and_(Photo.year.is_not(None), *v), COVERS_PER_YEAR)
        by_year: dict[int, dict] = {}
        for year, month, n in rows:
            y = by_year.setdefault(year, {"year": year, "count": 0, "months": [0] * 12, "undated_month": 0})
            y["count"] += n
            if month:
                y["months"][month - 1] = n
            else:
                y["undated_month"] = n
        return [{**by_year[y], "cover": covers.get(y, [])} for y in sorted(by_year)]

    @r.get("/years/{year}")
    def year_detail(request: Request, year: int, place: bool = False, imprecise: bool = False, favorites: bool = False):
        """Les 12 mois d'une année (nombre et 3 photos de couverture) et les photos datées de l'année seulement.

        Les filtres de la chronologie (`place`, `imprecise`, `favorites`) s'appliquent aux comptes et aux couvertures.
        """
        with db.session() as s:
            v = vis(request, s)
            where = and_(Photo.year == year, *_view_filters(place, imprecise, favorites), *v)
            if s.scalar(select(Photo.id).where(Photo.year == year, *v).limit(1)) is None:
                raise HTTPException(404, "aucune photo cette année")
            month = func.coalesce(Photo.month, 0)
            rows = dict(s.execute(select(month, func.count()).where(where).group_by(month)).all())
            covers = _covers(s, month, where, COVERS_PER_MONTH)
        return {
            "year": year,
            "count": sum(rows.values()),
            "months": [{"month": m, "count": rows.get(m, 0), "cover": covers.get(m, [])} for m in range(1, 13)],
            "undated_month": {"count": rows.get(0, 0), "cover": covers.get(0, [])},
        }

    @w.get("/map")
    def photo_map(
        request: Request,
        zoom: int = Query(ge=0, le=22),
        bbox: str = Query(description="zone affichée : sud,ouest,nord,est"),
        year: int | None = None,
    ):
        """Photos de la zone affichée, regroupées selon le zoom (`clusters`), et années qui ont des photos localisées.

        Absente des partages : la position des zones dirait où sont les photos quand le lieu exact est masqué."""
        area = clusters.around(_box(bbox), zoom)
        with db.session() as s:
            v = vis(request, s)
            dated = v if year is None else [Photo.year == year, *v]
            years = s.execute(
                select(Photo.year, func.count())
                .where(Photo.lat.is_not(None), Photo.year.is_not(None), *v)
                .group_by(Photo.year)
                .order_by(Photo.year)
            ).all()
            total, located = s.execute(select(func.count(), func.count(Photo.lat)).where(*dated)).one()
            points = s.execute(
                select(Photo.lat, Photo.lon, func.count(), func.min(Photo.uid))
                .where(_in_box(area), *dated)
                .group_by(Photo.lat, Photo.lon)
            ).all()
        return {
            "located": located,
            "unlocated": total - located,
            "years": [{"year": y, "count": n} for y, n in years],
            "clusters": clusters.cluster(points, zoom),
        }

    @w.get("/map/folders")
    def map_folders(
        request: Request,
        bbox: str = Query(description="zone de la carte : sud,ouest,nord,est"),
        year: int | None = None,
    ):
        """Dossiers qui contiennent directement les photos d'une zone, leur nombre et l'une d'elles, les plus
        fournis d'abord."""
        n = func.count(Photo.id)
        with db.session() as s:
            where = [_in_box(_box(bbox)), *vis(request, s)]
            if year is not None:
                where.append(Photo.year == year)
            rows = s.execute(
                select(Folder.id, Folder.name, Folder.rel_path, n, func.min(Photo.uid))
                .join(Photo, Photo.folder_id == Folder.id)
                .where(*where)
                .group_by(Folder.id)
                .order_by(n.desc(), Folder.rel_path)
            ).all()
        return [{"id": i, "name": name, "rel_path": rel, "count": c, "uid": uid} for i, name, rel, c, uid in rows]

    @r.get("/photos")
    def photos(
        request: Request,
        year: int | None = None,
        month: int | None = Query(None, ge=0, le=12, description="0 = photos datées de l'année seulement"),
        folder: int | None = None,
        tag: int | None = None,
        album: int | None = None,
        undated: bool = False,
        favorites: bool = False,
        place: bool = False,
        imprecise: bool = False,
        sort: Literal["date", "name"] = "date",
        direct: bool = Query(False, description="avec `folder` : ce dossier seulement, sans ses sous-dossiers"),
        bbox: str | None = Query(None, description="zone de la carte : sud,ouest,nord,est"),
        cursor: str | None = None,
        limit: int = Query(200, ge=1, le=500),
    ):
        """Photos par pages (curseur opaque `next`), dans l'ordre chronologique ou par nom (`sort=name`)."""
        with db.session() as s0:
            v0 = vis(request, s0)
        q = select(Photo).where(*_view_filters(place, imprecise, favorites), *v0)
        if bbox is not None:
            if shared:  # chercher par zone révélerait une position masquée
                raise HTTPException(422, "pas de recherche par zone dans un partage")
            q = q.where(_in_box(_box(bbox)))
        if undated:
            q = q.where(Photo.year.is_(None))
        if year is not None:
            q = q.where(Photo.year == year)
        if month is not None:
            q = q.where(Photo.month.is_(None) if month == 0 else Photo.month == month)
        if tag is not None:
            named = select(Tag.id).where(Tag.id == tag, *scope_of(request).tags())
            q = q.where(exists().where(PhotoTag.photo_id == Photo.id, PhotoTag.tag_id.in_(named)))
        with db.session() as s:
            if folder is not None and not scope_of(request).sees_folder(s, folder):
                raise HTTPException(404, "dossier introuvable")
            if folder is not None and direct:
                if s.get(Folder, folder) is None:
                    raise HTTPException(404, "dossier introuvable")
                q = q.where(Photo.folder_id == folder)
            elif folder is not None and (cond := in_folder(s, folder)) is not None:
                q = q.where(cond)
            if album is not None:
                a = s.get(Album, album)
                # noms masqués : un album de personne dirait sur quelles photos elle est
                if a is None or scope_of(request).hide_people:
                    raise HTTPException(404, "album introuvable")
                q = q.where(queries.album_condition(a))
            return _page(s, q, cursor, limit, sort)

    @r.get("/folders")
    def folders(
        request: Request,
        parent: int | None = Query(None, description="seulement les sous-dossiers directs de ce dossier"),
    ):
        """Dossiers avec leur nombre de photos : `count` (directes) et `total` (sous-dossiers compris)."""
        with db.session() as s:
            rows, direct, total, children = folder_counts(s, vis(request, s))
        out = [
            {
                "id": f.id,
                "parent_id": f.parent_id,
                "rel_path": f.rel_path,
                "name": f.name,
                "count": direct.get(f.id, 0),
                "total": total[f.id],
                "children": children[f.id],
                # identité du dossier (`.galadriel.json`), la même sur le PC et sur le serveur ; pas dans un partage
                **({} if shared else {"uid": f.uid}),
            }
            for f in sorted(rows, key=lambda f: f.rel_path)
        ]
        if parent is not None:
            out = [f for f in out if f["parent_id"] == parent]
        return out

    @r.get("/folders/{folder_id}")
    def folder_detail(request: Request, folder_id: int):
        """Un dossier : fil d'Ariane, sous-dossiers (total, 4 photos de couverture), tags et dates de ses photos
        (sous-dossiers compris)."""
        with db.session() as s:
            f = s.get(Folder, folder_id)
            v = vis(request, s)
            if f is None or not scope_of(request).sees_folder(s, folder_id):
                raise HTTPException(404, "dossier introuvable")
            rows, direct, total, children = folder_counts(s, v)
            by_id = {r.id: r for r in rows}
            crumbs, cur = [], f.parent_id
            while cur is not None:
                crumbs.insert(0, {"id": cur, "name": by_id[cur].name, "rel_path": by_id[cur].rel_path})
                cur = by_id[cur].parent_id
            subs = []
            for c in sorted((r for r in rows if r.parent_id == f.id), key=lambda r: r.name):
                cond = in_folder(s, c.id)
                cover = list(s.scalars(select(Photo.uid).where(cond, *v).order_by(Photo.uid).limit(4)))
                subs.append(
                    {"id": c.id, "name": c.name, "total": total[c.id], "children": children[c.id], "cover": cover}
                )
            scope = in_folder(s, f.id)
            where = ([scope] if scope is not None else []) + v
            n = func.count(PhotoTag.photo_id)
            tag_rows = s.execute(
                select(Tag, n)
                .join(PhotoTag, PhotoTag.tag_id == Tag.id)
                .join(Photo, Photo.id == PhotoTag.photo_id)
                .where(*where, *scope_of(request).tags())
                .group_by(Tag.id)
                .order_by(n.desc(), Tag.name)
            ).all()
            first = s.scalar(select(Photo).where(*where, Photo.taken_at.is_not(None)).order_by(Photo.taken_at).limit(1))
            last = s.scalar(
                select(Photo).where(*where, Photo.taken_at.is_not(None)).order_by(Photo.taken_at.desc()).limit(1)
            )
        return {
            "id": f.id,
            "name": f.name,
            "rel_path": f.rel_path,
            "parent_id": f.parent_id,
            "breadcrumb": crumbs,
            "count": direct.get(f.id, 0),
            "total": total[f.id],
            "children": subs,
            "tags": [{"id": t.id, "name": t.name, "category": t.category.value, "count": c} for t, c in tag_rows],
            "first": _photo_item_date(first),
            "last": _photo_item_date(last),
        }

    @w.post("/tags/apply")
    def apply(req: TagRequest, request: Request):
        """Ajoute et retire des tags sur des photos (identifiants) ou sur tout un dossier (sous-dossiers compris).

        Les tags sont écrits dans les fichiers (XMP), relus, puis repris par l'index.
        """
        if scan_job is not None and scan_job.running:
            raise HTTPException(409, "un scan est en cours")
        if (req.uids is None) == (req.folder is None):
            raise HTTPException(422, "donner soit des photos (uids), soit un dossier (folder)")
        with db.session() as s:
            if req.folder is not None:
                cond = in_folder(s, req.folder)
                ids = list(s.scalars(select(Photo.id).where(*([cond] if cond is not None else []))))
                where = f"du dossier « {s.get(Folder, req.folder).rel_path or 'racine'} »"
            else:
                ids = list(s.scalars(select(Photo.id).where(Photo.uid.in_(req.uids))))
                if len(ids) != len(set(req.uids)):
                    raise HTTPException(404, "photo introuvable")
                where = ""
        changes = [f"+{t.name}" for t in req.add] + [f"−{t.name}" for t in req.remove]
        summary = f"Tags {', '.join(changes)} sur {len(ids)} photo{'s' if len(ids) > 1 else ''} {where}".strip()
        try:
            result = writer.apply_tags(
                db,
                library,
                ids,
                add=[(t.category, t.name) for t in req.add],
                remove=[(t.category, t.name) for t in req.remove],
                journal=journal_for(request, summary),
            )
        except writer.WriteError as e:
            raise HTTPException(422, str(e)) from None
        except BlockingIOError as e:
            raise HTTPException(409, str(e)) from None
        return result.as_dict()

    @w.get("/undated")
    def undated_queue():
        """File « À dater » : les photos sans date, regroupées par dossier d'origine (plus nombreuses d'abord), avec 4
        photos de couverture et une piste de date d'après les photos datées du même dossier."""
        with db.session() as s:
            rows = s.execute(
                select(Folder.id, Folder.rel_path, Folder.name, func.count(Photo.id))
                .join(Photo, Photo.folder_id == Folder.id)
                .where(Photo.year.is_(None))
                .group_by(Folder.id)
                .order_by(func.count(Photo.id).desc(), Folder.rel_path)
            ).all()
            ids = [r[0] for r in rows]
            span = {
                fid: (n, lo, hi)
                for fid, n, lo, hi in s.execute(
                    select(Photo.folder_id, func.count(), func.min(Photo.taken_at), func.max(Photo.taken_at))
                    .where(Photo.folder_id.in_(ids), Photo.year.is_not(None))
                    .group_by(Photo.folder_id)
                )
            }
            covers: dict[int, list[str]] = {fid: [] for fid in ids}
            for fid, uid in s.execute(
                select(Photo.folder_id, Photo.uid)
                .where(Photo.folder_id.in_(ids), Photo.year.is_(None))
                .order_by(Photo.uid)
            ):
                if len(covers[fid]) < 4:
                    covers[fid].append(uid)
            groups = []
            for fid, rel, name, n in rows:
                hint = None
                if fid in span:
                    dated, lo, hi = span[fid]
                    hint = {
                        "dated": dated,
                        "first": lo.date().isoformat(),
                        "last": hi.date().isoformat(),
                        "proposal": _proposal(lo, hi),
                    }
                groups.append(
                    {"folder_id": fid, "rel_path": rel, "name": name, "count": n, "cover": covers[fid], "hint": hint}
                )
            total = sum(g["count"] for g in groups)
        return {"total": total, "groups": groups}

    @w.get("/places")
    def used_places(q: str = "", limit: int = Query(10, ge=1, le=50)):
        """Lieux déjà utilisés dans la bibliothèque, les plus fréquents d'abord (suggestions de saisie)."""
        key = search.normalize(q) if q.strip() else ""
        n = func.count()
        with db.session() as s:
            rows = s.execute(
                select(Photo.place, n)
                .where(Photo.place.is_not(None))
                .group_by(Photo.place)
                .order_by(n.desc(), Photo.place)
            ).all()
        out = [{"place": pl, "count": c} for pl, c in rows if not key or key in search.normalize(pl)]
        return out[:limit]

    @w.post("/edit")
    def edit_many(req: BatchEdit, request: Request):
        """Date et lieu de plusieurs photos (`uids`) ou d'un dossier entier (`folder`), écrits dans les fichiers (XMP ou
        EXIF), relus, puis repris par l'index. Peut conserver les dates et les lieux déjà renseignés. `op_ids` :
        opérations inscrites à l'historique (à annuler dans l'ordre inverse)."""
        if scan_job is not None and scan_job.running:
            raise HTTPException(409, "un scan est en cours")
        if (req.uids is None) == (req.folder is None):
            raise HTTPException(422, "donner soit des photos (uids), soit un dossier (folder)")
        given = req.model_fields_set
        if not given & {"date", "place"}:
            raise HTTPException(422, "rien à modifier : donner une date et / ou un lieu")
        with db.session() as s:
            if req.folder is not None:
                if s.get(Folder, req.folder) is None:
                    raise HTTPException(404, "dossier introuvable")
                cond = Photo.folder_id == req.folder if req.direct else in_folder(s, req.folder)
                found = s.execute(
                    select(Photo.id, Photo.year, Photo.place).where(*([cond] if cond is not None else []))
                ).all()
                where = f"du dossier « {s.get(Folder, req.folder).rel_path or 'racine'} »"
            else:
                found = s.execute(select(Photo.id, Photo.year, Photo.place).where(Photo.uid.in_(req.uids))).all()
                if len(found) != len(set(req.uids)):
                    raise HTTPException(404, "photo introuvable")
                where = ""
        # Un champ à conserver écarte la photo qui l'a déjà ; deux jeux de photos ⇒ deux écritures, deux annulations.
        groups: dict[tuple[bool, bool], list[int]] = {}
        skipped = 0
        for pid, year, place in found:
            do_date = "date" in given and not (req.keep_dates and year is not None)
            do_place = "place" in given and not (req.keep_places and place)
            if do_date or do_place:
                groups.setdefault((do_date, do_place), []).append(pid)
            else:
                skipped += 1
        what = " et ".join(v for k, v in (("date", "la date"), ("place", "le lieu")) if k in given)
        done = writer.WriteResult()
        op_ids: list[int] = []
        try:
            for (do_date, do_place), ids in groups.items():
                change = writer.Change(
                    date=req.date if do_date else writer.UNSET,
                    place=req.place if do_place else writer.UNSET,
                )
                shown = " et ".join(v for ok, v in ((do_date, "la date"), (do_place, "le lieu")) if ok) or what
                label = f"Modification de {shown} sur {len(ids)} photo{'s' if len(ids) > 1 else ''} {where}".strip()
                j = journal_for(request, label)
                res = writer.write(db, library, ids, change, journal=j)
                done.photos += res.photos
                done.updated += res.updated
                done.failed += res.failed
                if getattr(j, "op_id", None):
                    op_ids.append(j.op_id)
        except writer.WriteError as e:
            raise HTTPException(422, str(e)) from None
        except BlockingIOError as e:
            raise HTTPException(409, str(e)) from None
        return {**done.as_dict(), "skipped": skipped, "op_ids": op_ids}

    @w.get("/albums")
    def albums(request: Request, sort: Literal["name", "count", "recent"] = "name"):
        """Albums avec leur règle, leur nombre de photos, 3 photos de couverture et leur période réelle."""
        with db.session() as s:
            v = vis(request, s)
            out = [_album_out(s, a, v) for a in s.scalars(select(Album).options(selectinload(Album.tags)))]
            if v:
                out = [a for a in out if a["count"] > 0]  # compte restreint : seulement les albums qu'il peut voir
        key = {
            "name": lambda a: a["name"].lower(),
            "count": lambda a: -a["count"],
            "recent": lambda a: a["created_at"] or "",
        }[sort]
        return sorted(out, key=key, reverse=sort == "recent")

    @w.get("/albums/{album_id}")
    def album(request: Request, album_id: int):
        with db.session() as s:
            a = s.get(Album, album_id)
            v = vis(request, s)
            out = _album_out(s, a, v) if a is not None else None
            if out is None or (v and out["count"] == 0):
                raise HTTPException(404, "album introuvable")
            return out

    @w.post("/albums/preview")
    def album_preview(rule: AlbumRule):
        """Ce que donnerait une règle, avant de l'enregistrer : nombre, 8 photos, années et nombre de dossiers."""
        with db.session() as s:
            return _stats(s, _rule(s, rule), 8)

    def save_album(s: Session, a: Album, body: AlbumBody) -> dict:
        name = " ".join(body.name.split())
        clash = s.scalar(select(Album).where(func.lower(Album.name) == name.lower(), Album.id != (a.id or -1)))
        if clash is not None:
            raise HTTPException(409, f"un album s'appelle déjà « {clash.name} »")
        _rule(s, body)
        a.name, a.match = name, body.match
        a.date_from, a.date_to = _period(body)
        a.tags = list(s.scalars(select(Tag).where(Tag.id.in_(set(body.tags)))))
        s.add(a)
        s.flush()
        s.refresh(a)
        return _album_out(s, a)

    @w.post("/albums", status_code=201)
    def create_album(body: AlbumBody):
        """Crée un album (base seulement : aucun fichier n'est modifié)."""
        with db.session() as s:
            return save_album(s, Album(), body)

    @w.put("/albums/{album_id}")
    def update_album(album_id: int, body: AlbumBody):
        with db.session() as s:
            a = s.get(Album, album_id)
            if a is None:
                raise HTTPException(404, "album introuvable")
            return save_album(s, a, body)

    @w.delete("/albums/{album_id}", status_code=204)
    def delete_album(album_id: int):
        """Supprime l'album ; ses tags et les photos ne sont pas touchés."""
        with db.session() as s:
            a = s.get(Album, album_id)
            if a is None:
                raise HTTPException(404, "album introuvable")
            s.delete(a)

    @r.get("/tags")
    def tags(request: Request, category: TagCategory | None = None):
        """Tags avec leur nombre de photos, par catégorie puis par nom."""
        n = func.count(PhotoTag.photo_id)
        with db.session() as s:
            v = vis(request, s)
            if v:  # compte restreint : seulement les tags de ses photos, comptés sur ses photos
                q = (
                    select(Tag, n)
                    .join(PhotoTag, PhotoTag.tag_id == Tag.id)
                    .join(Photo, Photo.id == PhotoTag.photo_id)
                    .where(*v)
                    .group_by(Tag.id)
                )
            else:
                q = select(Tag, n).outerjoin(PhotoTag, PhotoTag.tag_id == Tag.id).group_by(Tag.id)
            q = q.where(*scope_of(request).tags())
            if category:
                q = q.where(Tag.category == category)
            rows = s.execute(q.order_by(Tag.category, Tag.name)).all()
        return [{"id": t.id, "name": t.name, "category": t.category.value, "count": c} for t, c in rows]

    @r.get("/search")
    def search_photos(
        request: Request,
        q: str = Query(..., min_length=1, max_length=200),
        cursor: str | None = None,
        limit: int = Query(200, ge=1, le=500),
    ):
        """Recherche : années, décennies, mois et mots (tags, lieu, dossiers, description), sans accents ni majuscules.

        La première page (sans curseur) porte aussi des suggestions : années, dossiers et tags qui correspondent.
        """
        parsed = search.parse(q)
        stmt = select(Photo)
        if parsed.year:
            stmt = stmt.where(Photo.year == parsed.year)
        if parsed.decade:
            stmt = stmt.where(Photo.year >= parsed.decade, Photo.year < parsed.decade + 10)
        if parsed.month:
            stmt = stmt.where(Photo.month == parsed.month)
        for w in parsed.words:
            stmt = stmt.where(Photo.search_text.like(f"%{_escape(w)}%", escape="\\"))
        with db.session() as s:
            v = vis(request, s)
            stmt = stmt.where(*v)
            named = scope_of(request).tags()
            if named and parsed.words and (known := _found_by_name(s, stmt, parsed.words)):
                # `literal_execute` : les identifiants sont dans le texte SQL, leur nombre n'est pas limité
                stmt = stmt.where(
                    Photo.id.not_in(bindparam("known_people", known, expanding=True, literal_execute=True))
                )
            page = _page(s, stmt, cursor, limit)
            if cursor is None:
                page["suggestions"] = _suggestions(s, stmt, parsed, v, named)
        return {"query": parsed.as_dict(), **page}

    @r.get("/photos/{uid}")
    def photo_detail(request: Request, uid: str):
        """Tout ce qu'on sait d'une photo : métadonnées, date (précision, source), dossier, tags, albums, fichiers."""
        hide_gps, hide_people = scope_of(request).hide_gps, scope_of(request).hide_people
        with db.session() as s:
            p = get_photo(s, uid, request)
            albums = [
                {"id": a.id, "name": a.name}
                for a in s.scalars(select(Album).options(selectinload(Album.tags)).order_by(Album.name))
                if not shared and s.scalar(queries.album_photos(a).where(Photo.id == p.id).limit(1)) is not None
            ]
            out = {
                "uid": p.uid,
                "file_name": p.rel_path.rsplit("/", 1)[-1],
                "folder": {"id": p.folder.id, "name": p.folder.name},
                "video": is_video(p.rel_path),
                "size": p.size,
                "width": p.width,
                "height": p.height,
                "taken_at": p.taken_at.isoformat() if p.taken_at else None,
                "precision": p.date_precision.value if p.date_precision else None,
                "date_source": p.date_source.value,
                "description": p.description,
                "place": p.place,
                "lat": None if hide_gps else p.lat,
                "lon": None if hide_gps else p.lon,
                "tags": [
                    {"id": t.id, "name": t.name, "category": t.category.value}
                    for t in p.tags
                    if not (hide_people and t.category is TagCategory.PERSON)
                ],
                "favorite": False if shared else p.favorite is not None,
                "albums": albums,
            }
            if not shared:  # un destinataire de partage ne voit aucun chemin (homelab#428)
                out["folder"]["rel_path"] = p.folder.rel_path
                out.update(
                    {
                        "rel_path": p.rel_path,
                        "raw_path": p.raw_path,
                        "indexed_at": p.indexed_at.isoformat() if p.indexed_at else None,
                    }
                )
            return out

    @w.patch("/photos/{uid}")
    def edit_photo(uid: str, req: PhotoEdit, request: Request):
        """Modifie la date, le lieu ou la description d'une photo : écrit dans le fichier (XMP), relu, puis indexé."""
        if scan_job is not None and scan_job.running:
            raise HTTPException(409, "un scan est en cours")
        given = req.model_fields_set
        gps: Any = writer.UNSET
        if given & {"lat", "lon"}:
            if (req.lat is None) != (req.lon is None):
                raise HTTPException(422, "latitude et longitude vont ensemble")
            gps = None if req.lat is None else (req.lat, req.lon)
        with db.session() as s:
            photo = get_photo(s, uid)
            pid, name, rel = photo.id, photo.rel_path.rsplit("/", 1)[-1], photo.rel_path
        orientation: Any = writer.UNSET
        if (req.rotate or req.flip) and given & {"rotate", "flip"}:
            with ExifTool() as et:
                current = (et.read([library / rel]) or [{}])[0].get("EXIF:Orientation")
            base = current if isinstance(current, int) and 1 <= current <= 8 else 1
            want = orientation_for(base, req.rotate or 0, bool(req.flip))
            if want != base:
                orientation = want
        change = writer.Change(
            date=req.date if "date" in given else writer.UNSET,
            place=req.place if "place" in given else writer.UNSET,
            description=req.description if "description" in given else writer.UNSET,
            gps=gps,
            orientation=orientation,
        )
        fields = {"date": "la date", "place": "le lieu", "description": "la description"}
        what = [v for k, v in fields.items() if k in given]
        if gps is not writer.UNSET:
            what.append("la position")
        if orientation is not writer.UNSET:
            what.append("l'orientation")
        if not what:
            raise HTTPException(422, "rien à modifier")
        try:
            result = writer.write(
                db,
                library,
                [pid],
                change,
                journal=journal_for(request, f"Modification de {', '.join(what)} : {name}"),
                thumbs_root=thumbs_root,
            )
        except writer.WriteError as e:
            raise HTTPException(422, str(e)) from None
        except BlockingIOError as e:
            raise HTTPException(409, str(e)) from None
        if result.failed:
            raise HTTPException(500, result.failed[0]["error"])
        return photo_detail(request, uid)

    @w.put("/photos/{uid}/favorite", status_code=204)
    def add_favorite(uid: str):
        """Favori (moteur local de GalWin) : en base, et dans le `.galadriel.json` de son dossier, que la publication
        emporte au serveur (homelab#509)."""
        with db.session() as s:
            p = get_photo(s, uid)
            if s.get(Favorite, p.id) is None:
                s.add(Favorite(photo_id=p.id))
                s.flush()
                folder_meta.sync(s, library, [_parent_rel(p.rel_path)])

    @w.delete("/photos/{uid}/favorite", status_code=204)
    def remove_favorite(uid: str):
        with db.session() as s:
            p = get_photo(s, uid)
            fav = s.get(Favorite, p.id)
            if fav is not None:
                s.delete(fav)
                s.flush()
                folder_meta.sync(s, library, [_parent_rel(p.rel_path)])

    @r.get("/photos/{uid}/thumb/{size}")
    def thumb(uid: str, size: int, request: Request):
        if size not in thumbs.SIZES or not uid.isalnum() or len(uid) != 16:
            raise HTTPException(404, "miniature inconnue")
        with db.session() as s:
            get_photo(s, uid, request)  # 404 hors périmètre, avant tout accès au fichier
        path = thumbs.thumb_path(thumbs_root, uid, size)
        if not path.is_file():
            raise HTTPException(404, "miniature absente (scan en cours ?)")
        return _file(path, request, "image/webp")

    def public_tags(uid: str) -> list[tuple[TagCategory, str]]:
        with db.session() as s:
            p = s.scalar(select(Photo).where(Photo.uid == uid))
            tags = [t for t in p.tags if t.category is not TagCategory.PERSON] if p else []
            return [(t.category, " ".join(t.name.split())) for t in tags]  # une ligne : une option d'exiftool

    def video_file(p: Photo, scope: Scope) -> Path:
        """La vidéo à servir : le fichier lui-même, ou sa copie sans position si le partage la masque."""
        src = source_of(p)
        if not is_video(src):
            raise HTTPException(404, "ce n'est pas une vidéo")
        if not (shared and scope.hide_gps):
            return src
        try:
            with video_lock:
                return without_position(src, previews / p.uid[:2], p.uid)
        except PositionKept as e:
            log.warning("vidéo %s non partagée : %s", p.uid, e)
            raise HTTPException(409, f"vidéo non disponible dans ce partage : {e}") from None

    def media_file(p: Photo, scope: Scope) -> tuple[str, Path, str | None]:
        """Ce qu'un partage laisse emporter : nom, fichier et type. Vidéo telle quelle, photo en JPEG."""
        name = p.rel_path.rsplit("/", 1)[-1]
        if is_video(name):
            return name, video_file(p, scope), media_type(name)
        path, media = image_file(p, scope)
        if media == "image/jpeg" and not name.lower().endswith((".jpg", ".jpeg")):
            name = name.rsplit(".", 1)[0] + ".jpg"  # image développée (RAW, TIFF)
        return name, path, media

    def image_file(p: Photo, scope: Scope) -> tuple[Path, str | None]:
        """Fichier de l'image à servir (et son type) : le fichier lui-même s'il est lisible par un navigateur, sinon un
        JPEG développé une fois puis gardé (RAW, TIFF), sans métadonnées. Partage : copie sans la référence à l'original
        et, selon ses options, sans coordonnées ni noms, gardée aussi."""
        uid = p.uid
        src = source_of(p)
        if src.suffix.lower() in BROWSER_EXTS:
            if not shared:
                return src, None
            suffix = src.suffix.lower()
            variant = "-sans-gps" * scope.hide_gps + "-sans-noms" * scope.hide_people or "-partage"
            out = previews / uid[:2] / f"{uid}{variant}{suffix}"
            with preview_lock:
                if not out.is_file() or out.stat().st_mtime_ns < src.stat().st_mtime_ns:
                    strip_private(
                        src, out, gps=scope.hide_gps, keep_tags=public_tags(uid) if scope.hide_people else None
                    )
            media = {"png": "image/png", "webp": "image/webp"}.get(suffix.lstrip("."), "image/jpeg")
            return out, media
        out = previews / uid[:2] / f"{uid}.jpg"
        with preview_lock:
            if not out.is_file() or out.stat().st_mtime_ns < src.stat().st_mtime_ns:
                img = poster(src) if is_video(src) else load_image(src)
                img.thumbnail((PREVIEW_SIDE, PREVIEW_SIDE), Image.Resampling.LANCZOS)
                out.parent.mkdir(parents=True, exist_ok=True)
                tmp = out.with_suffix(".tmp")
                img.save(tmp, "JPEG", quality=90)
                fsutil.replace(tmp, out)
        return out, "image/jpeg"

    @r.get("/photos/{uid}/image")
    def image(uid: str, request: Request):
        """Image complète affichable (voir `image_file`)."""
        with db.session() as s:
            p = get_photo(s, uid, request)
            s.expunge(p)
        path, media = image_file(p, scope_of(request))
        return _file(path, request, media)

    @r.get("/photos/{uid}/video")
    def video(uid: str, request: Request):
        """La vidéo, telle quelle, lue par morceaux par le navigateur (`Range`)."""
        with db.session() as s:
            p = get_photo(s, uid, request)
            s.expunge(p)
        path = video_file(p, scope_of(request))
        return _file(path, request, media_type(path))

    if shared:

        @r.get("/photos/{uid}/download")
        def download(uid: str, request: Request):
            """Télécharge la photo en JPEG si le partage l'autorise ; jamais le RAW ni l'original."""
            scope = scope_of(request)
            if not scope.allow_download:
                raise HTTPException(403, "téléchargement non autorisé pour ce partage")
            with db.session() as s:
                p = get_photo(s, uid, request)
                s.expunge(p)
            name, path, media = media_file(p, scope)
            return _file(path, request, media, filename=name)

        @r.post("/import")
        def import_photos(body: ImportBody, request: Request):
            """Copie des photos du partage dans la boîte d'arrivée du propriétaire d'**une autre** instance, comme un
            lot à ranger (homelab#461). Mêmes fichiers que le téléchargement : JPEG, sans GPS ni noms si le partage les
            masque, jamais le RAW ni l'original."""
            if request.headers.get("sec-fetch-site") == "cross-site":
                raise HTTPException(403, "cross_site")
            user = getattr(request.state, "user", None)
            share = request.state.share
            if user is None or user.profile.value != "owner":
                raise HTTPException(403, "réservé au propriétaire d'une instance")
            if share["owner_preview"]:
                raise HTTPException(409, "ces photos sont déjà dans votre bibliothèque")
            scope = scope_of(request)
            if not scope.allow_download:
                raise HTTPException(403, "téléchargement non autorisé pour ce partage")
            if deliver is None:
                raise HTTPException(503, "import indisponible")
            uids = list(dict.fromkeys(body.uids))
            with db.session() as s:
                found = {p.uid: p for p in s.scalars(select(Photo).where(Photo.uid.in_(uids), *vis(request, s)))}
                for p in found.values():
                    s.expunge(p)
            if len(found) != len(uids):
                raise HTTPException(404, "photo introuvable")
            files = []
            for uid in uids:
                name, path, _ = media_file(found[uid], scope)
                files.append((name, path))
            out = deliver(user, share["name"], files)
            record(
                db,
                user.username,
                "share",
                f"{len(files)} photo(s) copiée(s) depuis « {share['name']} » vers une autre instance",
            )
            return out

    @w.get("/photos/{uid}/original")
    def original(uid: str, request: Request, raw: bool = False):
        """Téléchargement du fichier d'origine (`raw=true` : le RAW associé, s'il existe)."""
        with db.session() as s:
            p = get_photo(s, uid)
            if raw:
                if not p.raw_path:
                    raise HTTPException(404, "pas de RAW associé")
                path = (library / p.raw_path).resolve()
                if not path.is_relative_to(library.resolve()) or not path.is_file():
                    raise HTTPException(404, "RAW absent de la bibliothèque")
            else:
                path = source_of(p)
        return _file(path, request, filename=path.name)

    return r


def _escape(word: str) -> str:
    return word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _found_by_name(s: Session, stmt: Select, words: list[str]) -> list[int]:
    """Photos que `stmt` ne trouve que par le nom d'une personne : à taire quand un partage masque les noms. Celles où
    le mot est aussi ailleurs (dossier, fichier, description, lieu, autre tag) restent trouvées."""
    people = [
        t.id
        for t in s.scalars(select(Tag).where(Tag.category == TagCategory.PERSON))
        if any(w in search.normalize(t.name) for w in words)
    ]
    if not people:
        return []
    tagged = exists().where(PhotoTag.photo_id == Photo.id, PhotoTag.tag_id.in_(people))
    out = []
    for p in s.scalars(stmt.where(tagged).options(selectinload(Photo.tags))):
        others = [t.name for t in p.tags if t.category is not TagCategory.PERSON]
        text = photo_search_text(p, PurePosixPath(p.rel_path), others)
        if not all(w in text for w in words):
            out.append(p.id)
    return out


def _suggestions(
    s: Session, stmt: Select, parsed: search.Query, vis: list | None = None, named: list | None = None
) -> dict:
    """Années des photos trouvées, et dossiers / tags dont le nom contient tous les mots cherchés."""
    ids = stmt.with_only_columns(Photo.id).subquery()
    years = s.execute(
        select(Photo.year, func.count())
        .where(Photo.id.in_(select(ids.c.id)), Photo.year.is_not(None))
        .group_by(Photo.year)
        .order_by(func.count().desc(), Photo.year)
        .limit(SUGGESTIONS)
    ).all()

    def matches(name: str) -> bool:
        n = search.normalize(name)
        return bool(parsed.words) and all(w in n for w in parsed.words)

    shown = {f.id for f in folder_counts(s, vis)[0]} if vis else None  # compte restreint : ses dossiers seulement
    folders = [
        {"id": f.id, "rel_path": f.rel_path, "name": f.name}
        for f in s.scalars(select(Folder).where(Folder.rel_path != "").order_by(Folder.rel_path))
        if matches(f.name) and (shown is None or f.id in shown)
    ][:SUGGESTIONS]
    counts = dict(
        s.execute(
            select(PhotoTag.tag_id, func.count())
            .join(Photo, Photo.id == PhotoTag.photo_id)
            .where(*(vis or []))
            .group_by(PhotoTag.tag_id)
        ).all()
    )
    tags = sorted(
        (
            {"id": t.id, "name": t.name, "category": t.category.value, "count": counts.get(t.id, 0)}
            for t in s.scalars(select(Tag).where(*(named or [])))
            if matches(t.name) and (not vis or counts.get(t.id, 0) > 0)
        ),
        key=lambda t: -t["count"],
    )[:SUGGESTIONS]
    return {"years": [{"year": y, "count": n} for y, n in sorted(years)], "folders": folders, "tags": tags}
