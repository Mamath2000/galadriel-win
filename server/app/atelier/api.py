"""Routes de l'atelier d'import (`/api/atelier`).

Les lots et les photos sont désignés par une empreinte (`lot_id`, `photo_id`), jamais par un chemin du client.
"""

from __future__ import annotations

import io
import logging
import os
import shutil
from bisect import bisect_right
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime
from itertools import count
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Response
from fastapi.responses import FileResponse, JSONResponse
from PIL import Image, ImageOps
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from .. import geo
from ..db import Database
from ..db.models import Photo
from ..errors import first_error
from ..geo.job import ImportJob
from ..geo.recent import RecentPlaces
from ..images import DETECT_MODES, RAW_EXTS, detect_corners, rotate_image, warp_quad
from ..metadata import exiftool_available
from ..video import media_type
from . import exif as exif_data
from .execute import Busy, PlanRun, Prepared, blockers, is_ready, next_rank
from .files import CropRatio, InvalidFile, PhotoEntry, PhotoFile, PhotoState, PhotoTag, Source, normalize_raw
from .groups import Geo, Group, Origin, PartialDate, Plan, RetouchOptions, Waiting, check_photo_key
from .inbox import SYNC_MARKER, Hint, Inbox, lot_id, raw_pairs
from .jobs import Job, Jobs
from .previews import Previews, sneak_peek
from .shots import Shot, source_of
from .values import (
    GroupDate,
    Values,
    exif_mode,
    group_dates,
    moved,
    regrouped,
    started,
    unstarted,
    without_group_values,
)
from .values import resolve as values_of

if TYPE_CHECKING:
    from ..duplicates import Duplicates
    from ..people.atelier import AtelierPeople

log = logging.getLogger(__name__)

NO_CACHE = {"Cache-Control": "no-cache"}  # revalidé à chaque affichage (ETag) : une source remplacée se voit
# URL versionnée (`?v=`, `PhotoEntry.version`) : le navigateur garde la vignette sans redemander (homelab#479).
IMMUTABLE = {"Cache-Control": "private, max-age=31536000, immutable"}


def _json(body: object) -> JSONResponse:
    """Réponse des listes de photos : le corps est déjà prêt pour JSON, sans le parcours récursif de FastAPI
    (`jsonable_encoder`, l'essentiel du temps d'une liste de quelques milliers de photos, homelab#479)."""
    return JSONResponse(body)


class PhotoPatch(BaseModel):
    """Champs du JSON d'une photo à modifier ; les champs absents restent tels quels."""

    model_config = ConfigDict(extra="forbid")

    state: PhotoState | None = None
    corners: list[tuple[float, float]] | None = None  # None = image entière
    crop_ratio: CropRatio | None = None
    rotate: int | None = None
    flip: bool | None = None
    detect_mode: str | None = None
    bw: bool | None = None
    source: Source | None = None  # None = automatique
    raw: dict[str, float | int | bool | str] | None = None  # développement RAW : `wb`, `exposure` (EV)
    tags: list[PhotoTag] | None = None
    description: str | None = None
    date: str | None = None  # `1987-07-xx` ou `1987-07` ; None = celle du groupe
    place: str | None = None  # None = celui du groupe
    geo: Geo | None = None  # coordonnées du lieu ; un lieu envoyé sans elles n'en a pas


MAX_NAMED = 200  # lieux déjà nommés proposés
FIRST_RECENT = 8  # derniers lieux choisis, avant les plus fréquents
NULLABLE = {"corners", "crop_ratio", "source", "description", "date", "place", "geo"}


class GroupBody(BaseModel):
    """Création ou modification d'un groupe : tout est facultatif ; en modification, les champs absents restent tels
    quels. `date` null ou vide : héritée de la première photo ; `label` null ou vide : nom provisoire."""

    model_config = ConfigDict(extra="forbid")

    date: str | None = None  # `1987-07-xx`, `1987-07` ou `1987`
    label: str | None = None
    place: str | None = None
    geo: Geo | None = None  # coordonnées du lieu ; un lieu modifié sans elles n'en a plus
    tags: list[PhotoTag] | None = None  # appliqués à toutes les photos du groupe
    options: RetouchOptions | None = None  # options de retouche ; null : à choisir


class NewGroupBody(GroupBody):
    photos: list[str] = Field([], max_length=5000)  # identifiants : le groupe est créé avec elles
    keep: bool = True  # voir `MoveBody`


class DevelopBody(BaseModel):
    """Développement proposé au début de la retouche aux photos qui ont un RAW (homelab#503)."""

    model_config = ConfigDict(extra="forbid")

    source: Source = Source.RAW
    wb: Literal["camera", "auto", "daylight"] = "auto"


class StartBody(GroupBody):
    """Début de la retouche d'un groupe : ses options, et les valeurs qu'on lui donne (champs absents : inchangés)."""

    options: RetouchOptions
    preset: Literal["phone", "scans"] | None = None  # dernier préréglage choisi, proposé aux autres groupes du lot
    identify: bool | None = None  # identifier les personnes (moteur local) ; absent : inchangé
    develop: DevelopBody | None = None  # fichier et balance des photos qui ont un RAW ; absent : inchangés


class PhotoIds(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=5000)


class MoveBody(PhotoIds):
    keep: bool = True  # les photos gardent date, lieu et tags saisis de leur ancien groupe, sinon ceux du nouveau


class MergeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    groups: list[str] = Field(min_length=1, max_length=1000)  # groupes réunis dans celui de l'adresse
    keep: bool = True  # voir `MoveBody`


class RunBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    groups: list[str] | None = Field(None, max_length=1000)  # None = tous les groupes prêts


def _geo(g: Geo | None) -> dict | None:
    return g.model_dump(mode="json") if g else None


def _tags(tags: list[PhotoTag]) -> list[dict]:
    return [t.model_dump(mode="json") for t in tags]


def _exif_out(shot: Shot | None) -> dict | None:
    if shot is None:
        return None
    return {
        "lat": shot.lat,
        "lon": shot.lon,
        "camera": shot.camera,
        "width": shot.width,
        "height": shot.height,
    }


def _date(when: PartialDate | None) -> str | None:
    return when.label if when else None


def _values_out(v: Values, shot: Shot | None) -> dict:
    """Date, lieu et coordonnées que l'export écrira ou laissera dans la photo, et d'où ils viennent (homelab#488)."""
    keeps_date, keeps_gps = v.keeps_date(shot), v.keeps_gps(shot)
    return {
        "date": _date(shot.day if keeps_date else v.date),
        "date_from": "exif" if keeps_date else v.date_from,
        "place": v.place,
        "place_from": v.place_from,
        "geo": {"lat": shot.lat, "lon": shot.lon, "id": None, "label": None} if keeps_gps else _geo(v.geo),
        "geo_from": "exif" if keeps_gps else v.place_from if v.geo else None,
    }


def _photo_out(e: PhotoEntry, plan: Plan, rank: int, dates: dict[str, GroupDate], shot: Shot | None = None) -> dict:
    """`dates` : date effective des groupes (`values.group_dates`) ; `shot` : seulement si l'EXIF est gardé."""
    g = plan.group_of(e.key)
    left = None if g else plan.source_of(e.key)  # en attente : le groupe quitté
    d = e.data
    old = d.inherited
    return {
        "kind": "phone" if exif_mode(plan, e) == "keep" else "scans",  # EXIF gardé ou effacé à l'export
        "taken": shot.taken.isoformat(timespec="minutes") if shot and shot.taken else None,  # EXIF gardé
        "gps": shot.has_gps if shot else None,  # la photo porte ses coordonnées (elles priment sur le lieu du groupe)
        "exif": _exif_out(shot),  # EXIF gardé, affiché en lecture seule (homelab#477)
        "id": e.id,
        "lot": lot_id(e.lot),
        "lot_name": e.lot,
        "rank": rank,  # place dans le lot : `?n=` de l'écran Retoucher
        "v": e.version,  # version de la vignette (`thumb?v=`)
        "name": e.stem,
        "files": [p.name for p in e.images],
        "video": e.is_video,
        "has_raw": e.raw_file is not None,
        "has_jpeg": e.jpeg is not None,
        "state": d.state.value,
        "corners": d.corners,
        "crop_ratio": d.crop_ratio,
        "rotate": d.rotate,
        "flip": d.flip,
        "detect_mode": d.detect_mode,
        "bw": d.bw,
        "source": d.source.value if d.source else None,
        "raw": d.raw,
        "tags": _tags(d.tags),
        "description": d.description,
        "date": _date(d.date),
        "place": d.place,
        "geo": _geo(d.geo),
        "inherited": {"date": _date(old.date), "place": old.place, "geo": _geo(old.geo), "tags": _tags(old.tags)}
        if old
        else None,  # gardé de l'ancien groupe : prime sur le groupe, pas sur les saisies de la photo
        "values": _values_out(values_of(d, g or left, dates[g.id].date if g else None), shot),
        "waiting": {"group": left.id, "name": left.name} if left else None,  # en zone d'attente (homelab#491)
        "group": {
            "id": g.id,
            "name": g.dated(dates[g.id].date).name,
            "start": g.start is not None,  # groupe de départ du lot
            "date": _date(dates[g.id].date),
            "place": g.place,
            "geo": _geo(g.geo),
            "tags": _tags(g.tags),
        }
        if g
        else None,
        "error": e.error,
    }


def _lot_out(name: str, photos: list[PhotoEntry], plan: Plan) -> dict:
    states = Counter(p.data.state for p in photos)
    start = [p for p in photos if (g := plan.source_of(p.key)) is None or g.start]  # pas encore dans un autre groupe
    return {
        "id": lot_id(name),
        "name": name,
        "preset": plan.presets.get(name),  # dernier préréglage choisi, proposé à la retouche du groupe suivant
        "total": len(photos),
        "checked": states[PhotoState.CHECKED],
        "discarded": states[PhotoState.DISCARDED],
        "todo": states[PhotoState.TODO],
        "grouped": len(photos) - len(start),
        "next": next((i for i, p in enumerate(photos) if p.data.state == PhotoState.TODO), None),
        "errors": sum(p.error is not None for p in photos),
        "cover": [{"id": p.id, "v": p.version} for p in photos[:4]],
        "origins": plan.origins.get(name, []),  # `mobile`, `inbox` ; vide : pas noté (lot d'avant ce champ)
    }


def _arrived(name: str, photos: list[PhotoEntry], plan: Plan) -> float:
    """Dernière arrivée de photos dans le lot ; pas notée (lot d'avant ce champ) : date du fichier le plus récent."""
    if when := plan.arrived.get(name):
        return when.timestamp()
    return max((mtime / 1e9 for e in photos for _, mtime in e.stamps.values()), default=0)


def _started(g: Group, photos: list[PhotoEntry]) -> bool:
    """Retouche commencée (homelab#487) : options choisies et au moins une photo validée."""
    return g.options is not None and any(e.data.state == PhotoState.CHECKED for e in photos)


def _frame(o: RetouchOptions | None) -> tuple | None:
    """Options figées dès que la retouche a commencé (homelab#490) : EXIF et cadre. L'écriture de la date et du GPS va
    avec les valeurs du groupe, qui restent modifiables."""
    return (o.exif, o.crop, o.ratio, o.detect) if o else None


def _group_out(g: Group, entries: dict[str, PhotoEntry], library: Path, when: GroupDate, blocked: list[str]) -> dict:
    """`when` : date effective du groupe ; `blocked` : ce qui empêche son export (`execute.blockers`)."""
    present = [entries[k] for k in g.photos if k in entries]
    named = g.dated(when.date)
    folder = library / named.path if named.complete else None
    return {
        "id": g.id,
        "name": named.name,
        "path": named.path.as_posix() if folder else None,
        "start": g.start is not None,  # groupe de départ de son lot
        "date": _date(when.date),
        "date_origin": when.origin,  # `group` : saisie ; `photo`, `exif` : héritée de la première photo
        "label": g.label,  # null : nom provisoire
        "options": g.options.model_dump(mode="json") if g.options else None,
        "place": g.place,
        "geo": _geo(g.geo),
        "tags": _tags(g.tags),
        "photos": [e.id for e in present],  # dans l'ordre d'export
        "missing": [k for k in g.photos if k not in entries],  # clés sans image (fichier retiré à la main)
        "started": _started(g, present),  # retouche commencée : ne se modifie plus dans Trier
        "unchecked": sum(e.data.state != PhotoState.CHECKED for e in present),
        "lots": len({e.lot for e in present}),
        "raw": sum(e.raw_file is not None for e in present),  # photos qui ont un RAW (homelab#503)
        "exists": folder is not None and folder.is_dir(),  # dossier déjà dans la bibliothèque
        "first": next_rank(folder, named.name) if folder else 1,  # premier numéro de fichier à l'export
        "blocked": blocked,
    }


def _prepared_out(p: Prepared) -> dict:
    g = p.group
    return {
        "id": g.id,
        "name": g.name,
        "path": g.path.as_posix() if g.complete else None,
        "date": _date(g.date),
        "place": g.place,
        "geo": _geo(g.geo),
        "tags": _tags(g.tags),
        "blocked": p.blocked,  # raisons ; le groupe n'est alors pas exportable
        "exists": p.exists,
        "first": p.first,
        "files": [
            {
                "id": it.entry.id,
                "v": it.entry.version,
                "name": it.entry.stem,
                "lot_name": it.entry.lot,
                "file": p.file_name(i),
                "date": it.date.label,
                "place": it.place,
                "geo": _geo(it.geo),
                "tags": _tags(it.tags),
                "description": it.entry.data.description,
                "source": "raw" if it.entry.source_file.suffix.lower() in RAW_EXTS else "jpeg",
                "rotate": it.entry.data.rotate,
                "flip": it.entry.data.flip,
                "bw": it.entry.data.bw,
                "phone": it.keep_exif,  # EXIF d'origine gardé
                "video": it.entry.is_video,
                "copied": it.copies,  # exporté sans ré-encodage
            }
            for i, it in enumerate(p.items)
        ],
        "skipped": p.skipped,
    }


def create_router(
    inbox: Inbox,
    previews: Previews,
    library: Path,
    runner: PlanRun,
    recent: RecentPlaces | None = None,
    *,
    geonames: Database | None = None,
    geo_import: ImportJob | None = None,
    people: AtelierPeople | None = None,
    duplicates: Duplicates | None = None,
) -> APIRouter:
    """`geonames` : la base GeoNames commune ; absente, aucun lieu GeoNames n'est proposé. `geo_import` : son
    import, demandé depuis le champ Lieu. `people` : personnes sur les photos, moteur local de GalWin seulement."""
    recent = recent or RecentPlaces(runner.archive.parent / "places.json")
    geodb = geonames
    r = APIRouter(prefix="/api/atelier", tags=["atelier"])
    atelier = inbox.atelier

    def plan() -> tuple[Plan, str | None]:
        """Plan où chaque photo a son groupe ; illisible : plan vide et la raison (les écrans le signalent)."""
        try:
            return atelier.settled_plan(), None
        except InvalidFile as e:
            return Plan(), e.reason

    def lots(p: Plan | None = None) -> list[tuple[str, list[PhotoEntry]]]:
        """Lots de l'atelier et leurs photos, dans l'ordre choisi à l'étape Trier (sinon des noms)."""
        p = p or plan()[0]
        out = []
        for name in atelier.lots():
            try:
                photos = {e.stem: e for e in atelier.photos(name)}
            except (ValueError, FileNotFoundError):  # nom inutilisable, dossier disparu
                continue
            out.append((name, [photos[s] for s in p.ordered(name, list(photos))]))
        return out

    def find(uid: str) -> PhotoEntry:
        try:
            return atelier.find(uid)
        except (FileNotFoundError, ValueError):
            raise HTTPException(404, "photo introuvable") from None

    def rank_of(e: PhotoEntry, p: Plan) -> int:
        """Rang de la photo dans son lot (ordre choisi, sinon des noms de base), lu dans l'index."""
        stems = p.ordered(e.lot, [x.stem for x in atelier.photos(e.lot)])
        return stems.index(e.stem) if e.stem in stems else 0

    shots = runner.shots

    def shot_map(
        entries: list[PhotoEntry], p: Plan, progress: Callable[[int, int], None] | None = None
    ) -> dict[str, Shot]:
        """Prise de vue des photos dont l'EXIF est gardé seulement : lue une fois, gardée en mémoire."""
        return shots.get([e for e in entries if exif_mode(p, e) == "keep" and not e.error], progress)

    def dates_of(p: Plan, index: dict[str, PhotoEntry], groups: list[Group] | None = None) -> dict[str, GroupDate]:
        return group_dates(p.groups if groups is None else groups, index, shots)

    def photo_out(e: PhotoEntry) -> dict:
        """Une photo seule, avec son rang et la date de son groupe, lus dans le plan à jour."""
        p = plan()[0]
        g = p.group_of(e.key)
        dates = dates_of(p, {} if g is None or g.date else entries(p), [g] if g else [])
        return _photo_out(e, p, rank_of(e, p), dates, shot_map([e], p).get(e.id))

    def group_out(gid: str, p: Plan, index: dict[str, PhotoEntry]) -> dict:
        dates = dates_of(p, index)
        return _group_out(group_in(p, gid), index, library, dates[gid], blockers(p, dates)[gid])

    def sort_by_date(name: str, progress: Callable[[int, int], None] | None = None) -> None:
        """Ordre du lot par date de prise de vue ; les photos sans date à la fin, par nom."""
        photos = atelier.photos(name)
        taken = shots.get([e for e in photos if not e.error], progress)

        def key(e: PhotoEntry) -> tuple[bool, datetime, str]:
            when = taken[e.id].taken if e.id in taken else None
            return (when is None, when or datetime.min, e.stem)

        ordered = sorted(photos, key=key)

        change(lambda pl: pl.set_lot_order(name, [e.stem for e in ordered]))

    def insert_by_date(
        name: str,
        new: dict[str, datetime],
        progress: Callable[[int, int], None] | None = None,
        origin: Origin | None = None,
    ) -> None:
        """Place les nouvelles photos du lot à leur date, sans retrier les autres (homelab#480) : chacune juste avant
        la première photo du lot datée après elle, sinon à la fin. Date d'une photo : EXIF, sinon date du fichier.

        Elles rejoignent le groupe de départ du lot, à la même place (homelab#485) ; si sa retouche a commencé (une
        photo vérifiée), un nouveau groupe."""
        photos = {e.stem: e for e in atelier.photos(name)}
        new = {s: d for s, d in new.items() if s in photos}
        if not new:
            return
        old = [e for s, e in photos.items() if s not in new and not e.error]
        taken = shots.get(old, progress)
        dates = {e.stem: (taken[e.id].taken if e.id in taken else None) or _file_date(e) for e in old}

        def fn(pl: Plan) -> None:  # l'ordre lu au moment d'écrire : un ordre réglé entre-temps n'est pas perdu
            base = [s for s in pl.ordered(name, list(photos)) if s not in new]
            ceiling: list[datetime] = []  # date la plus récente jusqu'à chaque rang : croissante, donc `bisect`
            for s in base:
                when = dates.get(s) or datetime.min
                ceiling.append(max(when, ceiling[-1]) if ceiling else when)
            slots: dict[int, list[str]] = {}
            for s, when in sorted(new.items(), key=lambda x: (x[1], x[0])):
                slots.setdefault(bisect_right(ceiling, when), []).append(s)
            order = [*slots.get(0, [])]
            for i, s in enumerate(base, 1):
                order += [s, *slots.get(i, [])]
            pl.lots[name] = order
            pl.arrived[name] = datetime.now(UTC)
            if origin and origin not in pl.origins.get(name, []):
                pl.origins[name] = [*pl.origins.get(name, []), origin]
            keys = {f"{name}/{s}" for s in new}  # déjà au groupe de départ, sauf si on les a déplacées entre-temps
            moving = [g for g in pl.groups if g.start == name and keys.intersection(g.photos)]
            for g in moving:
                added = [k.split("/", 1)[1] for k in g.photos if k in keys]
                g.photos[:] = [k for k in g.photos if k not in keys]
                stems = [k.split("/", 1)[1] for k in g.photos if k.startswith(f"{name}/")]
                target = g
                if any(photos[s].data.state == PhotoState.CHECKED for s in stems if s in photos):
                    target = Group()
                    pl.groups.append(target)
                pl.insert(target, name, added, list(photos))

        change(fn)

    # --- boîte d'arrivée ---
    @r.get("/inbox")
    def inbox_lots():
        """Lots de la boîte d'arrivée : photos prêtes, fichiers en attente, non pris en charge, sous-dossiers.

        La lisibilité des images n'est vérifiée qu'à l'ouverture (les fichiers illisibles restent alors en attente).
        """
        found = inbox.lots()
        pairs = raw_pairs(found)
        return [d | {"photos": d["photos"] - pairs.get(lot.name, 0)} for lot in found for d in [lot.to_dict()]]

    def forget_lot(pl: Plan, lot: str) -> None:
        pl.presets.pop(lot, None)
        pl.origins.pop(lot, None)
        for g in pl.groups:
            if g.start == lot:
                g.options = None

    def propose_group(pl: Plan, name: str, hint: Hint) -> None:
        """Nouveau lot venu d'un chemin daté (`2019/Noël/`) : son groupe de départ reçoit l'année (photos sans EXIF de
        date) et le nom tirés du chemin, s'il n'a encore ni date ni nom. Un nom refusé (caractères, longueur)
        est omis."""
        g = next((g for g in pl.groups if g.start == name), None)
        if g is None or g.date or g.label:
            return
        proposals = [{"date": hint.date} if hint.date else {}]
        if hint.label:
            proposals.insert(0, proposals[0] | {"label": hint.label})
        for changes in proposals:
            if not changes:
                continue
            try:
                pl.groups[pl.groups.index(g)] = Group.model_validate(g.model_dump() | changes)
                return
            except ValueError:
                continue

    jobs = Jobs()  # ouvertures en cours, propres à cette instance (homelab#475)

    @r.post("/inbox/analyze", status_code=202)
    def analyze_inbox():
        """Lance l'analyse de la boîte d'arrivée en tâche de fond (suivie par `GET /jobs`) : ses fichiers prêts vont
        dans l'atelier, le reste est repris à l'analyse suivante. 409 tout de suite si rien n'est prêt ou si une
        analyse tourne déjà.

        Chaque photo va dans le lot de son mois de prise de vue et de son dossier ; les nouvelles s'insèrent à leur
        date dans l'ordre du lot, sans le retrier (homelab#480).
        """
        if not any(lot.ready and not lot.error for lot in inbox.lots()):
            raise HTTPException(409, "rien à analyser : fichiers en cours de réception ou boîte d'arrivée vide")

        def work(job: Job) -> None:
            def seen(path: Path) -> None:
                if src := sneak_peek(path):
                    jobs.peek(job, src)

            opened = inbox.open(progress=lambda phase, done, total: jobs.step(job, phase, done, total), seen=seen)
            job.result = opened.to_dict()
            job.atelier_lots = [lot_id(o.lot) for o in opened.lots]
            job.atelier_lot = job.atelier_lots[-1]  # le mois le plus récent
            for o in opened.lots:
                try:
                    if not o.merged:  # nouveau lot : rien d'un ancien lot de même nom, déjà exporté
                        change(lambda pl, name=o.lot: forget_lot(pl, name))
                    jobs.step(job, "dates")
                    insert_by_date(o.lot, o.new, lambda done, total: jobs.step(job, "dates", done, total), "inbox")
                except (HTTPException, InvalidFile, ValueError, OSError) as err:
                    msg = f"lot « {o.lot} » créé, mais son ordre n'est pas enregistré : {getattr(err, 'detail', err)}"
                    raise ValueError(msg) from None
                if o.hint and not o.merged:  # `2019/Noël/` : groupe proposé ; une proposition refusée n'est pas grave
                    try:
                        change(lambda pl, name=o.lot, hint=o.hint: propose_group(pl, name, hint))
                    except HTTPException:
                        pass
            jobs.thumbs(
                job,
                [e for o in opened.lots for e in atelier.photos(o.lot)],
                lambda e: previews.thumb(e.id, e.source_file),
            )

            if people:
                people.wake(asked=True)
            if duplicates:
                duplicates.wake()

        try:
            return jobs.start("inbox", "boîte d'arrivée", work).to_dict()
        except ValueError:
            raise HTTPException(409, "une analyse est déjà en cours") from None

    @r.get("/jobs")
    def open_jobs():
        """Ouvertures de lots en cours et récentes (30 min) : étape, avancement, compte rendu, erreur."""
        return {"jobs": jobs.list()}

    # --- lots de l'atelier ---
    @r.post("/arrivals")
    def arrivals() -> dict:
        """Photos arrivées dans l'atelier sans passer par l'analyse : déplacées par le serveur depuis sa boîte
        d'arrivée et reçues par Syncthing (homelab#507). L'écran Lots le demande avant de relire les lots : le moteur
        local les range à leur date, comme à l'ouverture d'un lot (`insert_by_date`). Plan illisible : rien n'est
        écrit. Rend le nombre de photos rangées.

        Pendant une analyse, rien : ses photos sont déjà dans l'atelier mais pas encore au plan, et passeraient pour
        venir d'un mobile. D'où l'ordre : photos, puis analyse en cours, puis plan."""
        found = {}
        for name in atelier.lots():
            try:
                found[name] = atelier.photos(name)
            except (ValueError, FileNotFoundError):  # nom inutilisable, dossier disparu
                continue
        if jobs.placing():
            return {"placed": 0}
        try:
            raw = atelier.read_plan()
        except InvalidFile:
            return {"placed": 0}
        # marqueur de Syncthing : l'atelier est relié au serveur, qui y dépose les photos des téléphones
        origin: Origin | None = "mobile" if (atelier.root / SYNC_MARKER).exists() else None
        placed = 0
        waiting = {w.photo for w in raw.waiting}
        for name, photos in found.items():
            known = set(raw.lots.get(name, ()))
            # une photo au JSON illisible a sa place aussi (date du fichier), sans quoi elle finirait seule à la fin
            new = [e for e in photos if e.stem not in known and e.key not in waiting]
            new = [e for e in new if e.error or e.data.state != PhotoState.DISCARDED]
            if not new:
                continue
            taken = shots.get([e for e in new if not e.error])
            when = {
                e.stem: (taken[e.id].taken if e.id in taken else None) or _file_date(e) or datetime.min for e in new
            }
            try:
                insert_by_date(name, when, origin=origin)
                placed += len(new)
            except HTTPException as err:
                log.warning("lot %s : nouvelles photos non rangées (%s)", name, err.detail)
        if people:
            people.wake(asked=placed > 0)
        if duplicates and placed:
            duplicates.wake()
        return {"placed": placed}

    @r.get("/lots")
    def atelier_lots():
        """Lots de l'atelier et leur avancement, le dernier arrivé d'abord ; `next` : rang de la première photo à
        vérifier."""
        p, error = plan()
        found = sorted(lots(p), key=lambda x: _arrived(*x, p), reverse=True)
        return _json({"lots": [_lot_out(name, photos, p) for name, photos in found], "plan_error": error})

    @r.get("/lots/{lid}")
    def atelier_lot(lid: str):
        """Un lot, ses photos dans l'ordre choisi à l'étape Trier (sinon des noms), et ses groupes : celui de départ
        d'abord, puis dans l'ordre de création."""
        p, error = plan()
        name, photos = lot_or_404(lid, p)
        taken = shot_map(photos, p)
        index = entries(p)
        dates = dates_of(p, index)
        blocked = blockers(p, dates)
        groups = sorted((g for g in p.groups if name in g.lots), key=lambda g: g.start is None)
        return _json(
            {
                "lot": _lot_out(name, photos, p),
                "photos": [_photo_out(e, p, i, dates, taken.get(e.id)) for i, e in enumerate(photos)],
                "groups": [_group_out(g, index, library, dates[g.id], blocked[g.id]) for g in groups],
                "plan_error": error,
                "identify": people.identifies(name) if people else None,  # dernier choix du lot ; null : sans objet
            }
        )

    def lot_or_404(lid: str, p: Plan | None = None) -> tuple[str, list[PhotoEntry]]:
        for name, photos in lots(p):
            if lot_id(name) == lid:
                return name, photos
        raise HTTPException(404, "lot introuvable")

    @r.put("/lots/{lid}/order")
    def order_lot(lid: str, req: PhotoIds):
        """Ordre des photos du lot (étape Trier) et de son groupe de départ : exactement toutes ses photos, mises de
        côté comprises."""
        name, photos = lot_or_404(lid)
        by_id = {e.id: e.stem for e in photos}
        ids = list(dict.fromkeys(req.ids))
        if sorted(ids) != sorted(by_id):
            raise HTTPException(409, "l'ordre doit reprendre exactement les photos du lot (rechargez la page)")
        stems = [by_id[i] for i in ids]
        change(lambda pl: pl.set_lot_order(name, stems))
        return atelier_lot(lid)

    @r.post("/lots/{lid}/sort-by-date")
    def lot_sort_by_date(lid: str):
        """Remet les photos du lot dans l'ordre de leur date de prise de vue (EXIF), sans date à la fin."""
        name, _ = lot_or_404(lid)
        try:
            sort_by_date(name)
        except InvalidFile as e:
            raise HTTPException(409, f"plan.json illisible, à corriger à la main : {e.reason}") from None
        return atelier_lot(lid)

    @r.post("/lots/{lid}/archive")
    def archive_lot(lid: str):
        """Archive le lot entier sans l'exporter : il disparaît de l'atelier."""
        name, _ = lot_or_404(lid)
        if any(j["running"] and (not j["atelier_lots"] or lid in j["atelier_lots"]) for j in jobs.list()):
            raise HTTPException(409, "une analyse est en cours : réessayez quand elle sera terminée")
        try:
            archived, warnings = runner.archive_lot(name)
        except Busy as e:
            raise HTTPException(409, str(e)) from None
        except InvalidFile as e:
            raise HTTPException(409, f"plan.json illisible, à corriger à la main : {e.reason}") from None
        return {"archived": archived, "warnings": warnings}

    # --- photos ---
    @r.get("/photos/{uid}")
    def photo(uid: str):
        return photo_out(find(uid))

    @r.patch("/photos/{uid}")
    def edit_photo(uid: str, req: PhotoPatch):
        """Modifie le JSON de la photo. Écartée : retirée de son groupe, dont elle garde les valeurs ; reprise : au
        groupe de départ de son lot. Date, lieu égaux à ceux du groupe : effacés."""
        e = find(uid)
        if e.error:
            raise HTTPException(409, f"JSON illisible, à corriger à la main : {e.error}")
        update: dict = {}
        for f in req.model_fields_set:
            v = getattr(req, f)
            if v is None and f not in NULLABLE:
                raise HTTPException(422, f"{f} : valeur requise")
            update[f] = v
        if e.is_video and any(update.get(f) for f in ("corners", "crop_ratio", "rotate", "flip", "bw", "raw")):
            raise HTTPException(422, "une vidéo n'est ni recadrée, ni tournée, ni retouchée")
        try:
            if update.get("date"):
                update["date"] = PartialDate.parse(update["date"])
            if "place" in update and "geo" not in update:
                update["geo"] = None  # lieu changé sans coordonnées : les anciennes ne valent plus
            p, error = plan()
            if error and ({"date", "place"} & update.keys() or update.get("state") == PhotoState.DISCARDED):
                raise HTTPException(409, f"plan.json illisible, à corriger à la main : {error}")
            group, was = p.source_of(e.key), e.data.state
            data = PhotoFile.model_validate({**e.data.model_dump(), **update})
            if data.state == PhotoState.TODO and p.is_waiting(e.key):
                raise HTTPException(409, "photo en attente : reposez-la d'abord dans un groupe")
            data = without_group_values(data, group, exif_mode(p, e))
            if group and data.state == PhotoState.DISCARDED:
                data = moved(data, group, None)
            e = atelier.write_photo(e.key, data)
        except InvalidFile as err:
            raise HTTPException(409, f"JSON illisible, à corriger à la main : {err.reason}") from None
        except ValueError as err:  # ValidationError compris
            raise HTTPException(422, str(err)) from None
        if data.state != was and PhotoState.DISCARDED in (data.state, was) and not error:
            lot = e.key.split("/", 1)[0]
            p = change(
                lambda pl: (
                    _remove(pl, e.key)
                    if data.state == PhotoState.DISCARDED
                    else pl.take_back(e.key, atelier.kept().get(lot, []))
                )
            )
            group = p.group_of(e.key)
            if group and data.inherited and data.inherited.group == group.id:  # revenue dans le groupe quitté
                e = atelier.write_photo(e.key, data.model_copy(update={"inherited": None}))
        if update.get("geo"):
            remember(data.place, data.geo)
        return photo_out(e)

    @r.post("/photos/{uid}/duplicate", status_code=201)
    def duplicate_photo(uid: str):
        """Double une photo (homelab#495), pour en garder le cadrage entier et recadrer une partie : ses images sont
        liées (copiées si le disque ne le permet pas), jamais modifiées ; la copie reprend ses réglages, reste à valider
        et la suit dans son groupe."""
        e = find(uid)
        if e.error:
            raise HTTPException(409, f"JSON illisible, à corriger à la main : {e.error}")
        if e.is_video:
            raise HTTPException(409, "une vidéo ne se duplique pas")
        if runner.running:
            raise HTTPException(409, "un export est en cours : réessayez quand il sera terminé")
        if read_plan_or_409().group_of(e.key) is None:
            raise HTTPException(409, "seule une photo d'un groupe se duplique")
        lot = e.images[0].parent
        taken = {p.stem.casefold() for p in lot.iterdir()}
        stem = next(s for n in count(1) if (s := f"{e.stem}-copie{n if n > 1 else ''}").casefold() not in taken)
        key = f"{e.lot}/{stem}"
        made: list[Path] = []
        try:
            check_photo_key(key)
            for src in e.images:
                dest = lot / f"{stem}{src.suffix}"
                _twin(src, dest)
                made.append(dest)
            atelier.invalidate(e.lot)
            state = PhotoState.TODO if e.data.state == PhotoState.CHECKED else e.data.state
            atelier.write_photo(key, e.data.model_copy(update={"state": state}))
        except (OSError, ValueError) as err:
            for p in made:
                p.unlink(missing_ok=True)
            atelier.invalidate(e.lot)
            raise HTTPException(409, f"duplication impossible : {err}") from None

        def fn(pl: Plan) -> None:
            g = pl.group_of(e.key)
            if g is None:
                raise HTTPException(409, "photo déplacée entre-temps : rechargez la page")
            take_out(pl, {key}, g)  # `arrange` l'a mise au groupe de départ
            g.photos[:] = [k for k in g.photos if k != key]
            g.photos.insert(g.photos.index(e.key) + 1, key)
            stems = [x.stem for x in atelier.photos(e.lot)]
            order = [s for s in pl.ordered(e.lot, stems) if s != stem]
            order.insert(order.index(e.stem) + 1, stem)
            pl.lots[e.lot] = order

        change(fn)
        return photo_out(atelier.photo(key))

    @r.post("/photos/discard")
    def discard_photos(req: PhotoIds):
        """Met des photos de côté d'un coup (étape Trier) : comme `state: discarded` sur chacune, en une seule écriture
        du plan. Toutes ou aucune : un JSON illisible est signalé avant de commencer."""
        photos = [e for e in resolve(req.ids, entries()) if e.data.state != PhotoState.DISCARDED]
        if bad := next((e for e in photos if e.error), None):
            raise HTTPException(409, f"{bad.stem} : JSON illisible, à corriger à la main : {bad.error}")

        def fn(pl: Plan) -> None:
            for e in photos:
                data = e.data.model_copy(update={"state": PhotoState.DISCARDED})
                if g := pl.source_of(e.key):
                    data = moved(data, g, None)
                atelier.write_photo(e.key, data)
            for e in photos:
                _remove(pl, e.key)

        if photos:
            change(fn)
        return {"discarded": len(photos)}

    @r.get("/photos/{uid}/thumb")
    def thumb(uid: str, v: str | None = None):
        """Vignette ; avec `v` (version donnée par les listes de photos), gardée par le navigateur sans revalidation."""
        e = find(uid)
        try:
            return FileResponse(
                previews.thumb(e.id, e.source_file), media_type="image/webp", headers=IMMUTABLE if v else NO_CACHE
            )
        except (OSError, RuntimeError) as err:
            raise HTTPException(422, f"image illisible : {err}") from None

    @r.get("/photos/{uid}/image")
    def image(uid: str, wb: str | None = None, exposure: float | None = None):
        """Aperçu dans le repère de l'original (sans rotation) ; `X-Galadriel-Source` `preview` : RAW non développé.
        `wb` et `exposure` : réglages RAW à essayer, à la place de ceux du JSON (l'aperçu suit le curseur sans attendre
        l'enregistrement)."""
        e = find(uid)
        raw = e.data.raw
        if wb is not None or exposure is not None:
            try:
                raw = normalize_raw({k: v for k, v in (("wb", wb), ("exposure", exposure)) if v is not None})
            except ValueError as err:
                raise HTTPException(422, str(err)) from None
        try:
            path, source = previews.image(e.id, e.source_file, raw)
        except (OSError, RuntimeError) as err:
            raise HTTPException(422, f"image illisible : {err}") from None
        return FileResponse(path, media_type="image/jpeg", headers={**NO_CACHE, "X-Galadriel-Source": source})

    @r.get("/photos/{uid}/video")
    def video(uid: str):
        """La vidéo, telle quelle, lue par morceaux par le navigateur (`Range`)."""
        e = find(uid)
        if not e.is_video:
            raise HTTPException(404, "ce n'est pas une vidéo")
        return FileResponse(e.source_file, media_type=media_type(e.source_file), headers=NO_CACHE)

    @r.get("/photos/{uid}/exif")
    def exif(uid: str):
        """Toutes les données EXIF, en lecture seule (homelab#489), du fichier dont l'export les recopie : le JPEG s'il
        y en a un, même si c'est le RAW qui est développé."""
        e = find(uid)
        if not exiftool_available():
            raise HTTPException(503, "exiftool absent")
        try:
            return exif_data.read(source_of(e), shots.exiftool)
        except exif_data.UnreadableExif as err:
            raise HTTPException(422, f"EXIF illisible : {err}") from None

    @r.get("/photos/{uid}/rendered")
    def rendered(uid: str):
        """Aperçu du résultat enregistré : recadrage, rotation, miroir, noir et blanc (calculé sur l'aperçu)."""
        e = find(uid)
        d = e.data
        try:
            path, _ = previews.image(e.id, e.source_file, d.raw)
            with Image.open(path) as src:
                img = src.convert("RGB")
        except (OSError, RuntimeError) as err:
            raise HTTPException(422, f"image illisible : {err}") from None
        if d.corners:
            img = warp_quad(img, d.corners)
        img = rotate_image(img, d.rotate)
        if d.flip:
            img = ImageOps.mirror(img)
        if d.bw:
            img = img.convert("L")
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=90)
        return Response(buf.getvalue(), media_type="image/jpeg", headers=NO_CACHE)

    @r.post("/photos/{uid}/detect")
    def detect(uid: str, mode: str | None = None):
        """Bords détectés, coins normalisés dans le repère de l'original ; `null` si rien de convaincant."""
        e = find(uid)
        if e.is_video:
            return {"corners": None}
        mode = mode or e.data.detect_mode
        if mode not in DETECT_MODES:
            raise HTTPException(422, f"mode de détection inconnu : {mode}")
        try:
            path, _ = previews.image(e.id, e.source_file, e.data.raw)
        except (OSError, RuntimeError) as err:
            raise HTTPException(422, f"image illisible : {err}") from None
        with Image.open(path) as img:
            return {"corners": detect_corners(img.convert("RGB"), mode)}

    @r.get("/tags")
    def tags():
        """Tags déjà utilisés dans l'atelier, avec leur nombre de photos (les plus utilisés d'abord)."""
        n: Counter[tuple[str, str]] = Counter()
        for _, photos in lots():
            for e in photos:
                n.update((t.category.value, t.name) for t in e.data.tags)
        return [{"name": name, "category": cat, "count": c} for (cat, name), c in n.most_common()]

    # --- plan : groupes ---
    def entries(p: Plan | None = None) -> dict[str, PhotoEntry]:
        return {e.key: e for _, photos in lots(p) for e in photos}

    def read_plan_or_409() -> Plan:
        try:
            return atelier.settled_plan()
        except InvalidFile as e:
            raise HTTPException(409, f"plan.json illisible, à corriger à la main : {e.reason}") from None

    def change(fn: Callable[[Plan], None]) -> Plan:
        """Modifie le plan sous verrou (`Atelier.arrange`) ; règle du plan enfreinte (dossier déjà pris…) : 409."""
        try:
            return atelier.arrange(fn)
        except InvalidFile as e:
            raise HTTPException(409, f"plan.json illisible, à corriger à la main : {e.reason}") from None
        except ValueError as e:
            raise HTTPException(409, _first_error(e)) from None

    def group_in(pl: Plan, gid: str) -> Group:
        g = pl.group(gid)
        if g is None:
            raise HTTPException(404, "groupe introuvable")
        return g

    def build_group(body: GroupBody, base: Group | None = None) -> Group:
        """Groupe validé (date, label, chemin) ; valeur invalide : 422."""
        fields = body.model_dump(exclude_unset=True, exclude={"photos", "keep", "preset", "develop", "identify"})
        try:
            if "date" in fields:
                fields["date"] = PartialDate.parse(fields["date"]) if fields["date"] else None
            if fields.get("tags", []) is None:
                fields["tags"] = []
            if base and "place" in fields and "geo" not in fields and fields["place"] != base.place:
                fields["geo"] = None  # lieu changé sans coordonnées : les anciennes ne valent plus
            data = {**(base.model_dump() if base else {}), **fields}
            return Group.model_validate(data)
        except ValueError as e:
            raise HTTPException(422, _first_error(e)) from None

    def resolve(ids: list[str], index: dict[str, PhotoEntry]) -> list[PhotoEntry]:
        by_id = {e.id: e for e in index.values()}
        missing = [i for i in ids if i not in by_id]
        if missing:
            raise HTTPException(404, f"photo introuvable : {missing[0]}")
        return [by_id[i] for i in dict.fromkeys(ids)]

    def stage(g: Group, index: dict[str, PhotoEntry]) -> Literal["open", "busy", "done"]:
        """Retouche du groupe : pas commencée, en cours, ou terminée (groupe validé)."""
        present = [index[k] for k in g.photos if k in index]
        if not _started(g, present):
            return "open"
        return "done" if is_ready(g, index) else "busy"

    def check_move(pl: Plan, target: Group, photos: list[PhotoEntry], index: dict[str, PhotoEntry]) -> None:
        """Verrou de la retouche (homelab#490), 409 : une fois commencée, les photos ne quittent leur groupe, ou n'en
        rejoignent un autre, qu'entre groupes validés. Un groupe vide prend l'état de ce qu'on y met. Les photos en
        attente comptent comme celles d'un groupe validé (homelab#491)."""
        coming = [e for e in photos if e.key not in target.photos]
        around = {g.id: g for e in coming if (g := pl.group_of(e.key))}
        if target.photos:
            around[target.id] = target
        stages = {gid: stage(g, index) for gid, g in around.items()}
        if busy := next((g for gid, g in around.items() if stages[gid] == "busy"), None):
            raise HTTPException(409, f"« {busy.name} » est en retouche : terminez-la ou annulez-la d'abord")
        if done := next((g for gid, g in around.items() if stages[gid] == "done"), None):
            if "open" in stages.values() or any(e.data.state != PhotoState.CHECKED for e in coming):
                raise HTTPException(
                    409, f"« {done.name} » est validé : il n'échange des photos qu'avec d'autres groupes validés"
                )
        if any(pl.is_waiting(e.key) for e in coming) and (
            "open" in stages.values() or any(e.data.state != PhotoState.CHECKED for e in coming)
        ):
            raise HTTPException(409, "les photos en attente ne vont que dans un groupe validé, ou dans un nouveau")

    def move(pl: Plan, target: Group, photos: list[PhotoEntry], keep: bool) -> None:
        """Met des photos à la fin du groupe, dans l'ordre donné ; celles qui y sont déjà gardent leur place, celles qui
        étaient mises de côté redeviennent à vérifier. `keep` : elles gardent les valeurs saisies de leur ancien groupe
        (`values.moved`). Un groupe sans options prend celles du groupe d'origine ; un groupe vidé où rien n'a été
        saisi disparaît."""
        here = set(target.photos)
        photos = [e for e in photos if e.key not in here]
        if photos and not target.photos and target.complete:  # vérifié avant d'écrire la moindre photo
            path = target.path.as_posix().casefold()
            if any(
                g.photos and g.complete and g.path.as_posix().casefold() == path for g in pl.groups if g is not target
            ):
                raise HTTPException(409, f"un autre groupe s'appelle déjà « {target.name} » : mettez-y ces photos")
        sources = {e.key: pl.source_of(e.key) for e in photos}
        if target.options is None:
            target.options = next((g.options for g in sources.values() if g and g.options), None)
        for e in photos:
            data = moved(e.data, sources[e.key], target, keep=keep)
            if data.state == PhotoState.DISCARDED:
                data = data.model_copy(update={"state": PhotoState.TODO})
            if data != e.data:
                atelier.write_photo(e.key, data)  # avant le plan : au pire, une photo garde ses valeurs sans bouger
        take_out(pl, {e.key for e in photos}, target)
        target.photos += [e.key for e in photos]
        pl.lots_follow(target, stems_of(target))

    def take_out(pl: Plan, keys: set[str], target: Group | None = None) -> None:
        """Retire des photos de leurs groupes et de la zone d'attente ; un groupe ainsi vidé (sauf `target`) où rien n'a
        été saisi disparaît."""
        left = [g for g in pl.groups if g is not target and keys.intersection(g.photos)]
        for g in left:
            g.photos[:] = [k for k in g.photos if k not in keys]
        pl.groups[:] = [g for g in pl.groups if g.photos or not g.bare or not any(g is x for x in left)]
        pl.waiting[:] = [w for w in pl.waiting if w.photo not in keys]

    def stems_of(g: Group) -> dict[str, list[str]]:
        """Toutes les photos (noms de base) des lots du groupe, mises de côté comprises."""
        known = g.lots.intersection(atelier.lots())
        return {lot: [e.stem for e in atelier.photos(lot)] for lot in known}

    @r.get("/plan")
    def get_plan():
        """Groupes du plan : ceux qui ont un nom et une date d'abord, dans l'ordre des chemins."""
        p, error = plan()
        index = entries(p)
        dates = dates_of(p, index)
        blocked = blockers(p, dates)
        out = [_group_out(g, index, library, dates[g.id], blocked[g.id]) for g in p.groups]
        out.sort(key=lambda g: (g["path"] is None, g["start"], g["name"].casefold()))
        waiting = [index[w.photo].id for w in p.waiting if w.photo in index]  # dans l'ordre où on les a sorties
        return _json({"groups": out, "waiting": waiting, "plan_error": error})

    @r.get("/photos")
    def all_photos(state: PhotoState | None = None):
        """Photos de tous les lots (lot puis nom), éventuellement d'un seul état."""
        p, error = plan()
        wanted = [
            (i, e)
            for _, photos in lots(p)
            for i, e in enumerate(photos)
            if state is None or (e.data.state == state and not e.error)
        ]
        taken = shot_map([e for _, e in wanted], p)
        dates = dates_of(p, entries(p))
        out = [_photo_out(e, p, i, dates, taken.get(e.id)) for i, e in wanted]
        return _json({"photos": out, "plan_error": error})

    @r.get("/groups/{gid}")
    def get_group(gid: str, aside: bool = False):
        """Un groupe et ses photos dans l'ordre d'export. `aside` : avec, à leur place (ordre du lot), les photos mises
        de côté pendant sa retouche (étape Retoucher : montrées grisées, on peut les reprendre)."""
        p = read_plan_or_409()
        g = group_in(p, gid)
        index = entries(p)
        ranks = {e.key: i for _, photos in lots(p) for i, e in enumerate(photos)}
        keys = [k for k in g.photos if k in index]
        if aside:
            for k in p.aside_in(gid):
                if k in index and k in ranks and index[k].data.state == PhotoState.DISCARDED:
                    keys = _at_rank(keys, k, ranks)
        taken = shot_map([index[k] for k in keys], p)
        dates = dates_of(p, index, [g])
        photos = [_photo_out(index[k], p, ranks[k], dates, taken.get(index[k].id)) for k in keys]
        return _json({"group": group_out(gid, p, index), "photos": photos})

    @r.post("/groups", status_code=201)
    def create_group(body: NewGroupBody):
        """Nouveau groupe, vide ou avec `photos` (retirées de leur groupe, ou reprises si elles étaient mises de
        côté) ; sans label, il s'appelle « Groupe N »."""
        g = build_group(body)
        index = entries()
        photos = resolve(body.photos, index)

        def fn(pl: Plan) -> None:
            check_move(pl, g, photos, index)
            pl.groups.append(g)
            move(pl, g, photos, body.keep)

        p = change(fn)
        remember(g.place, g.geo)
        return group_out(g.id, p, entries(p))

    @r.patch("/groups/{gid}")
    def edit_group(gid: str, body: GroupBody):
        """Date, label, lieu, tags, options du groupe. Ce qui change vaut pour toutes ses photos, sauf ce qui est saisi
        sur l'une d'elles (`values.regrouped`). Retouche commencée : EXIF et cadre ne changent plus (409)."""
        index = entries()

        def fn(pl: Plan) -> None:
            i = pl.groups.index(group_in(pl, gid))
            was, g = pl.groups[i], build_group(body, pl.groups[i])
            if _frame(g.options) != _frame(was.options) and stage(was, index) != "open":
                raise HTTPException(409, "retouche commencée : l'EXIF et le cadre ne changent qu'en l'annulant")
            entered = {f for f in ("date", "tags", "options") if getattr(g, f) != getattr(was, f)}
            if (g.place, g.geo) != (was.place, was.geo):
                entered.add("place")
            replace(pl, i, g)
            if entered:
                rewrite(g, index, lambda data: regrouped(data, g, entered))

        p = change(fn)
        if body.geo:
            g = group_in(p, gid)
            remember(g.place, g.geo)
        return group_out(gid, p, entries(p))

    @r.post("/groups/{gid}/start")
    def start_group(gid: str, body: StartBody):
        """Début de la retouche (homelab#487) : options du groupe, et nom, date, lieu ou tags s'ils sont donnés. Elles
        valent pour toutes ses photos (`values.started`) ; le préréglage est retenu pour les autres groupes du lot."""
        index = entries()
        entered = {f for f in ("date", "place", "tags") if getattr(body, f)}

        def fn(pl: Plan) -> None:
            i = pl.groups.index(group_in(pl, gid))
            g = build_group(body, pl.groups[i])
            if stage(pl.groups[i], index) != "open":
                raise HTTPException(409, "retouche déjà commencée : annulez-la pour changer ses options")
            replace(pl, i, g)
            for e in (index[k] for k in g.photos if k in index and not index[k].error):
                data = started(e.data, g, entered)
                if body.develop and e.raw_file:
                    data = developed(data, body.develop, has_jpeg=e.jpeg is not None)
                if data != e.data:
                    atelier.write_photo(e.key, data)
            if body.preset:
                pl.presets |= dict.fromkeys(g.lots, body.preset)

        p = change(fn)
        if body.geo:
            g = group_in(p, gid)
            remember(g.place, g.geo)
        now = entries(p)
        if people and body.identify is not None:
            people.choose([now[k] for k in group_in(p, gid).photos if k in now], body.identify)
        return group_out(gid, p, now)

    @r.post("/groups/{gid}/check")
    def check_group(gid: str):
        """Valide d'un coup les photos du groupe encore à vérifier (celles qu'on ne retouche pas), une fois ses options
        choisies ; une photo en échec (JSON illisible) n'arrête pas les autres."""
        p = read_plan_or_409()
        g, index = group_in(p, gid), entries(p)
        if g.options is None:
            raise HTTPException(409, "options de retouche à choisir d'abord")
        updated, failed = 0, []
        for e in (index[k] for k in g.photos if k in index):
            if e.error:
                failed.append({"id": e.id, "error": e.error})
            elif e.data.state == PhotoState.TODO:
                try:
                    atelier.write_photo(e.key, e.data.model_copy(update={"state": PhotoState.CHECKED}))
                    updated += 1
                except (InvalidFile, ValueError, OSError) as err:
                    failed.append({"id": e.id, "error": getattr(err, "reason", str(err))})
        return {"updated": updated, "failed": failed}

    @r.post("/groups/{gid}/merge")
    def merge_groups(gid: str, body: MergeBody):
        """Réunit des groupes validés dans celui-ci (homelab#490), qui garde nom, date, lieu, tags et options ; leurs
        photos viennent à la suite, chacune avec son option EXIF. `keep` : elles gardent aussi les valeurs saisies de
        leur groupe. Les groupes réunis disparaissent."""
        index = entries()

        def fn(pl: Plan) -> None:
            target = group_in(pl, gid)
            others = [group_in(pl, x) for x in dict.fromkeys(body.groups) if x != gid]
            if not others:
                raise HTTPException(422, "choisissez un autre groupe à fusionner")
            if late := next((g for g in (target, *others) if stage(g, index) != "done"), None):
                raise HTTPException(409, f"« {late.name} » n'est pas validé : seuls des groupes validés fusionnent")
            move(pl, target, [index[k] for g in others for k in g.photos if k in index], body.keep)
            gone = {g.id for g in others}
            pl.groups[:] = [g for g in pl.groups if g.id not in gone]

        p = change(fn)
        return group_out(gid, p, entries(p))

    @r.post("/groups/{gid}/reset")
    def reset_group(gid: str):
        """Annule la retouche (homelab#487) : le groupe revient à l'étape Trier et grouper, sans nom, date, lieu ni
        options, et ses photos sont à valider de nouveau. Ses tags et l'ordre restent, comme les sens, cadres, tags et
        descriptions des photos (`values.unstarted`). Les photos d'autres lots (fusion) forment un groupe par lot :
        Trier ne modifie que les groupes d'un seul."""
        index = entries()

        def fn(pl: Plan) -> None:
            g = group_in(pl, gid)
            rewrite(g, index, unstarted)
            g.label = g.date = g.place = g.geo = g.options = None
            by_lot: dict[str, list[str]] = {}
            for k in g.photos:
                by_lot.setdefault(k.split("/", 1)[0], []).append(k)
            here = g.start if g.start in by_lot else next(iter(by_lot), None)
            g.photos[:] = by_lot.pop(here, [])
            pl.groups += [Group(tags=g.tags, photos=keys) for keys in by_lot.values()]

        p = change(fn)
        return group_out(gid, p, entries(p))

    def replace(pl: Plan, i: int, g: Group) -> None:
        """Remplace un groupe ; la règle du plan (dossier déjà pris) est vérifiée avant de toucher aux photos."""
        Plan.model_validate({"groups": [x.model_dump() for x in (*pl.groups[:i], g, *pl.groups[i + 1 :])]})
        pl.groups[i] = g

    def rewrite(g: Group, index: dict[str, PhotoEntry], fn: Callable[[PhotoFile], PhotoFile]) -> None:
        """Réécrit le JSON des photos du groupe ; un JSON illisible est laissé tel quel (il reste signalé)."""
        for e in (index[k] for k in g.photos if k in index and not index[k].error):
            data = fn(e.data)
            if data != e.data:
                atelier.write_photo(e.key, data)

    @r.delete("/groups/{gid}", status_code=204)
    def delete_group(gid: str):
        """Supprime le groupe et ses valeurs : ses photos reviennent au groupe de départ de leur lot, avec leur option
        EXIF (rien n'est supprimé sur le disque)."""
        index = entries()

        def fn(pl: Plan) -> None:
            g = group_in(pl, gid)
            if g.start:
                raise HTTPException(409, "le groupe de départ d'un lot ne se supprime pas : il disparaît une fois vide")
            check_open(g, index)
            release(pl, g, [index[k] for k in g.photos if k in index], values=False)
            pl.groups.remove(g)

        change(fn)
        return Response(status_code=204)

    def check_open(g: Group, index: dict[str, PhotoEntry]) -> None:
        """Seul un groupe dont la retouche n'a pas commencé rend des photos au groupe de départ de leur lot."""
        if stage(g, index) != "open":
            raise HTTPException(409, f"la retouche de « {g.name} » a commencé : annulez-la d'abord")

    def release(pl: Plan, g: Group, photos: list[PhotoEntry], values: bool = True) -> None:
        """Sort des photos du groupe : sans autre groupe, elles reviennent à celui de départ de leur lot."""
        source = g if values else Group(id=g.id, options=g.options)
        for e in photos:
            data = moved(e.data, source, None)
            if data != e.data:
                atelier.write_photo(e.key, data)
        keys = {e.key for e in photos}
        g.photos[:] = [k for k in g.photos if k not in keys]

    @r.post("/groups/{gid}/photos")
    def add_photos(gid: str, req: MoveBody):
        """Ajoute des photos à la fin du groupe, dans l'ordre donné ; retirées de leur autre groupe, ou reprises si
        elles étaient mises de côté."""
        index = entries()
        photos = resolve(req.ids, index)

        def fn(pl: Plan) -> None:
            g = group_in(pl, gid)
            check_move(pl, g, photos, index)
            move(pl, g, photos, req.keep)

        p = change(fn)
        return group_out(gid, p, entries(p))

    @r.post("/groups/{gid}/photos/remove")
    def remove_photos(gid: str, req: PhotoIds):
        """Retire des photos du groupe : elles reviennent au groupe de départ de leur lot et gardent les valeurs de
        celui qu'elles quittent."""
        index = entries()
        photos = resolve(req.ids, index)

        def fn(pl: Plan) -> None:
            g = group_in(pl, gid)
            if g.start:
                raise HTTPException(409, "déjà dans le groupe de départ : déplacez-les dans un autre groupe")
            check_open(g, index)
            release(pl, g, [e for e in photos if e.key in g.photos])

        p = change(fn)
        return group_out(gid, p, entries(p))

    @r.post("/waiting")
    def put_waiting(req: PhotoIds):
        """Sort des photos de leurs groupes, validés, vers la zone d'attente (homelab#491) : ni exportées ni archivées,
        jusqu'à ce qu'on les repose (`POST /groups`, `…/photos`). Toutes ou aucune ; `waiting` : la zone d'attente."""
        index = entries()
        photos = resolve(req.ids, index)

        def fn(pl: Plan) -> None:
            leaving = [(e, g) for e in photos if not pl.is_waiting(e.key) for g in [pl.group_of(e.key)]]
            for e, g in leaving:
                if g is None:
                    raise HTTPException(409, f"{e.stem} est mise de côté : reprenez-la d'abord dans un groupe")
            stages = {g.id: stage(g, index) for _, g in leaving}
            if late := next((g for _, g in leaving if stages[g.id] != "done"), None):
                raise HTTPException(409, f"« {late.name} » n'est pas validé : terminez d'abord sa retouche")
            new = [Waiting(photo=e.key, source=g.model_copy(update={"photos": []})) for e, g in leaving]
            take_out(pl, {e.key for e, _ in leaving})
            pl.waiting += new

        p = change(fn)
        index = entries(p)
        return {"waiting": [index[w.photo].id for w in p.waiting if w.photo in index]}

    @r.put("/groups/{gid}/order")
    def reorder(gid: str, req: PhotoIds):
        """Nouvel ordre : exactement les photos présentes du groupe ; les clés sans image restent à la fin. Leurs lots
        suivent (`Plan.lots_follow`)."""
        index = entries()
        keys = [e.key for e in resolve(req.ids, index)]

        def fn(pl: Plan) -> None:
            g = group_in(pl, gid)
            present = [k for k in g.photos if k in index]
            if sorted(keys) != sorted(present):
                raise HTTPException(409, "l'ordre doit reprendre exactement les photos du groupe (rechargez la page)")
            g.photos[:] = keys + [k for k in g.photos if k not in index]
            pl.lots_follow(g, stems_of(g))

        p = change(fn)
        return group_out(gid, p, entries(p))

    # --- lieux : déjà utilisés, puis GeoNames (homelab#414) ---
    def remember(place: str | None, g: Geo | None) -> None:
        try:
            recent.add(place, g)
        except OSError:
            pass  # la liste des lieux récents n'est qu'une aide à la saisie

    def named_places(key: str) -> list[dict]:
        """Lieux déjà nommés qui répondent à `key`, une ligne par nom (sans casse ni accents) : les derniers choisis,
        puis les plus fréquents. Sa position : la dernière choisie, sinon la plus fréquente, sinon aucune. Des homonymes
        restent séparés quand GeoNames les distingue (`label`)."""
        out: list[dict] = []
        by_name: dict[str, list[dict]] = {}

        def keep(name: str, g: Geo | None, shots: int = 0) -> None:
            same = by_name.setdefault(geo.normalize(name) or name, [])
            label = g.label if g else None
            for m in same:
                if not label or m["label"] in (name, m["place"], label):
                    m["count"] += shots
                    if g and not m["geo"]:
                        m.update(geo=_geo(g), label=label or m["label"])
                    return
            same.append(
                {"place": name, "label": label or name, "geo": _geo(g) if g else None, "used": True, "count": shots}
            )
            out.append(same[-1])

        for name, g in recent.list(key, MAX_NAMED):
            keep(name, g)
        first = min(len(out), FIRST_RECENT)
        for g in plan()[0].groups:
            if g.place and geo.matches(key, g.place):
                keep(g.place, g.geo, len(g.photos))
        n = func.count()
        with runner.db.session() as s:
            names = s.scalars(
                select(Photo.place)
                .where(Photo.place.is_not(None))
                .group_by(Photo.place)
                .order_by(n.desc(), Photo.place)
            )
            names = [x for x in names if x.strip() and geo.matches(key, x)][:MAX_NAMED]
            rows = s.execute(
                select(Photo.place, Photo.lat, Photo.lon, n)
                .where(Photo.place.in_(names))
                .group_by(Photo.place, Photo.lat, Photo.lon)
                .order_by(n.desc(), Photo.place)
            ).all()
        for name, lat, lon, shots in rows:
            keep(name, None if lat is None or lon is None else Geo(lat=lat, lon=lon), shots)
        return (out[:first] + sorted(out[first:], key=lambda m: -m["count"]))[:MAX_NAMED]

    @r.get("/places")
    def places(q: str = "", limit: int = Query(8, ge=1, le=30)):
        """Lieux proposés pour `q`, sans tenir compte de la casse ni des accents : les lieux déjà nommés (choisis
        récemment, groupes de l'atelier, bibliothèque ; `geo` nul sans position), puis `limit` lieux GeoNames au plus ;
        `q` vide : les lieux déjà nommés seulement. `available` : faux tant que GeoNames n'est pas importé
        (`POST /places/import`) ; `importing`, `error` : où en est cet import."""
        key = geo.normalize(q)
        mine = named_places(key)
        taken = {(round(m["geo"]["lat"], 4), round(m["geo"]["lon"], 4)) for m in mine if m["geo"]}
        found = [
            {
                "place": p.name,
                "label": p.label,
                "geo": {"lat": p.lat, "lon": p.lon, "id": p.id, "label": p.label},
                "used": False,
            }
            for p in (geo.search(geodb, q, limit) if key and geodb else [])
            if (round(p.lat, 4), round(p.lon, 4)) not in taken
        ]
        return {
            "importing": geo_import is not None and geo_import.running,  # avant `available` : jamais ni l'un ni l'autre
            "error": geo_import.error if geo_import else None,
            "available": bool(geodb) and geo.available(geodb),
            "places": [*mine, *found],
        }

    @r.post("/places/import", status_code=202)
    def import_places():
        """Télécharge et importe les lieux GeoNames en tâche de fond ; suivre avec `GET /places`."""
        if geo_import is None:
            raise HTTPException(404, "base de lieux absente")
        geo_import.start()
        return {"importing": True}

    # --- exécution du plan ---
    @r.get("/execute/preview")
    def execute_preview(group: Annotated[list[str] | None, Query()] = None):
        """Récapitulatif : groupes demandés (absents = tous les groupes prêts), fichiers et métadonnées écrits,
        photos laissées dans l'atelier, écartées archivées ; `ready` : identifiants des groupes prêts."""
        try:
            prepared, discarded, ready = runner.preview(group)
        except InvalidFile as e:
            raise HTTPException(409, f"plan.json illisible, à corriger à la main : {e.reason}") from None
        except KeyError:
            raise HTTPException(404, "groupe introuvable") from None
        return {
            "groups": [_prepared_out(p) for p in prepared],
            "total": sum(len(p.items) for p in prepared),
            "discarded": [{"lot": lot, "count": len(es)} for lot, es in sorted(discarded.items())],
            "ready": ready,
            "running": runner.running,
            "exiftool": exiftool_available(),
        }

    @r.post("/execute", status_code=202)
    def execute(body: RunBody):
        """Lance l'exécution en tâche de fond ; suivre avec `GET /execute`."""
        if not exiftool_available():
            raise HTTPException(503, "exiftool absent")
        try:
            runner.start(body.groups)
        except Busy as e:
            raise HTTPException(409, str(e)) from None
        except InvalidFile as e:
            raise HTTPException(409, f"plan.json illisible, à corriger à la main : {e.reason}") from None
        except KeyError:
            raise HTTPException(404, "groupe introuvable") from None
        except ValueError as e:
            raise HTTPException(422, str(e)) from None
        return runner.status()

    @r.get("/execute")
    def execute_status():
        """Progression et résultat de la dernière exécution (depuis le démarrage de l'API)."""
        return runner.status()

    return r


_first_error = first_error  # nom historique dans ce module


def _file_date(e: PhotoEntry) -> datetime | None:
    """Date de modification du fichier dont on lit l'EXIF, lue dans l'index de l'atelier (homelab#479)."""
    stamp = e.stamps.get(source_of(e).name)
    return datetime.fromtimestamp(stamp[1] / 1e9) if stamp else None


def developed(data: PhotoFile, develop: DevelopBody, *, has_jpeg: bool) -> PhotoFile:
    """Photo avec le fichier et la balance demandés ; sans JPEG, le RAW est déjà le seul fichier."""
    source = develop.source if has_jpeg else None
    wb = develop.wb if source != Source.JPEG else "camera"
    return data.model_copy(update={"source": source, "raw": normalize_raw({**data.raw, "wb": wb})})


def _twin(src: Path, dest: Path) -> None:
    """`dest`, même image que `src`, sans rien écraser : lien dur, sinon copie avec sa date."""
    try:
        os.link(src, dest)
    except FileExistsError:
        raise
    except OSError:  # système de fichiers sans liens durs
        with src.open("rb") as a, dest.open("xb") as b:
            shutil.copyfileobj(a, b)
        shutil.copystat(src, dest)


def _at_rank(keys: list[str], key: str, ranks: dict[str, int]) -> list[str]:
    """`keys` avec `key` avant la première photo de son lot qui la suit dans l'ordre du lot (sinon après la dernière
    de son lot, sinon à la fin)."""
    lot = key.split("/", 1)[0]
    same = [i for i, k in enumerate(keys) if k.split("/", 1)[0] == lot]
    after = next((i for i in same if ranks.get(keys[i], -1) > ranks[key]), None)
    at = after if after is not None else (same[-1] + 1 if same else len(keys))
    return [*keys[:at], key, *keys[at:]]


def _remove(plan: Plan, key: str) -> None:
    """Sort une photo mise de côté de son groupe, qui disparaît s'il est vidé sans que rien n'y ait été saisi. En
    retouche (options du groupe choisies), le groupe est retenu : elle y reste visible, grisée, et y revient si on la
    reprend."""
    plan.waiting[:] = [w for w in plan.waiting if w.photo != key]
    for g in plan.groups:
        if key in g.photos:
            g.photos.remove(key)
            if not g.photos and g.bare:
                plan.groups.remove(g)
            elif g.options is not None:
                plan.set_aside(key, g)
            return
