import json
import os
import sys

import pytest
from pydantic import ValidationError

from app.atelier import Atelier, Group, InvalidFile, PartialDate, PhotoFile, PhotoState, Plan, Source, files
from app.atelier.files import PhotoTag, photo_id, write_json_atomic
from app.atelier.values import resolve, without_group_values
from app.db.models import DatePrecision, TagCategory

LOT = "2026-11-28 14h05"


@pytest.fixture
def atelier(tmp_path):
    lot = tmp_path / "atelier" / LOT
    lot.mkdir(parents=True)
    for name in ("20261128_140512.jpg", "20261128_140512.dng", "20261128_140530.jpg", "20261128_140601.dng"):
        (lot / name).write_bytes(b"x")
    (lot / ".stfolder").mkdir()
    (lot / ".20261128_140512.json.abc.tmp").write_text("{")  # reste d'une écriture interrompue
    (lot / "notes.txt").write_text("ignoré")
    return Atelier(tmp_path / "atelier")


def group(**kw):
    return Group(**{"date": PartialDate(year=1987, month=7), "label": "Vacances", **kw})


# --- dates et groupes ---


@pytest.mark.parametrize(
    ("text", "label", "iso", "precision"),
    [
        ("1987-07-14", "1987-07-14", "1987-07-14", DatePrecision.DAY),
        ("1987-07-xx", "1987-07-xx", "1987-07", DatePrecision.MONTH),
        ("1987-xx-xx", "1987-xx-xx", "1987", DatePrecision.YEAR),
        ("1987-07", "1987-07-xx", "1987-07", DatePrecision.MONTH),
        ("1987", "1987-xx-xx", "1987", DatePrecision.YEAR),
    ],
)
def test_partial_date(text, label, iso, precision):
    d = PartialDate.parse(text)
    assert (d.label, d.iso, d.precision) == (label, iso, precision)


@pytest.mark.parametrize("text", ["xxxx-07-14", "1987-xx-14", "1987-02-30", "1987-13-xx", "87-07-14", ""])
def test_partial_date_invalid(text):
    with pytest.raises(ValueError):
        PartialDate.parse(text)


def test_group_path_and_file_names():
    g = group(photos=[f"{LOT}/{i}" for i in range(3)])
    assert g.name == "1987-07-xx - Vacances"
    assert g.path.as_posix() == "1987/1987-07-xx - Vacances"
    assert g.file_name(1) == "1987-07-xx - Vacances - 001.jpg"
    big = group(photos=[f"{LOT}/{i}" for i in range(1200)])
    assert big.file_name(7) == "1987-07-xx - Vacances - 0007.jpg"


def test_group_label_normalized():
    assert group(label="  Plage   de  Carnac ").label == "Plage de Carnac"
    assert group(place="  ").place is None
    assert group(label="  ").label is None


@pytest.mark.parametrize("label", ["a/b", "a\\b", "..", "Noël.", "a:b", "x" * 81])
def test_group_label_invalid(label):
    with pytest.raises(ValidationError):
        group(label=label)


@pytest.mark.parametrize("key", ["lot", "a/b/c", "../x", "lot/..", "lot/.cache", "/x", "lot/", " lot/x"])
def test_group_photo_key_invalid(key):
    with pytest.raises(ValidationError):
        group(photos=[key])


def test_plan_rules():
    a, b = f"{LOT}/a", f"{LOT}/b"
    Plan(groups=[group(photos=[a]), group(label="Noël", photos=[b])])
    with pytest.raises(ValidationError, match="deux groupes"):
        Plan(groups=[group(photos=[a]), group(photos=[b])])
    with pytest.raises(ValidationError, match="même dossier"):
        Plan(groups=[group(photos=[a]), group(label="VACANCES", photos=[b])])
    Plan(groups=[group(photos=[a]), group()])  # un groupe vide n'exporte rien (homelab#491)
    with pytest.raises(ValidationError, match="identifiant"):
        Plan(groups=[group(id="abcdef"), group(id="abcdef", label="Noël")])
    with pytest.raises(ValidationError, match="double"):
        group(photos=[a, a])
    with pytest.raises(ValidationError, match="version"):
        Plan(version=3)


# --- fichiers ---


def test_photos_of_lot(atelier):
    photos = {p.stem: p for p in atelier.photos(LOT)}
    assert list(photos) == ["20261128_140512", "20261128_140530", "20261128_140601"]
    both = photos["20261128_140512"]
    assert both.key == f"{LOT}/20261128_140512"
    assert [p.suffix for p in both.images] == [".dng", ".jpg"]
    assert both.source_file.suffix == ".jpg"  # automatique : JPEG d'abord
    assert photos["20261128_140601"].source_file.suffix == ".dng"
    assert both.data == PhotoFile() and both.data.state == PhotoState.TODO and both.error is None
    assert atelier.lots() == [LOT]


def test_write_and_read_photo(atelier):
    key = f"{LOT}/20261128_140512"
    data = PhotoFile(
        state=PhotoState.CHECKED,
        corners=[(0.1, 0.1), (0.9, 0.1), (0.9, 0.9), (0.1, 0.9)],
        crop_ratio="3:2",
        rotate=90,
        detect_mode="slide",
        bw=True,
        source=Source.RAW,
        raw={"exposure": 0.3},
        tags=[PhotoTag(category=TagCategory.PERSON, name="Paul"), PhotoTag(name="plage"), PhotoTag(name="plage")],
        description=" Sur la jetée ",
        date=PartialDate(year=1987, month=7, day=14),
    )
    atelier.write_photo(key, data)
    entry = atelier.photo(key)
    assert entry.data.state == PhotoState.CHECKED and entry.data.rotate == 90 and entry.data.bw
    assert entry.data.crop_ratio == "3:2"
    assert entry.data.tags == [PhotoTag(category=TagCategory.PERSON, name="Paul"), PhotoTag(name="plage")]
    assert entry.data.description == "Sur la jetée"
    assert entry.source_file.suffix == ".dng"
    stored = json.loads(entry.json_path.read_text())
    assert stored["version"] == 1 and stored["date"] == {"year": 1987, "month": 7, "day": 14}
    assert not [p for p in entry.json_path.parent.iterdir() if p.name.endswith(".tmp") and "abc" not in p.name]


def test_invalid_photo_json_is_reported_never_overwritten(atelier):
    key = f"{LOT}/20261128_140530"
    path = atelier.root / LOT / "20261128_140530.json"
    for content in ("{pas du json", '{"version": 2}', '{"state": "todo", "inconnu": 1}', '{"rotate": 45}'):
        path.write_text(content)
        entry = atelier.photo(key)
        assert entry.error and entry.data == PhotoFile()
        with pytest.raises(InvalidFile):
            atelier.write_photo(key, PhotoFile(state=PhotoState.CHECKED))
        assert path.read_text() == content


@pytest.mark.parametrize(
    "bad",
    [
        {"corners": [(0, 0), (1, 0), (1, 1)]},
        {"corners": [(0, 0), (1.2, 0), (1, 1), (0, 1)]},
        {"crop_ratio": "2:1"},
        {"rotate": 45},
        {"detect_mode": "film"},
    ],
)
def test_photo_file_invalid(bad):
    with pytest.raises(ValidationError):
        PhotoFile(**bad)


def test_photo_lookup_is_confined(atelier, tmp_path):
    (tmp_path / "secret.jpg").write_bytes(b"x")
    for key in ("../secret", f"{LOT}/../../secret", "absent/x"):
        with pytest.raises((ValueError, FileNotFoundError)):
            atelier.photo(key)
    with pytest.raises(FileNotFoundError):
        atelier.photo(f"{LOT}/nexistepas")
    with pytest.raises(FileNotFoundError):
        atelier.photo(f"{LOT}/notes")  # pas une image


def test_effective_date_and_place():
    def effective(data):
        v = resolve(data, g)
        return v.date, v.place

    g = group(place="Carnac")
    assert effective(PhotoFile()) == (g.date, "Carnac")
    own = PhotoFile(date=PartialDate(year=1988), place="Vannes")
    assert effective(own) == (PartialDate(year=1988), "Vannes")
    same = PhotoFile(date=PartialDate(year=1987, month=7), place="Carnac")
    out = without_group_values(same, g, "erase")
    assert out.date is None and out.place is None
    # EXIF gardé : la date du groupe n'écraserait pas celle de la photo, la saisie n'est donc pas une répétition.
    assert without_group_values(same, g, "keep").date == g.date


def test_plan_read_write_update(atelier):
    assert atelier.read_plan() == Plan()
    g = group(photos=[f"{LOT}/20261128_140512"])
    atelier.write_plan(Plan(groups=[g]))
    plan = atelier.read_plan()
    assert plan.group(g.id).path.as_posix() == "1987/1987-07-xx - Vacances"
    assert plan.group_of(f"{LOT}/20261128_140512").id == g.id

    def add(p):
        p.groups[0].photos.append(f"{LOT}/20261128_140530")

    assert atelier.update_plan(add).groups[0].photos[-1] == f"{LOT}/20261128_140530"

    def bad(p):
        p.groups.append(group(photos=[f"{LOT}/20261128_140530"]))  # même dossier, même photo

    before = atelier.plan_file.read_text()
    with pytest.raises(ValidationError):
        atelier.update_plan(bad)
    assert atelier.plan_file.read_text() == before


def test_invalid_plan_is_never_overwritten(atelier):
    atelier.plan_file.write_text('{"version": 1, "groups": [{"label": "sans date", "date": "1987"}]}')
    with pytest.raises(InvalidFile, match="groups.0.date"):
        atelier.read_plan()
    with pytest.raises(InvalidFile):
        atelier.update_plan(lambda p: None)
    assert "sans date" in atelier.plan_file.read_text()


def test_atomic_write_keeps_old_file_on_failure(tmp_path, monkeypatch):
    path = tmp_path / "a.json"
    write_json_atomic(path, {"n": 1})
    os.chmod(path, 0o640)
    write_json_atomic(path, {"n": 2})
    assert json.loads(path.read_text()) == {"n": 2}
    if sys.platform != "win32":  # POSIX permission bits do not exist on Windows
        assert path.stat().st_mode & 0o777 == 0o640

    def boom(*a):
        raise OSError("disque plein")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        write_json_atomic(path, {"n": 3})
    assert json.loads(path.read_text()) == {"n": 2}
    assert [p.name for p in tmp_path.iterdir()] == ["a.json"]


# --- index en mémoire (homelab#479) ---


def _age(path, seconds=10):
    """Recule la date d'un dossier : au-delà de `RACY_NS`, l'index s'y fie."""
    t = path.stat().st_mtime_ns - seconds * 1_000_000_000
    os.utime(path, ns=(t, t))


def test_index_follows_changes_on_disk(atelier):
    d = atelier.root / LOT
    assert len(atelier.photos(LOT)) == 3
    (d / "20261128_150000.jpg").write_bytes(b"x")  # arrivée hors d'Atelier
    new = photo_id(f"{LOT}/20261128_150000")
    assert len(atelier.photos(LOT)) == 4 and atelier.find(new).stem == "20261128_150000"
    write_json_atomic(d / "20261128_150000.json", {"version": 1, "state": "checked"})  # JSON remplacé à la main
    assert atelier.find(new).data.state == PhotoState.CHECKED
    (d / "20261128_150000.jpg").unlink()
    assert len(atelier.photos(LOT)) == 3
    with pytest.raises(FileNotFoundError):
        atelier.find(new)
    (atelier.root / "autre").mkdir()
    (atelier.root / "autre" / "a.jpg").write_bytes(b"x")
    assert atelier.lots() == [LOT, "autre"] and atelier.find(photo_id("autre/a")).lot == "autre"
    (atelier.root / "autre" / "a.jpg").unlink()
    (atelier.root / "autre").rmdir()
    assert atelier.lots() == [LOT]
    with pytest.raises(FileNotFoundError):
        atelier.find(photo_id("autre/a"))


def test_index_reads_each_json_once(atelier, monkeypatch):
    d = atelier.root / LOT
    for stem in ("20261128_140512", "20261128_140530"):
        write_json_atomic(d / f"{stem}.json", {"version": 1, "state": "checked"})
    calls = []
    load = files._load
    monkeypatch.setattr(files, "_load", lambda path, model: calls.append(path.name) or load(path, model))
    _age(d)
    atelier.photos(LOT)
    assert sorted(calls) == ["20261128_140512.json", "20261128_140530.json"]
    calls.clear()
    atelier.photos(LOT), atelier.find(photo_id(f"{LOT}/20261128_140601"))
    assert calls == []  # dossier inchangé : rien n'est relu
    write_json_atomic(d / "20261128_140530.json", {"version": 1, "state": "discarded"})
    assert atelier.photo(f"{LOT}/20261128_140530").data.state == PhotoState.DISCARDED
    assert calls == ["20261128_140530.json"]  # seul le JSON changé est relu


def test_index_own_writes_and_blind_spot(atelier):
    d = atelier.root / LOT
    key = f"{LOT}/20261128_140512"
    _age(d)
    atelier.photos(LOT)
    entry = atelier.write_photo(key, PhotoFile(rotate=90))
    assert atelier.photo(key).data.rotate == 90 and entry.data.rotate == 90
    # JSON réécrit en place, dossier inchangé : invisible jusqu'à `invalidate()` (angle mort documenté)
    _age(d)
    atelier.photos(LOT)
    mtime = d.stat().st_mtime_ns
    entry.json_path.write_text(json.dumps({"version": 1, "rotate": 180}))
    os.utime(d, ns=(mtime, mtime))
    assert atelier.photo(key).data.rotate == 90
    atelier.invalidate(LOT)
    assert atelier.photo(key).data.rotate == 180


def test_index_racy_directory_date_is_not_trusted(atelier):
    """Un changement dans le même « tic » d'horloge que la lecture laisse la date du dossier identique."""
    d = atelier.root / LOT
    atelier.photos(LOT)  # dossier daté d'à l'instant : trop récent pour s'y fier
    mtime = d.stat().st_mtime_ns
    (d / "20261128_150000.jpg").write_bytes(b"x")
    os.utime(d, ns=(mtime, mtime))  # même date qu'à la lecture
    assert len(atelier.photos(LOT)) == 4


def test_plan_cache(atelier):
    atelier.write_plan(Plan(groups=[group(photos=[f"{LOT}/20261128_140512"])]))
    first = atelier.read_plan()
    assert atelier.read_plan() is first  # gardé tant que plan.json ne change pas
    assert first.group_of(f"{LOT}/20261128_140512").label == "Vacances"
    raw = json.loads(atelier.plan_file.read_text())
    raw["groups"][0]["label"] = "Noël"
    write_json_atomic(atelier.plan_file, raw)  # modifié à la main
    assert atelier.read_plan().groups[0].label == "Noël"
    updated = atelier.update_plan(lambda pl: pl.groups[0].photos.clear())
    assert atelier.read_plan() is updated and updated.group_of(f"{LOT}/20261128_140512") is None
    assert first.group_of(f"{LOT}/20261128_140512") is not None  # le plan rendu avant n'a pas bougé


# --- noms de lot (homelab#507) ---


@pytest.mark.parametrize(
    "lot",
    [
        "2026-11-28 14h05",
        pytest.param("2026-11-28 14:05", marks=pytest.mark.skipif(sys.platform == "win32", reason="`:` interdit")),
    ],
)
def test_lots_of_both_name_formats_are_read(tmp_path, lot):
    """Les lots d'avant homelab#480 portaient un `:` : leurs photos, leurs JSON et `plan.json` restent lus."""
    d = tmp_path / lot
    d.mkdir()
    (d / "a.jpg").write_bytes(b"x")
    atelier = Atelier(tmp_path)
    atelier.write_plan(Plan(groups=[group(photos=[f"{lot}/a"])]))
    write_json_atomic(d / "a.json", PhotoFile(description="Plage").model_dump(mode="json"))

    fresh = Atelier(tmp_path)
    assert fresh.lots() == [lot]
    [photo] = fresh.photos(lot)
    assert photo.lot == lot and photo.data.description == "Plage" and photo.error is None
    assert fresh.read_plan().groups[0].photos == [f"{lot}/a"]
