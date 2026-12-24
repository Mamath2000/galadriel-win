"""API de consultation `/api/library/*` : comptes, couvertures, pagination par curseur, miniatures."""

from datetime import date, datetime
from pathlib import PurePosixPath
from unittest.mock import ANY

import pytest
from conftest import authed, inst
from PIL import Image
from sqlalchemy import select

from app.db.models import Album, AlbumMatch, DatePrecision, DateSource, Favorite, Folder, Photo, Tag
from app.library import Scanner, thumbs
from app.library.exiftool import run_once
from app.main import create_app
from app.metadata import exiftool_available
from app.service import photo_id


@pytest.fixture
def app_client(paths, settings):
    paths.library.mkdir(parents=True, exist_ok=True)
    app = create_app(settings)
    db = inst(app).db
    with db.session() as s:
        root = Folder(rel_path="", name="")
        s.add(root)
        s.flush()

        def add(rel, when=None, precision=None):
            p = Photo(uid=photo_id(PurePosixPath(rel)), rel_path=rel, folder_id=root.id, size=1, mtime_ns=1)
            p.set_date(when, precision, DateSource.EXIF if when else DateSource.UNKNOWN)
            s.add(p)
            return p

        for i in range(6):
            add(f"1970/y{i}.jpg", datetime(1970, 1, 1), DatePrecision.YEAR)
        for d in (3, 10, 21):
            add(f"1970/jul{d}.jpg", datetime(1970, 7, d), DatePrecision.DAY)
        add("1970/aug.jpg", datetime(1970, 8, 1), DatePrecision.MONTH)
        add("1985/a.jpg", datetime(1985, 12, 24, 20, 0), DatePrecision.TIME)
        add("vrac/x.jpg")
        add("vrac/y.jpg")
        fav = add("1985/b.jpg", datetime(1985, 12, 25), DatePrecision.DAY)
        s.flush()
        s.add(Favorite(photo_id=fav.id))
    return authed(app), settings


def test_summary(app_client):
    client, _ = app_client
    assert client.get("/api/library/summary").json() == {
        "total": 14,
        "no_date": 2,
        "favorites": 1,
        "first_year": 1970,
        "last_year": 1985,
        "albums": [],
    }


def test_years(app_client):
    client, _ = app_client
    years = client.get("/api/library/years").json()
    assert [(y["year"], y["count"], y["undated_month"]) for y in years] == [(1970, 10, 6), (1985, 2, 0)]
    assert years[0]["months"] == [0, 0, 0, 0, 0, 0, 3, 1, 0, 0, 0, 0]
    assert len(years[0]["cover"]) == 4 and len(set(years[0]["cover"])) == 4
    assert len(years[1]["cover"]) == 2


def test_year_detail(app_client):
    client, _ = app_client
    d = client.get("/api/library/years/1970").json()
    assert d["count"] == 10
    assert [m["count"] for m in d["months"]] == [0, 0, 0, 0, 0, 0, 3, 1, 0, 0, 0, 0]
    assert len(d["months"][6]["cover"]) == 3 and d["months"][0]["cover"] == []
    assert d["undated_month"]["count"] == 6 and len(d["undated_month"]["cover"]) == 3
    assert client.get("/api/library/years/1999").status_code == 404


def test_cursor_pagination_walks_everything_in_order(app_client):
    client, _ = app_client
    seen, cursor = [], None
    while True:
        url = "/api/library/photos?limit=3" + (f"&cursor={cursor}" if cursor else "")
        page = client.get(url).json()
        assert len(page["items"]) <= 3
        seen += page["items"]
        cursor = page["next"]
        if not cursor:
            break
    assert len(seen) == 14 and len({p["uid"] for p in seen}) == 14
    dated = [p["taken_at"] for p in seen if p["taken_at"]]
    assert dated == sorted(dated)
    assert [p["taken_at"] for p in seen[-2:]] == [None, None]  # sans date à la fin


@pytest.mark.parametrize(
    "query,count",
    [("year=1970", 10), ("year=1970&month=7", 3), ("year=1970&month=0", 6), ("undated=true", 2), ("year=1985", 2)],
)
def test_photo_filters(app_client, query, count):
    client, _ = app_client
    assert len(client.get(f"/api/library/photos?{query}").json()["items"]) == count


def test_bad_cursor(app_client):
    client, _ = app_client
    assert client.get("/api/library/photos?cursor=pas-un-curseur").status_code == 422


def test_thumbnails_cached(paths, app_client):
    client, settings = app_client
    with inst(client.app).db.session() as s:
        uid = s.scalar(select(Photo.uid).where(Photo.rel_path == "1985/a.jpg"))
    url = f"/api/library/photos/{uid}/thumb/320"
    assert client.get(url).status_code == 404  # pas encore générée
    out = thumbs.thumb_path(paths.thumbs, uid, 320)
    out.parent.mkdir(parents=True)
    Image.new("RGB", (32, 24)).save(out, "WEBP")
    r = client.get(url)
    assert r.status_code == 200 and r.headers["content-type"] == "image/webp"
    assert r.headers["cache-control"] == "private, no-cache"  # même adresse, autre photo après un changement d'ordre
    assert client.get(url, headers={"If-None-Match": r.headers["etag"]}).status_code == 304
    assert client.get(f"/api/library/photos/{uid}/thumb/999").status_code == 404
    assert client.get("/api/library/photos/..%2F..%2Fetc/thumb/320").status_code == 404


# --- dossiers, tags, recherche, détail, fichiers (bibliothèque scannée) ----------------------------------------------


needs_exiftool = pytest.mark.skipif(not exiftool_available(), reason="exiftool absent")


def _jpg(path, *exif_args, fmt="JPEG"):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (400, 300), (180, 160, 140)).save(path, fmt)
    if exif_args:
        run_once(["-q", "-overwrite_original", *exif_args, str(path)])
    return path


@pytest.fixture
def scanned(paths, settings):
    lib = paths.library
    _jpg(lib / "1977" / "1977 - Noël" / "a.jpg", "-DateTimeOriginal=1977:01:01 12:00:00", "-XMP:Subject=Sapin")
    _jpg(
        lib / "1977" / "1977 - Noël" / "b.jpg",
        "-DateTimeOriginal=1977:12:24 21:00:00",
        "-XMP:HierarchicalSubject=Personnes|Paul",
        "-XMP:Description=Réveillon chez Mamie",
    )
    _jpg(lib / "1977" / "1977-07 - Été 100% plage" / "c.jpg", "-XMP:Location=Saint-Malo")
    _jpg(lib / "1985" / "d.jpg", "-DateTimeOriginal=1985:07:14 15:00:00", "-XMP:HierarchicalSubject=Personnes|Paul")
    _jpg(lib / "1985" / "scan.tif", fmt="TIFF")
    _jpg(lib / "vrac" / "x.jpg")
    (lib / "vrac" / "x.dng").write_bytes(b"raw")
    app = create_app(settings)
    Scanner(inst(app).db, lib, paths.thumbs, make_thumbs=False).scan()
    with inst(app).db.session() as s:
        paul = s.scalar(select(Tag).where(Tag.name == "Paul"))
        s.add(Album(name="Paul", match=AlbumMatch.ANY, tags=[paul]))
        s.add(Album(name="Paul en 1985", match=AlbumMatch.ANY, tags=[paul], date_from=date(1985, 1, 1)))
        s.add(Favorite(photo_id=s.scalar(select(Photo.id).where(Photo.rel_path == "1985/d.jpg"))))
    return authed(app)


def uid_of(client, rel):
    with inst(client.app).db.session() as s:
        return s.scalar(select(Photo.uid).where(Photo.rel_path == rel))


@needs_exiftool
def test_folders_with_totals(scanned):
    folders = {f["rel_path"]: f for f in scanned.get("/api/library/folders").json()}
    assert (folders[""]["count"], folders[""]["total"]) == (0, 6)
    assert (folders["1977"]["count"], folders["1977"]["total"], folders["1977"]["children"]) == (0, 3, 2)
    assert folders["1977/1977 - Noël"]["total"] == 2
    root_children = scanned.get(f"/api/library/folders?parent={folders['']['id']}").json()
    assert [f["name"] for f in root_children] == ["1977", "1985", "vrac"]
    fid = folders["1977"]["id"]
    assert len(scanned.get(f"/api/library/photos?folder={fid}").json()["items"]) == 3


@needs_exiftool
def test_tags_with_counts(scanned):
    assert scanned.get("/api/library/tags").json() == [
        {"id": ANY, "name": "Paul", "category": "person", "count": 2},
        {"id": ANY, "name": "Sapin", "category": "theme", "count": 1},
    ]
    assert [t["name"] for t in scanned.get("/api/library/tags?category=person").json()] == ["Paul"]


def _search(client, q):
    return client.get("/api/library/search", params={"q": q}).json()


@needs_exiftool
@pytest.mark.parametrize(
    "q,expected",
    [
        ("noel", {"1977/1977 - Noël/a.jpg", "1977/1977 - Noël/b.jpg"}),  # sans accent
        ("NOËL 1977", {"1977/1977 - Noël/a.jpg", "1977/1977 - Noël/b.jpg"}),
        ("reveillon mamie", {"1977/1977 - Noël/b.jpg"}),  # description, tous les mots
        ("paul", {"1977/1977 - Noël/b.jpg", "1985/d.jpg"}),  # tag
        ("saint-malo", {"1977/1977-07 - Été 100% plage/c.jpg"}),  # lieu
        ("100%", {"1977/1977-07 - Été 100% plage/c.jpg"}),  # % pris à la lettre
        ("juillet 1977", {"1977/1977-07 - Été 100% plage/c.jpg"}),  # mois + année
        ("années 80", {"1985/d.jpg", "1985/scan.tif"}),  # décennie
        ("vrac", {"vrac/x.jpg"}),  # dossier
        ("introuvable", set()),
    ],
)
def test_search(scanned, q, expected):
    res = _search(scanned, q)
    with inst(scanned.app).db.session() as s:
        found = {s.scalar(select(Photo.rel_path).where(Photo.uid == p["uid"])) for p in res["items"]}
    assert found == expected


@needs_exiftool
def test_search_suggestions(scanned):
    res = _search(scanned, "noel")
    assert res["query"] == {"year": None, "month": None, "decade": None, "words": ["noel"]}
    assert [f["rel_path"] for f in res["suggestions"]["folders"]] == ["1977/1977 - Noël"]
    assert res["suggestions"]["years"] == [{"year": 1977, "count": 2}]
    assert [t["name"] for t in _search(scanned, "pau")["suggestions"]["tags"]] == ["Paul"]


@needs_exiftool
def test_photo_detail(scanned):
    d = scanned.get(f"/api/library/photos/{uid_of(scanned, '1985/d.jpg')}").json()
    assert d["file_name"] == "d.jpg" and d["folder"]["rel_path"] == "1985"
    assert (d["precision"], d["date_source"], d["favorite"]) == ("time", "exif", True)
    assert [t["name"] for t in d["tags"]] == ["Paul"]
    assert [a["name"] for a in d["albums"]] == ["Paul", "Paul en 1985"]
    b = scanned.get(f"/api/library/photos/{uid_of(scanned, '1977/1977 - Noël/b.jpg')}").json()
    assert [a["name"] for a in b["albums"]] == ["Paul"] and b["favorite"] is False
    assert b["description"] == "Réveillon chez Mamie"
    x = scanned.get(f"/api/library/photos/{uid_of(scanned, 'vrac/x.jpg')}").json()
    assert x["raw_path"] == "vrac/x.dng" and x["date_source"] == "unknown"
    assert scanned.get("/api/library/photos/0000000000000000").status_code == 404


@needs_exiftool
def test_image_and_original(paths, scanned, settings):
    jpg = uid_of(scanned, "1985/d.jpg")
    r = scanned.get(f"/api/library/photos/{jpg}/image")
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    assert (
        scanned.get(f"/api/library/photos/{jpg}/image", headers={"If-None-Match": r.headers["etag"]}).status_code == 304
    )

    tif = uid_of(scanned, "1985/scan.tif")
    r = scanned.get(f"/api/library/photos/{tif}/image")  # TIFF : développé en JPEG une fois, puis gardé
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    assert (paths.state / "library-previews" / tif[:2] / f"{tif}.jpg").is_file()

    r = scanned.get(f"/api/library/photos/{jpg}/original")
    assert r.status_code == 200 and 'filename="d.jpg"' in r.headers["content-disposition"]
    x = uid_of(scanned, "vrac/x.jpg")
    assert scanned.get(f"/api/library/photos/{x}/original?raw=true").content == b"raw"
    assert scanned.get(f"/api/library/photos/{jpg}/original?raw=true").status_code == 404

    (paths.library / "1985" / "d.jpg").unlink()  # fichier disparu depuis le scan
    assert scanned.get(f"/api/library/photos/{jpg}/image").status_code == 404


def test_chronology_filters(app_client):
    client, _ = app_client
    with inst(client.app).db.session() as s:
        s.scalar(select(Photo).where(Photo.rel_path == "1970/jul10.jpg")).place = "Saint-Malo"
        s.scalar(select(Photo).where(Photo.rel_path == "1970/aug.jpg")).lat = 47.0
    get = lambda url: client.get(url).json()  # noqa: E731
    assert len(get("/api/library/photos?year=1970&imprecise=true")["items"]) == 7  # année seule + mois seul
    assert len(get("/api/library/photos?year=1970&place=true")["items"]) == 2  # lieu ou GPS
    assert len(get("/api/library/photos?favorites=true")["items"]) == 1

    d = get("/api/library/years/1970?imprecise=true")
    assert d["count"] == 7 and d["months"][6]["count"] == 0 and d["months"][7]["count"] == 1
    assert d["undated_month"]["count"] == 6
    d = get("/api/library/years/1970?place=true")
    assert [m["count"] for m in d["months"]][6:8] == [1, 1] and d["undated_month"]["count"] == 0
    # Filtre sans résultat : comptes à zéro, pas de 404 (l'année existe).
    assert get("/api/library/years/1985?place=true")["count"] == 0
    assert client.get("/api/library/years/1999?place=true").status_code == 404


def test_items_carry_their_folder(app_client):
    client, _ = app_client
    item = client.get("/api/library/photos?limit=1").json()["items"][0]
    assert set(item) >= {"folder_id", "folder"} and item["folder"] == ""
