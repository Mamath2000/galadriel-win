"""File « À dater » et modification par lot de la date et du lieu (homelab#400)."""

from pathlib import Path

import pytest
from conftest import authed, inst
from PIL import Image
from sqlalchemy import select

from app.db.models import DatePrecision, DateSource, Folder, Photo
from app.library import Scanner
from app.main import create_app
from app.metadata import exiftool_available

pytestmark = pytest.mark.skipif(not exiftool_available(), reason="exiftool absent")

VRAC = "vrac"
DATED = "1990/1990-05 - Mai"


def jpeg(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 48), (120, 90, 60)).save(path, "JPEG")
    return path


@pytest.fixture
def app(paths, settings):
    root = paths.library
    for n in ("a", "b", "c"):
        jpeg(root / VRAC / f"{n}.jpg")
    jpeg(root / "autres" / "z.jpg")
    jpeg(root / DATED / "m1.jpg")  # daté par le chemin
    app = create_app(settings)
    Scanner(inst(app).db, root, paths.thumbs).scan()
    return app


def photo(app, rel: str) -> Photo:
    with inst(app).db.session() as s:
        p = s.scalar(select(Photo).where(Photo.rel_path == rel))
        s.expunge(p)
        return p


def uids(app, *rels: str) -> list[str]:
    return [photo(app, r).uid for r in rels]


def test_queue_groups_undated_photos_by_folder(app):
    c = authed(app)
    q = c.get("/api/library/undated").json()
    assert q["total"] == 4
    assert [(g["rel_path"], g["count"]) for g in q["groups"]] == [(VRAC, 3), ("autres", 1)]
    assert len(q["groups"][0]["cover"]) == 3
    assert q["groups"][0]["hint"] is None  # aucune photo datée dans ce dossier


def test_queue_hint_comes_from_dated_neighbours(paths, app, settings):
    c = authed(app)
    # un dossier mixte : une photo sans date, une autre datée par son nom
    mixed = paths.library / "mixte"
    jpeg(mixed / "sans.jpg")
    jpeg(mixed / "1985-07-14 - avec.jpg")
    Scanner(inst(app).db, paths.library, paths.thumbs).scan()
    g = {g["rel_path"]: g for g in c.get("/api/library/undated").json()["groups"]}["mixte"]
    assert g["count"] == 1
    assert g["hint"]["dated"] == 1
    assert g["hint"]["proposal"] == "1985-07-14"


def test_set_date_and_place_on_selected_photos_writes_files_and_index(app):
    c = authed(app)
    ids = uids(app, f"{VRAC}/a.jpg", f"{VRAC}/b.jpg")
    r = c.post("/api/library/edit", json={"uids": ids, "date": "1978-08", "place": "Quiberon"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["updated"] == 2 and body["failed"] == [] and len(body["op_ids"]) == 1
    for rel in (f"{VRAC}/a.jpg", f"{VRAC}/b.jpg"):
        p = photo(app, rel)
        assert (p.year, p.month, p.place) == (1978, 8, "Quiberon")
        assert p.date_precision is DatePrecision.MONTH and p.date_source is DateSource.MANUAL
    assert photo(app, f"{VRAC}/c.jpg").year is None
    assert c.get("/api/library/undated").json()["total"] == 2


def test_whole_folder_keeps_existing_dates_and_places_when_asked(app):
    c = authed(app)
    a = uids(app, f"{VRAC}/a.jpg")[0]
    assert c.post("/api/library/edit", json={"uids": [a], "date": "1970", "place": "Lorient"}).status_code == 200
    with inst(app).db.session() as s:
        fid = s.scalar(select(Folder.id).where(Folder.rel_path == VRAC))
    r = c.post(
        "/api/library/edit",
        json={"folder": fid, "date": "1980-01-02", "place": "Brest", "keep_dates": True, "keep_places": True},
    )
    assert r.status_code == 200, r.text
    assert r.json()["updated"] == 2 and r.json()["skipped"] == 1
    assert (photo(app, f"{VRAC}/a.jpg").year, photo(app, f"{VRAC}/a.jpg").place) == (1970, "Lorient")
    b = photo(app, f"{VRAC}/b.jpg")
    assert (b.year, b.month, b.place) == (1980, 1, "Brest")


def test_replace_places_but_keep_dates_makes_one_write_per_kind_of_change(app):
    c = authed(app)
    a, b = uids(app, f"{VRAC}/a.jpg", f"{VRAC}/b.jpg")
    c.post("/api/library/edit", json={"uids": [a], "date": "1970", "place": "Lorient"})
    r = c.post(
        "/api/library/edit",
        json={"uids": [a, b], "date": "1999", "place": "Brest", "keep_dates": True, "keep_places": False},
    )
    assert r.status_code == 200
    assert len(r.json()["op_ids"]) == 2  # a : lieu seulement ; b : date et lieu
    assert (photo(app, f"{VRAC}/a.jpg").year, photo(app, f"{VRAC}/a.jpg").place) == (1970, "Brest")
    assert (photo(app, f"{VRAC}/b.jpg").year, photo(app, f"{VRAC}/b.jpg").place) == (1999, "Brest")


def test_batch_edit_is_in_history_and_can_be_undone(app):
    c = authed(app)
    ids = uids(app, f"{VRAC}/a.jpg", f"{VRAC}/c.jpg")
    op = c.post("/api/library/edit", json={"uids": ids, "date": "1978-08-15", "place": "Vannes"}).json()["op_ids"][0]
    hist = c.get("/api/library/ops").json()
    assert hist[0]["id"] == op and "date et le lieu" in hist[0]["summary"] and hist[0]["undoable"]
    assert c.post(f"/api/library/ops/{op}/undo").status_code == 200
    for rel in (f"{VRAC}/a.jpg", f"{VRAC}/c.jpg"):
        p = photo(app, rel)
        assert p.year is None and p.place is None


def test_clearing_and_validation(app):
    c = authed(app)
    a = uids(app, f"{VRAC}/a.jpg")
    assert c.post("/api/library/edit", json={"uids": a}).status_code == 422  # rien à modifier
    assert c.post("/api/library/edit", json={"date": "1980"}).status_code == 422  # pas de cible
    assert c.post("/api/library/edit", json={"uids": a, "folder": 1, "date": "1980"}).status_code == 422
    assert c.post("/api/library/edit", json={"uids": a, "date": "1980-13"}).status_code == 422
    assert c.post("/api/library/edit", json={"uids": ["0123456789abcdef"], "date": "1980"}).status_code == 404


def test_used_places_are_suggested_most_frequent_first(app):
    c = authed(app)
    ids = uids(app, f"{VRAC}/a.jpg", f"{VRAC}/b.jpg", "autres/z.jpg")
    c.post("/api/library/edit", json={"uids": ids[:2], "place": "Quiberon"})
    c.post("/api/library/edit", json={"uids": ids[2:], "place": "Étel"})
    got = c.get("/api/library/places").json()
    assert got == [{"place": "Quiberon", "count": 2}, {"place": "Étel", "count": 1}]
    assert c.get("/api/library/places", params={"q": "etel"}).json() == [{"place": "Étel", "count": 1}]


def test_the_place_field_offers_every_named_place_once(app):
    c = authed(app)
    shots = {
        f"{VRAC}/a.jpg": ("Étang du Père Noël", 46.1, -1.1),
        f"{VRAC}/b.jpg": ("Étang du Père Noël", 46.1002, -1.1),  # GPS du téléphone : un point par photo
        f"{VRAC}/c.jpg": ("étang du pere noel", None, None),
        "autres/z.jpg": ("Chez Mamie", None, None),
    }
    with inst(app).db.session() as s:
        for rel, (place, lat, lon) in shots.items():
            row = s.scalar(select(Photo).where(Photo.rel_path == rel))
            row.place, row.lat, row.lon = place, lat, lon
        s.commit()

    def named(q=""):
        return [(p["place"], p["count"]) for p in c.get("/api/atelier/places", params={"q": q}).json()["places"]]

    assert named() == [("Étang du Père Noël", 3), ("Chez Mamie", 1)]
    for q in ("ETANG", "étang", "pere etang", "NOËL"):  # ni casse, ni accents, ni ordre des mots
        assert named(q) == [("Étang du Père Noël", 3)], q
    assert named("tang") == []
    pond, home = c.get("/api/atelier/places").json()["places"]
    assert pond["geo"]["lon"] == -1.1 and home["geo"] is None
    # Le dernier choisi passe devant, avec sa position.
    geo = {"lat": 46.6, "lon": 0.3}
    c.post("/api/atelier/groups", json={"date": "1987", "label": "A", "place": "Chez Mamie", "geo": geo})
    first = c.get("/api/atelier/places").json()["places"][0]
    assert (first["place"], first["count"], first["geo"]["lat"]) == ("Chez Mamie", 1, 46.6)


def test_viewer_cannot_edit_but_can_read_the_queue(app):
    c = authed(app, "reader")
    assert c.get("/api/library/undated").status_code == 200
    assert c.get("/api/library/places").status_code == 403
    assert c.post("/api/library/edit", json={"uids": ["x"], "date": "1980"}).status_code == 403


def test_folder_target_can_leave_subfolders_alone(paths, app, settings):
    jpeg(paths.library / VRAC / "sous" / "d.jpg")
    Scanner(inst(app).db, paths.library, paths.thumbs).scan()
    c = authed(app)
    with inst(app).db.session() as s:
        fid = s.scalar(select(Folder.id).where(Folder.rel_path == VRAC))
    r = c.post("/api/library/edit", json={"folder": fid, "direct": True, "place": "Brest"})
    assert r.json()["updated"] == 3
    assert photo(app, f"{VRAC}/sous/d.jpg").place is None
    assert c.post("/api/library/edit", json={"folder": 99999, "place": "x"}).status_code == 404
    r = c.post("/api/library/edit", json={"folder": fid, "place": "Lorient"})
    assert r.json()["updated"] == 4
