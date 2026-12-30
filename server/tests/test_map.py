"""Carte du monde (homelab#405) : zones selon le zoom, filtre par année, photos d'une zone."""

from datetime import datetime
from pathlib import PurePosixPath

import pytest
from conftest import authed, inst

from app.db.models import DatePrecision, DateSource, Folder, Photo
from app.library.clusters import SPACING, Box, _project, around, cluster
from app.main import create_app
from app.service import photo_id

WORLD = "-85,-180,85,180"
PARIS, VERSAILLES, SYDNEY = (48.8566, 2.3522), (48.8049, 2.1204), (-33.8688, 151.2093)


@pytest.fixture
def client(paths, settings):
    paths.library.mkdir(parents=True, exist_ok=True)
    app = create_app(settings)
    with inst(app).db.session() as s:
        root, trip = Folder(rel_path="", name=""), Folder(rel_path="1985/Voyage", name="Voyage")
        s.add_all([root, trip])
        s.flush()

        def add(rel, year, at, folder=root):
            p = Photo(uid=photo_id(PurePosixPath(rel)), rel_path=rel, folder_id=folder.id, size=1, mtime_ns=1)
            when = datetime(year, 1, 1) if year else None
            p.set_date(when, DatePrecision.YEAR if year else None, DateSource.EXIF)
            p.lat, p.lon = at or (None, None)
            s.add(p)

        for i in range(3):
            add(f"p{i}.jpg", 1970, PARIS)
        add("v.jpg", 1985, VERSAILLES, trip)
        add("s.jpg", 1985, SYDNEY, trip)
        add("undated.jpg", None, SYDNEY)
        add("nowhere.jpg", 1970, None)
    return authed(app)


def get(client, zoom, bbox=WORLD, extra=""):
    r = client.get(f"/api/library/map?zoom={zoom}&bbox={bbox}{extra}")
    assert r.status_code == 200, r.text
    return r.json()


def test_zones_split_when_zooming(client):
    d = get(client, 2)
    assert [c["count"] for c in d["clusters"]] == [4, 2]
    assert (d["located"], d["unlocated"]) == (6, 1)
    assert d["years"] == [{"year": 1970, "count": 3}, {"year": 1985, "count": 2}]
    paris = d["clusters"][0]
    assert (paris["south"], paris["north"]) == (VERSAILLES[0], PARIS[0])

    near = get(client, 12, "48.7,2,49,2.5")["clusters"]
    assert [c["count"] for c in near] == [3, 1]  # Sydney n'est pas dans la vue
    assert (near[0]["lat"], near[0]["lon"]) == pytest.approx(PARIS)


def test_year_filter(client):
    d = get(client, 2, extra="&year=1985")
    assert (d["located"], d["unlocated"]) == (2, 0) and [c["count"] for c in d["clusters"]] == [1, 1]
    assert len(d["years"]) == 2  # les autres années restent proposées
    assert get(client, 2, extra="&year=1999")["clusters"] == []


def test_photos_of_a_zone(client):
    c = get(client, 2)["clusters"][0]
    bbox = f"{c['south']},{c['west']},{c['north']},{c['east']}"
    count = lambda q: len(client.get(f"/api/library/photos?bbox={q}").json()["items"])  # noqa: E731
    assert count(bbox) == 4
    assert count(f"{bbox}&year=1985") == 1
    assert count("-40,150,-30,-170") == 2  # à travers le méridien 180


def test_folders_of_a_zone(client):
    def folders(q):
        return [(f["rel_path"], f["count"]) for f in client.get(f"/api/library/map/folders?bbox={q}").json()]

    assert folders("48,2,49,3") == [("", 3), ("1985/Voyage", 1)]
    assert folders("48,2,49,3&year=1985") == [("1985/Voyage", 1)]
    assert folders("0,0,1,1") == []
    shown = client.get("/api/library/map/folders?bbox=48,2,49,3").json()[1]["uid"]
    assert shown == photo_id(PurePosixPath("v.jpg"))  # une photo de la zone, pas une autre du dossier


@pytest.mark.parametrize("bbox", ["", "1,2,3", "a,b,c,d", "nan,0,1,1", "10,0,-10,5", "0,-200,1,1"])
def test_bad_zone(client, bbox):
    assert client.get(f"/api/library/map?zoom=2&bbox={bbox}").status_code == 422
    assert client.get(f"/api/library/photos?bbox={bbox}").status_code == 422
    assert client.get(f"/api/library/map/folders?bbox={bbox}").status_code == 422


def test_marks_never_overlap_and_nothing_is_lost():
    points = [(40 + i * 0.37 % 9, -4 + i * 0.73 % 11, 1 + i % 5, f"{i:016x}") for i in range(400)]
    for zoom in range(0, 15):
        out = cluster(points, zoom)
        assert sum(c["count"] for c in out) == sum(p[2] for p in points)
        at = [_project(c["lat"], c["lon"], zoom) for c in out]
        for i, a in enumerate(at):
            for b in at[:i]:
                assert max(abs(a[0] - b[0]), abs(a[1] - b[1])) > SPACING - 0.01


def test_area_read_around_the_view():
    assert around(Box(-85, -180, 85, 180), 2) == Box(-90, -180, 90, 180)
    a = around(Box(48.7, 2, 49, 2.5), 12)
    assert a.south < 48.7 and a.north > 49 and a.west < 2 and a.east > 2.5
    a = around(Box(-20, 179.9, -10, 179.99), 8)  # la marge passe le méridien 180
    assert a.west > a.east
