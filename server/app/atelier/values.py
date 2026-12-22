"""Valeurs d'une photo de l'atelier (homelab#485) : d'où viennent sa date, son lieu, ses tags et son EXIF.

Priorité : **saisie sur la photo**, puis valeurs du groupe, puis EXIF gardé. Les valeurs du groupe sont lues en direct ;
une photo qui change de groupe garde celles de l'ancien (`PhotoFile.inherited`), sauf demande contraire.

Quand l'EXIF est gardé, la date et les coordonnées d'un groupe ne remplacent celles de la photo que si une option le
demande (`write_date`, `gps: replace`) ; sinon elles complètent ce qui manque, et la date sert au nom du dossier.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from .files import Inherited, PhotoEntry, PhotoFile, PhotoState
from .groups import Exif, Geo, Group, PartialDate, PhotoTag, Plan, RetouchOptions, merge_tags
from .shots import Shot, Shots

Origin = Literal["group", "photo", "exif"]  # date saisie sur le groupe, ou de sa première photo (saisie, EXIF)
Source = Literal["photo", "kept", "group", "exif"]  # valeur d'une photo ; `kept` : gardée du groupe qu'elle a quitté


@dataclass(frozen=True)
class GroupDate:
    date: PartialDate | None = None
    origin: Origin | None = None


@dataclass(frozen=True)
class Values:
    """Ce qui vaut pour une photo ; `write_*` : remplace l'EXIF gardé (sinon, seulement s'il manque)."""

    date: PartialDate | None
    write_date: bool
    place: str | None
    geo: Geo | None
    write_gps: bool
    tags: list[PhotoTag]  # du groupe, puis de la photo
    date_from: Source | None = None
    place_from: Source | None = None

    def keeps_date(self, shot: Shot | None) -> bool:
        """La date et l'heure de l'EXIF restent dans le fichier (`shot` : seulement si l'EXIF est gardé)."""
        return shot is not None and shot.taken is not None and not self.write_date

    def keeps_gps(self, shot: Shot | None) -> bool:
        """Le GPS de l'EXIF reste dans le fichier : rien ne le remplace."""
        return shot is not None and shot.has_gps and not (self.write_gps and self.geo)


def exif_of(data: PhotoFile, group: Group | None) -> Exif | None:
    """EXIF gardé ou effacé : l'option attachée à la photo, sinon celle de son groupe ; None si rien n'est choisi."""
    return data.exif or (group.options.exif if group and group.options else None)


def exif_mode(plan: Plan, entry: PhotoEntry) -> Exif | None:
    return exif_of(entry.data, plan.source_of(entry.key))


def group_dates(groups: Iterable[Group], index: dict[str, PhotoEntry], shots: Shots) -> dict[str, GroupDate]:
    """Date de chaque groupe, par identifiant : la sienne, sinon celle de sa première photo. L'EXIF d'une photo qui sera
    effacé ne compte pas : celui d'un scan donne le jour de la numérisation."""
    out: dict[str, GroupDate] = {}
    first: dict[str, PhotoEntry] = {}
    for g in groups:
        if g.date:
            out[g.id] = GroupDate(g.date, "group")
            continue
        out[g.id] = GroupDate()
        e = next((index[k] for k in g.photos if k in index), None)
        if e is None:
            continue
        own = e.data.date or (e.data.inherited.date if e.data.inherited else None)
        if own:
            out[g.id] = GroupDate(own, "photo")
        elif exif_of(e.data, g) != "erase":
            first[g.id] = e
    taken = shots.get(list(first.values())) if first else {}
    for gid, e in first.items():
        if e.id in taken and (day := taken[e.id].day):
            out[gid] = GroupDate(day, "exif")
    return out


def resolve(data: PhotoFile, group: Group | None, group_date: PartialDate | None = None) -> Values:
    """Valeurs de la photo. `group_date` : date effective du groupe (`group_dates`), sinon sa date saisie.

    L'EXIF gardé attaché à la photo elle-même (`data.exif`, elle vient d'un autre groupe) n'est jamais remplacé par les
    valeurs du groupe : elles le complètent (homelab#490). Sinon, fusionner des photos du téléphone dans un groupe de
    numérisations leur donnerait la date des numérisations."""
    options = (group.options if group else None) or RetouchOptions()
    if data.exif == "keep":
        options = options.model_copy(update={"write_date": False, "gps": "missing"})
    old = data.inherited
    date_from: Source
    place_from: Source
    if data.date:
        when, write_date, date_from = data.date, True, "photo"
    elif old and old.date:
        when, write_date, date_from = old.date, old.write_date, "kept"
    else:
        when, write_date, date_from = group_date or (group.date if group else None), options.write_date, "group"
    if data.place:
        place, geo, write_gps, place_from = data.place, data.geo, True, "photo"
    elif old and old.place:
        place, geo, write_gps, place_from = old.place, old.geo, old.gps == "replace", "kept"
    else:
        place, geo, write_gps, place_from = (
            group.place if group else None,
            group.geo if group else None,
            options.gps == "replace",
            "group",
        )
    shared = old.tags if old and old.tags else (group.tags if group else [])
    return Values(
        when,
        write_date,
        place,
        geo,
        write_gps,
        merge_tags(shared, data.tags),
        date_from if when else None,
        place_from if place else None,
    )


def without_group_values(data: PhotoFile, group: Group | None, exif: Exif | None) -> PhotoFile:
    """Copie sans la date ni le lieu qui répètent ce que la photo aurait sans eux (à appliquer avant écriture). Une
    saisie qui remplace l'EXIF gardé, là où la valeur du groupe ne le ferait pas, n'est pas une répétition."""
    if group is None:
        return data
    base = resolve(data.model_copy(update={"date": None, "place": None, "geo": None}), group)
    erased = exif != "keep"
    update: dict = {}
    if data.date and data.date == base.date and (erased or base.write_date):
        update["date"] = None
    if data.place and data.place == base.place and data.geo == base.geo and (erased or base.write_gps or not data.geo):
        update |= {"place": None, "geo": None}
    return data.model_copy(update=update) if update else data


def moved(data: PhotoFile, source: Group | None, target: Group | None, *, keep: bool = True) -> PhotoFile:
    """Photo qui quitte `source` pour `target` (None : mise de côté, ou retour au groupe de départ). Son option EXIF la
    suit toujours ; `keep` : elle garde aussi les valeurs saisies de l'ancien groupe, et l'EXIF que le nouveau
    remplacerait (`resolve`) ; sinon elle prend celles du nouveau. De retour dans le groupe quitté (zone d'attente,
    homelab#491) : elle est comme avant de le quitter."""
    if keep and source and target and source.id == target.id:
        mode = exif_of(data, source)
        return data if exif_of(data, target) == mode else data.model_copy(update={"exif": mode})
    old = data.inherited if keep else None
    if keep and source and (source.date or source.place or source.tags):
        options = source.options or RetouchOptions()
        kept = old or Inherited(group=source.id)
        update: dict = {}
        if source.date and not kept.date:
            update |= {"date": source.date, "write_date": options.write_date}
        if source.place and not kept.place:
            update |= {"place": source.place, "geo": source.geo, "gps": options.gps}
        if source.tags and not kept.tags:
            update["tags"] = list(source.tags)
        old = kept.model_copy(update=update)
    if old and target and old.group == target.id:
        old = None

    mode = exif_of(data, source)
    same = target and target.options and target.options.exif == mode
    exif = None if same and not (keep and mode == "keep" and _overwrites(data, source, target)) else mode
    return data.model_copy(update={"inherited": old, "exif": exif})


def _overwrites(data: PhotoFile, source: Group | None, target: Group) -> bool:
    """Les options de `target` remplaceraient dans l'EXIF ce que celles de `source` y laissent."""
    old = (source.options if source else None) or RetouchOptions()
    if data.exif == "keep":  # rien n'y était déjà remplacé
        old = RetouchOptions()
    new = target.options or RetouchOptions()
    return (new.write_date and not old.write_date) or (new.gps == "replace" and old.gps != "replace")


def without_kept(data: PhotoFile, entered: set[str]) -> PhotoFile:
    """Photo dont le groupe reçoit de nouvelles valeurs (`entered` : `date`, `place`, `tags`) : elles passent avant
    celles gardées d'un ancien groupe, dont les tags sont repris sur la photo. Ce qui est saisi sur la photo reste."""
    if (old := data.inherited) is None:
        return data
    update: dict = {}
    drop: dict = {}
    if "date" in entered:
        drop |= {"date": None, "write_date": False}
    if "place" in entered:
        drop |= {"place": None, "geo": None, "gps": "missing"}
    if "tags" in entered:
        drop["tags"] = []
        update["tags"] = merge_tags(data.tags, old.tags)
    old = old.model_copy(update=drop)
    update["inherited"] = old if old.date or old.place or old.tags else None
    return data.model_copy(update=update)


def regrouped(data: PhotoFile, group: Group, entered: set[str]) -> PhotoFile:
    """Photo d'un groupe qu'on modifie (homelab#490). `entered` : ce qui a changé (`date`, `place`, `tags`, `options`).
    Une date, un lieu ou une façon de les écrire choisis pour le groupe valent aussi pour l'EXIF qu'elle protégeait en
    arrivant, sauf si le groupe efface le sien : là, l'option reste attachée à la photo."""
    data = without_kept(data, entered)
    if entered & {"date", "place", "options"} and group.options and data.exif == group.options.exif:
        data = data.model_copy(update={"exif": None})
    return data


def started(data: PhotoFile, group: Group, entered: set[str]) -> PhotoFile:
    """Photo d'un groupe dont la retouche commence (homelab#487). Les options choisies valent pour tout le groupe :
    l'option EXIF attachée à la photo est levée, sauf si elle est déjà validée. `entered` : valeurs qu'on vient de
    saisir pour le groupe (`without_kept`). Une photo jamais recadrée reprendra le cadre des options (homelab#488)."""
    if data.state == PhotoState.CHECKED:
        same = group.options and data.exif == group.options.exif
        return data.model_copy(update={"exif": None}) if same else data
    update: dict = {"exif": None}
    if data.corners is None:
        update["crop_ratio"] = None
    return without_kept(data, entered).model_copy(update=update)


def unstarted(data: PhotoFile) -> PhotoFile:
    """Photo d'un groupe dont on annule la retouche (homelab#487) : à valider de nouveau, sans date, lieu ni option
    EXIF. Sens, cadre, tags (ceux gardés d'un ancien groupe compris) et description restent."""
    tags = merge_tags(data.tags, data.inherited.tags if data.inherited else [])
    state = PhotoState.TODO if data.state == PhotoState.CHECKED else data.state
    none = dict.fromkeys(("date", "place", "geo", "exif", "inherited"))
    return data.model_copy(update={**none, "state": state, "tags": tags})
