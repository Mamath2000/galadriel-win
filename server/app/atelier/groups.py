"""Groupes de l'atelier : date partielle, options de retouche, chemin dans la bibliothèque, plan.

**On groupe avant de retoucher** (homelab#485) : une photo de l'atelier est toujours dans un groupe, mise de côté, ou en
zone d'attente entre deux groupes validés (`Plan.waiting`, homelab#491).
Chaque lot a un groupe de départ (`Group.start`) où vont les photos sans autre groupe (`Plan.settle`) ; il porte le nom
du lot tant qu'on ne lui en donne pas un, et disparaît une fois vide. Nom et date sont facultatifs jusqu'à l'export.

Un groupe nommé et daté devient un dossier de la bibliothèque : `<YYYY>/<YYYY-MM-DD - Label>`, `xx` pour un mois ou
un jour inconnu (`1987/1987-07-xx - Vacances`). L'année est toujours connue. Les fichiers exportés prennent le nom du
groupe suivi de leur rang : `1987-07-xx - Vacances - 001.jpg`.
"""

from __future__ import annotations

import hashlib
import re
import secrets
from datetime import date, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator, model_validator

from ..db.models import DatePrecision, TagCategory
from ..service import safe_group

PLAN_VERSION = 2  # 1 : date et label obligatoires, profil par lot (`kinds`) ; repris à la lecture (`Plan._upgrade`)
CropRatio = Literal["orig", "1:1", "4:3", "3:2", "16:9"]  # `orig` : proportion du fichier (homelab#478)
Exif = Literal["keep", "erase"]  # EXIF d'origine gardé ou effacé à l'export
_NAME_DATE = re.compile(r"^(\d{4})-(\d{2}|xx)-(\d{2}|xx)$")
_ISO_DATE = re.compile(r"^(\d{4})(?:-(\d{2}))?(?:-(\d{2}))?$")
_KEY_PART_BAD = re.compile(r"[\\/\x00-\x1f]")


class PartialDate(BaseModel):
    """Date connue à l'année, au mois ou au jour (pas de jour sans mois)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    year: int = Field(ge=1800, le=2100)
    month: int | None = Field(None, ge=1, le=12)
    day: int | None = Field(None, ge=1, le=31)

    @model_validator(mode="after")
    def _check(self) -> PartialDate:
        if self.day is not None:
            if self.month is None:
                raise ValueError("jour sans mois")
            date(self.year, self.month, self.day)  # ValueError si le jour n'existe pas (30 février)
        return self

    @property
    def precision(self) -> DatePrecision:
        if self.month is None:
            return DatePrecision.YEAR
        return DatePrecision.MONTH if self.day is None else DatePrecision.DAY

    @property
    def label(self) -> str:
        """Forme du nom de groupe : `1987-07-xx`."""
        mm = f"{self.month:02d}" if self.month else "xx"
        dd = f"{self.day:02d}" if self.day else "xx"
        return f"{self.year:04d}-{mm}-{dd}"

    @property
    def iso(self) -> str:
        """Forme courte, celle de `Metadata.date_taken` : `1987`, `1987-07`, `1987-07-14`."""
        return self.label.split("-xx")[0]

    @classmethod
    def parse(cls, value: str) -> PartialDate:
        """Lit `1987-07-xx` (forme du nom de groupe) ou `1987-07` (forme courte) ; la précision vient des `xx`."""
        value = value.strip()
        m = _NAME_DATE.match(value) or _ISO_DATE.match(value)
        if not m:
            raise ValueError(f"date invalide : {value!r}")
        y, mo, d = (None if p in (None, "xx") else int(p) for p in m.groups())
        return cls(year=y, month=mo, day=d)


def check_photo_key(key: str) -> str:
    """Valide une clé de photo `<lot>/<nom de base>` : deux segments, ni `..`, ni fichier caché."""
    parts = key.split("/")
    if len(parts) != 2:
        raise ValueError(f"clé de photo invalide : {key!r}")
    for p in parts:
        if not p or p != p.strip() or p.startswith(".") or _KEY_PART_BAD.search(p) or len(p) > 200:
            raise ValueError(f"clé de photo invalide : {key!r}")
    return key


class PhotoTag(BaseModel):
    """Tag d'une photo ou d'un groupe : catégorie et nom."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    category: TagCategory = TagCategory.THEME
    name: str = Field(min_length=1, max_length=255)


class Geo(BaseModel):
    """Coordonnées d'un lieu (degrés décimaux), choisies dans GeoNames ou reprises d'un lieu déjà utilisé."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    id: int | None = None  # geonameid
    label: str | None = Field(None, max_length=300)  # « Neuville-de-Poitou — Vienne, Nouvelle-Aquitaine »


def merge_tags(*lists: list[PhotoTag]) -> list[PhotoTag]:
    """Tags mis bout à bout, sans doublon de nom (sans tenir compte de la casse) : le premier l'emporte."""
    seen: set[str] = set()
    out: list[PhotoTag] = []
    for tags in lists:
        for t in tags:
            if t.name.casefold() not in seen:
                seen.add(t.name.casefold())
                out.append(t)
    return out


class RetouchOptions(BaseModel):
    """Options de retouche d'un groupe : elles valent pour toutes ses photos (sauf `exif`, attaché à chaque photo quand
    elle change de groupe : `PhotoFile.exif`)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    exif: Exif = "keep"
    # EXIF gardé : la date et le GPS du groupe ne font que compléter ce qui manque, sauf `write_date` et `replace`.
    write_date: bool = False
    gps: Literal["missing", "replace"] = "missing"
    crop: Literal["fixed", "free"] = "fixed"  # cadre à proportion conservée, ou quatre coins libres
    ratio: CropRatio | None = None  # cadre fixe ; None : format reconnu (avec détection) ou image entière
    detect: bool = False  # détection des bords


# Préréglages : photos du téléphone, numérisations.
PRESETS: dict[str, RetouchOptions] = {
    "phone": RetouchOptions(),
    "scans": RetouchOptions(exif="erase", write_date=True, gps="replace", detect=True),
}


def _new_id() -> str:
    return secrets.token_hex(6)


def start_id(lot: str, n: int = 0) -> str:
    """Identifiant du groupe de départ d'un lot : toujours le même, pour qu'il puisse être montré avant d'être écrit.
    `n` : les précédents sont pris par d'anciens groupes de départ, nommés depuis."""
    return hashlib.sha1(f"start:{lot}:{n}".encode()).hexdigest()[:12]


class Group(BaseModel):
    """Un groupe du plan : futur dossier de la bibliothèque, photos dans l'ordre d'export."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(default_factory=_new_id, pattern=r"^[0-9a-z]{6,32}$")
    start: str | None = None  # groupe de départ de ce lot ; None dès qu'il a un nom
    number: int | None = Field(None, ge=1)  # nom provisoire « Groupe N »
    date: PartialDate | None = None  # None : héritée de la première photo (`values.group_dates`), jamais écrite ici
    label: str | None = Field(None, max_length=80)
    options: RetouchOptions | None = None  # None : pas encore choisies
    place: str | None = Field(None, max_length=200)
    geo: Geo | None = None  # coordonnées du lieu (GPS à l'export) ; jamais sans lieu
    tags: list[PhotoTag] = []  # appliqués à toutes les photos du groupe à l'export
    photos: list[str] = []

    @field_validator("tags")
    @classmethod
    def _dedupe_tags(cls, v: list[PhotoTag]) -> list[PhotoTag]:
        return merge_tags(v)

    @field_validator("label")
    @classmethod
    def _check_label(cls, v: str | None) -> str | None:
        v = " ".join(v.split()) if v else None
        if not v:
            return None
        if "/" in v or "\\" in v or v.endswith("."):
            raise ValueError(f"label invalide : {v!r}")
        return v

    @field_validator("place")
    @classmethod
    def _check_place(cls, v: str | None) -> str | None:
        v = " ".join(v.split()) if v else None
        return v or None

    @field_validator("photos")
    @classmethod
    def _check_photos(cls, v: list[str]) -> list[str]:
        for key in v:
            check_photo_key(key)
        if len(set(v)) != len(v):
            raise ValueError("photo en double dans le groupe")
        return v

    @model_validator(mode="after")
    def _check_geo(self) -> Group:
        if self.geo and not self.place:
            raise ValueError("coordonnées sans lieu")
        return self

    @model_validator(mode="after")
    def _check_path(self) -> Group:
        if self.label:
            self.start = None  # nommé : un groupe comme les autres
            day = self.date or PartialDate(year=2000)
            safe_group(f"{day.year:04d}/{day.label} - {self.label}")  # caractères interdits, longueur
        return self

    @property
    def complete(self) -> bool:
        """Nom et date connus : le groupe a un dossier."""
        return self.date is not None and self.label is not None

    @property
    def bare(self) -> bool:
        """Rien n'y a été saisi : il disparaît avec sa dernière photo."""
        return not (self.label or self.date or self.place or self.tags)

    @property
    def name(self) -> str:
        """Nom du dossier (`1987-07-xx - Vacances`), ou nom provisoire tant qu'il manque le label ou la date."""
        if self.label:
            return f"{self.date.label} - {self.label}" if self.date else self.label
        return self.start or (f"Groupe {self.number}" if self.number else "Groupe sans nom")

    @property
    def path(self) -> Path:
        """Chemin relatif dans la bibliothèque : `1987/1987-07-xx - Vacances` ; `ValueError` sans nom ou sans date."""
        if not self.complete:
            raise ValueError(f"« {self.name} » : nom et année requis")
        return safe_group(f"{self.date.year:04d}/{self.name}")

    @property
    def lots(self) -> set[str]:
        return {key.split("/", 1)[0] for key in self.photos}

    def dated(self, when: PartialDate | None) -> Group:
        """Copie avec sa date effective (héritée si elle n'est pas saisie)."""
        return self if self.date or when is None else self.model_copy(update={"date": when})

    def file_name(self, rank: int, ext: str = ".jpg", last: int | None = None) -> str:
        """Nom du fichier exporté de rang `rank` (1, 2…) : `1987-07-xx - Vacances - 001.jpg`.

        `last` : plus grand numéro de la série (par défaut le nombre de photos), qui fixe le nombre de chiffres.
        """
        width = max(3, len(str(last if last is not None else len(self.photos))))
        return f"{self.name} - {rank:0{width}d}{ext}"


class Waiting(BaseModel):
    """Photo validée sortie de son groupe, à reposer dans un autre (homelab#491). `source` : ce groupe tel qu'elle l'a
    quitté, sans ses photos. Le JSON de la photo ne change qu'en la reposant, comme si elle venait droit de ce groupe ;
    reposée dans le même, elle n'a pas changé."""

    model_config = ConfigDict(extra="forbid")

    photo: str
    source: Group

    @field_validator("photo")
    @classmethod
    def _check_photo(cls, v: str) -> str:
        return check_photo_key(v)


class Aside(BaseModel):
    """Photo mise de côté pendant sa retouche (options du groupe choisies) : le groupe qu'elle a quitté la montre grisée
    à sa place, et elle y revient si on la reprend (`Plan.take_back`)."""

    model_config = ConfigDict(extra="forbid")

    photo: str
    group: str

    @field_validator("photo")
    @classmethod
    def _check_photo(cls, v: str) -> str:
        return check_photo_key(v)


Origin = Literal["mobile", "inbox"]  # reçue du serveur (synchro des téléphones), ou de la boîte d'arrivée de ce PC


class Plan(BaseModel):
    """`plan.json` : les groupes, communs à tous les lots (une photo appartient à un groupe au plus), et l'ordre des
    photos de chaque lot choisi à l'étape Trier (`lots` : lot → noms de base ; les photos absentes de la liste
    viennent après, par nom). `waiting` : zone d'attente, photos validées hors de tout groupe. `aside` : photos mises
    de côté pendant la retouche, et leur groupe. `presets` : dernier préréglage choisi dans chaque lot. `arrived` :
    dernière arrivée de photos dans chaque lot, qui donne l'ordre de l'écran Lots. `origins` : d'où viennent les photos
    de chaque lot, les deux s'il a été alimenté des deux côtés ; absent : pas noté."""

    model_config = ConfigDict(extra="forbid")

    version: int = PLAN_VERSION
    groups: list[Group] = []
    waiting: list[Waiting] = []
    aside: list[Aside] = []
    lots: dict[str, list[str]] = {}
    presets: dict[str, str] = {}
    arrived: dict[str, datetime] = {}
    origins: dict[str, list[Origin]] = {}
    # Plan figé (`freeze`, homelab#479) : groupe de chaque photo et rang dans son lot, calculés une fois.
    _owners: dict[str, Group] | None = PrivateAttr(None)
    _ranks: dict[str, dict[str, int]] = PrivateAttr(default_factory=dict)

    def freeze(self) -> Plan:
        """Plan en lecture seule (celui que garde l'index de l'atelier) : `group_of` et `ordered` en temps constant.
        Un plan figé ne doit plus être modifié sur place."""
        owners: dict[str, Group] = {}
        for g in self.groups:
            for key in g.photos:
                owners.setdefault(key, g)
        self._owners = owners
        return self

    def __eq__(self, other: object) -> bool:  # le contenu seul : un plan figé égale sa copie non figée
        if not isinstance(other, Plan):
            return NotImplemented
        return self.model_dump() == other.model_dump()

    __hash__ = None  # type: ignore[assignment]

    @model_validator(mode="before")
    @classmethod
    def _upgrade(cls, data: object) -> object:
        """Plan de version 1 : mêmes groupes, même ordre ; le profil d'un lot devient son dernier préréglage et les
        options de ses groupes. Un groupe à cheval sur des lots de profils différents reste sans options : elles sont à
        choisir avant l'export."""
        if not isinstance(data, dict) or data.get("version", 1 if "kinds" in data else PLAN_VERSION) != 1:
            return data
        data = {**data, "version": PLAN_VERSION}
        kinds = data.pop("kinds", None) or {}
        data["presets"] = kinds
        if isinstance(kinds, dict) and isinstance(data.get("groups"), list):
            groups = []
            for g in data["groups"]:
                if isinstance(g, dict) and isinstance(g.get("photos"), list):
                    found = {kinds.get(str(key).split("/", 1)[0]) for key in g["photos"]}
                    preset = PRESETS.get(next(iter(found)) or "") if len(found) == 1 else None
                    if preset:
                        g = {**g, "options": preset.model_dump()}
                groups.append(g)
            data["groups"] = groups
        return data

    @field_validator("version")
    @classmethod
    def _check_version(cls, v: int) -> int:
        if v != PLAN_VERSION:
            raise ValueError(f"version de plan non prise en charge : {v}")
        return v

    @field_validator("lots")
    @classmethod
    def _check_lots(cls, v: dict[str, list[str]]) -> dict[str, list[str]]:
        for lot, stems in v.items():
            for stem in stems:
                check_photo_key(f"{lot}/{stem}")
            if len(set(stems)) != len(stems):
                raise ValueError(f"photo en double dans l'ordre du lot {lot}")
        return v

    @field_validator("presets")
    @classmethod
    def _check_presets(cls, v: dict[str, str]) -> dict[str, str]:
        for lot, preset in v.items():
            check_photo_key(f"{lot}/x")
            if preset not in PRESETS:
                raise ValueError(f"préréglage inconnu : {preset}")
        return v

    @model_validator(mode="after")
    def _check(self) -> Plan:
        ids: set[str] = set()
        paths: set[str] = set()
        owner: dict[str, str] = {}
        for g in self.groups:
            if g.id in ids:
                raise ValueError(f"identifiant de groupe en double : {g.id}")
            ids.add(g.id)
            for key in g.photos:
                if key in owner:
                    raise ValueError(f"photo dans deux groupes : {key}")
                owner[key] = g.id
            # Seulement si la date est saisie : une date héritée change avec la première photo, le conflit est alors
            # vérifié à l'export. Insensible à la casse : la bibliothèque peut être servie par un système de fichiers
            # qui l'ignore. Un groupe vide n'exporte rien : il ne gêne pas (homelab#491).
            if g.complete and g.photos:
                p = g.path.as_posix().casefold()
                if p in paths:
                    raise ValueError(f"deux groupes pour le même dossier : {g.path.as_posix()}")
                paths.add(p)
        for w in self.waiting:
            if w.photo in owner:
                raise ValueError(f"photo en attente et dans un groupe, ou deux fois en attente : {w.photo}")
            owner[w.photo] = ""
        return self

    def group(self, group_id: str) -> Group | None:
        return next((g for g in self.groups if g.id == group_id), None)

    def ordered(self, lot: str, stems: list[str]) -> list[str]:
        """Noms de base d'un lot dans l'ordre choisi ; ceux qui n'y sont pas à la fin, par nom."""
        if self._owners is None:
            pos = {s: i for i, s in enumerate(self.lots.get(lot, []))}
        else:
            pos = self._ranks.get(lot)
            if pos is None:
                pos = self._ranks[lot] = {s: i for i, s in enumerate(self.lots.get(lot, []))}
        return sorted(stems, key=lambda s: (pos.get(s, len(pos)), s))

    def forget(self, key: str) -> None:
        """Retire une photo (`<lot>/<nom de base>`) de son groupe, de l'attente, des photos mises de côté et de l'ordre
        de son lot : elle quitte l'atelier (export, archive)."""
        lot, stem = key.split("/", 1)
        for g in self.groups:
            if key in g.photos:
                g.photos.remove(key)
        self.waiting[:] = [w for w in self.waiting if w.photo != key]
        self.aside[:] = [a for a in self.aside if a.photo != key]
        if stem in self.lots.get(lot, []):
            self.lots[lot].remove(stem)
            if not self.lots[lot]:
                del self.lots[lot]

    def group_of(self, key: str) -> Group | None:
        """Groupe d'une photo (`<lot>/<nom de base>`), ou None."""
        if self._owners is not None:
            return self._owners.get(key)
        return next((g for g in self.groups if key in g.photos), None)

    def source_of(self, key: str) -> Group | None:
        """Groupe d'une photo, ou celui qu'elle a quitté si elle est en attente : d'où viennent ses valeurs."""
        return self.group_of(key) or next((w.source for w in self.waiting if w.photo == key), None)

    def is_waiting(self, key: str) -> bool:
        return any(w.photo == key for w in self.waiting)

    # --- groupe de départ (homelab#485) ---
    def is_settled(self, kept: dict[str, list[str]]) -> bool:
        """Vrai si `settle` n'aurait rien à changer. `kept` : photos non écartées de chaque lot (noms de base)."""
        waiting = {w.photo for w in self.waiting}
        keys = (f"{lot}/{s}" for lot, stems in kept.items() for s in stems)
        if any(k not in waiting and self.group_of(k) is None for k in keys):
            return False
        return not any(self._stale(g, kept) or _unnumbered(g) for g in self.groups)

    def settle(self, kept: dict[str, list[str]]) -> None:
        """Toute photo non écartée ni en attente a un groupe : celles qui n'en ont pas (arrivées, reprises, retirées
        d'un groupe) vont au groupe de départ de leur lot, à leur place dans l'ordre du lot. Un groupe de départ vide
        disparaît ; un groupe sans nom reçoit son numéro."""
        owned = {key for g in self.groups for key in g.photos} | {w.photo for w in self.waiting}
        for lot, stems in kept.items():
            orphans = [s for s in self.ordered(lot, stems) if f"{lot}/{s}" not in owned]
            if orphans:
                self.insert(self.start_group(lot), lot, orphans, stems)
        for g in self.groups:
            if stale := self._stale(g, kept):
                g.photos[:] = [k for k in g.photos if k not in stale]
        self.groups[:] = [g for g in self.groups if g.photos or not g.start]
        ids = {g.id for g in self.groups}
        self.aside[:] = [a for a in self.aside if a.group in ids]  # groupe exporté ou disparu
        for g in self.groups:
            if _unnumbered(g):
                g.number = self._next_number(g)

    @staticmethod
    def _stale(g: Group, kept: dict[str, list[str]]) -> set[str]:
        """Photos d'un groupe de départ qui n'y ont plus leur place : écartées ou retirées du disque. Dans un groupe
        saisi, elles restent et sont signalées (`missing`)."""
        if not g.start or g.start not in kept:
            return set()
        return {k for k in g.photos if k.startswith(f"{g.start}/")} - {f"{g.start}/{s}" for s in kept[g.start]}

    def _next_number(self, group: Group) -> int:
        """Numéro suivant parmi les groupes des mêmes lots (groupe vide : parmi tous)."""
        lots = group.lots
        return 1 + max((g.number or 0 for g in self.groups if not lots or g.lots & lots), default=0)

    def start_group(self, lot: str) -> Group:
        """Groupe de départ du lot, créé s'il n'existe pas."""
        found = next((g for g in self.groups if g.start == lot), None)
        if found:
            return found
        n = 0
        while self.group(start_id(lot, n)):
            n += 1
        g = Group(id=start_id(lot, n), start=lot)  # sans options : choisies au début de sa retouche (homelab#487)
        self.groups.append(g)
        return g

    def set_aside(self, key: str, group: Group) -> None:
        """Retient le groupe que quitte une photo mise de côté (la dernière fois compte)."""
        self.aside[:] = [a for a in self.aside if a.photo != key] + [Aside(photo=key, group=group.id)]

    def aside_in(self, group_id: str) -> list[str]:
        """Photos mises de côté depuis ce groupe, à montrer grisées."""
        return [a.photo for a in self.aside if a.group == group_id]

    def take_back(self, key: str, all_stems: list[str]) -> Group | None:
        """Photo mise de côté reprise : remise à sa place (ordre du lot) dans le groupe qu'elle a quitté, s'il existe
        encore, et retirée de tout autre ; rend ce groupe. Sinon rien ne change : elle va au groupe de départ de son lot
        (`settle`). `all_stems` : photos non écartées de son lot."""
        entry = next((a for a in self.aside if a.photo == key), None)
        self.aside[:] = [a for a in self.aside if a.photo != key]
        group = self.group(entry.group) if entry else None
        if group is None:
            return None
        for g in self.groups:
            if key in g.photos:
                g.photos.remove(key)
        self.waiting[:] = [w for w in self.waiting if w.photo != key]
        lot, stem = key.split("/", 1)
        self.insert(group, lot, [stem], all_stems)
        return group

    def insert(self, group: Group, lot: str, stems: list[str], all_stems: list[str]) -> None:
        """Ajoute au groupe des photos d'un lot, chacune avant la première photo qui la suit dans l'ordre du lot : un
        ordre réglé à la main dans le groupe est gardé."""
        rank = {f"{lot}/{s}": i for i, s in enumerate(self.ordered(lot, list({*all_stems, *stems})))}
        new = sorted((f"{lot}/{s}" for s in stems), key=rank.__getitem__, reverse=True)
        out: list[str] = []
        for k in group.photos:
            while new and rank.get(k, -1) > rank[new[-1]]:
                out.append(new.pop())
            out.append(k)
        group.photos[:] = out + new[::-1]

    def set_lot_order(self, lot: str, stems: list[str]) -> None:
        """Ordre du lot (étape Trier) ; son groupe de départ le suit, les groupes saisis gardent le leur."""
        self.lots[lot] = stems
        rank = {f"{lot}/{s}": i for i, s in enumerate(stems)}
        for g in self.groups:
            if g.start == lot:
                g.photos.sort(key=lambda k: rank.get(k, len(rank)))

    def lots_follow(self, group: Group, stems: dict[str, list[str]]) -> None:
        """L'ordre choisi dans un groupe vaut aussi dans ses lots, que suit l'étape Retoucher (homelab#486) : ses photos
        y échangent leurs places, les autres ne bougent pas. `stems` : toutes les photos de chaque lot."""
        for lot in group.lots & stems.keys():
            order, present = self.ordered(lot, stems[lot]), set(stems[lot])
            mine = [s for s in (k.split("/", 1)[1] for k in group.photos if k.startswith(f"{lot}/")) if s in present]
            places, queue = set(mine), iter(mine)
            new = [next(queue) if s in places else s for s in order]
            if new != order:
                self.lots[lot] = new


def _unnumbered(g: Group) -> bool:
    return not (g.label or g.start or g.number)
