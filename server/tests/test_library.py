"""Scanner de la bibliothèque : règle de date, tags, scan complet / incrémental / reprise, miniatures, API."""

import os
import subprocess
import time
from datetime import datetime
from pathlib import Path, PurePosixPath

import pytest
from conftest import authed, inst
from PIL import Image
from sqlalchemy import func, select

from app.db import Database
from app.db.models import DatePrecision, DateSource, Folder, Photo, Tag, TagCategory
from app.library import Scanner, dates, thumbs
from app.library.exiftool import run_once
from app.library.scanner import parse_tags, walk
from app.metadata import exiftool_available, xmp_date

needs_exiftool = pytest.mark.skipif(not exiftool_available(), reason="exiftool absent")


# --- règle de date ---------------------------------------------------------------------------------------------------


def resolve(meta, rel):
    r, trusted = dates.resolve(meta, PurePosixPath(rel))
    return r.when, r.precision, r.source, trusted


@pytest.mark.parametrize(
    "meta,rel,expected",
    [
        # Ancien export : année seule, mois seul (midi pile le 1er).
        (
            {"EXIF:DateTimeOriginal": "1970:01:01 12:00:00"},
            "1970/1970 - Mer/a.jpg",
            (datetime(1970, 1, 1), DatePrecision.YEAR, DateSource.EXIF, True),
        ),
        (
            {"EXIF:DateTimeOriginal": "1970:07:01 12:00:00"},
            "1970/a.jpg",
            (datetime(1970, 7, 1), DatePrecision.MONTH, DateSource.EXIF, True),
        ),
        # Vraie photo numérique, cohérente avec son dossier (à un an près : Noël → 1er janvier).
        (
            {"EXIF:DateTimeOriginal": "2006:01:01 00:30:12"},
            "2005/2005 - Noël/IMG_1.jpg",
            (datetime(2006, 1, 1, 0, 30, 12), DatePrecision.TIME, DateSource.EXIF, True),
        ),
        # Scan au téléphone rangé dans 1967/ : l'EXIF est la date du scan, le dossier l'emporte.
        (
            {"EXIF:DateTimeOriginal": "2026:11:11 12:48:22"},
            "1967/20261111_124822.jpg",
            (datetime(1967, 1, 1), DatePrecision.YEAR, DateSource.PATH, False),
        ),
        # XMP partiel écrit par l'export : toujours retenu, avec sa précision.
        (
            {"XMP:DateCreated": 1970, "EXIF:DateTimeOriginal": "1970:01:01 12:00:00"},
            "1970/a.jpg",
            (datetime(1970, 1, 1), DatePrecision.YEAR, DateSource.EXIF, True),
        ),
        (
            {"XMP:DateCreated": "1970:07:14"},
            "a.jpg",
            (datetime(1970, 7, 14), DatePrecision.DAY, DateSource.EXIF, True),
        ),
        # Dossier daté au mois.
        ({}, "1977-07 - Vacances/a.jpg", (datetime(1977, 7, 1), DatePrecision.MONTH, DateSource.PATH, False)),
        # Nom de fichier, faute de mieux.
        (
            {},
            "vrac/IMG_20050714_153012.jpg",
            (datetime(2005, 7, 14, 15, 30, 12), DatePrecision.TIME, DateSource.PATH, False),
        ),
        ({}, "vrac/2005-07-14 souvenir.jpg", (datetime(2005, 7, 14), DatePrecision.DAY, DateSource.PATH, False)),
        # Appareil non réglé, rien d'autre : inconnue.
        ({"EXIF:DateTimeOriginal": "0000:00:00 00:00:00"}, "vrac/scan.jpg", (None, None, DateSource.UNKNOWN, False)),
        ({}, "vrac/scan_12.jpg", (None, None, DateSource.UNKNOWN, False)),
    ],
)
def test_date_rule(meta, rel, expected):
    assert resolve(meta, rel) == expected


def test_xmp_date_keeps_precision():
    assert [xmp_date(v) for v in ("1985", "1985-07", "1985-07-14", "1985-07-14 08:30")] == [
        "1985",
        "1985:07",
        "1985:07:14",
        "1985:07:14 08:30:00",
    ]


def test_tags_from_keywords():
    meta = {
        "XMP:HierarchicalSubject": ["Personnes|Paul", "Lieux|Bretagne", "Fêtes|Communion"],
        "XMP:Subject": ["Personnes", "Paul", "Bretagne", "Communion", "Mer"],
        "IPTC:Keywords": "Mer",
    }
    assert parse_tags(meta) == {
        (TagCategory.PERSON, "Paul"),
        (TagCategory.PLACE, "Bretagne"),
        (TagCategory.THEME, "Communion"),
        (TagCategory.THEME, "Mer"),
    }


# --- arborescence fictive --------------------------------------------------------------------------------------------


def exif(path, *args):
    run_once(["-q", "-overwrite_original", *args, str(path)])  # stdin UTF-8, as the app does


def jpg(path: Path, size=(640, 480), color=(200, 180, 150)):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path, "JPEG", quality=80)
    return path


@pytest.fixture
def library(tmp_path):
    lib = tmp_path / "library"
    exif(jpg(lib / "1966" / "1966 - Voyage" / "001.jpg"), "-DateTimeOriginal=1966:01:01 12:00:00")
    exif(jpg(lib / "1966" / "1966 - Voyage" / "002.jpg"), "-DateTimeOriginal=1966:01:01 12:00:00")
    exif(
        jpg(lib / "1967" / "20261111_124822.jpg", size=(480, 640)),
        "-DateTimeOriginal=2026:11:11 12:48:22",
        "-Make=samsung",
        "-GPSLatitude=46.58",
        "-GPSLatitudeRef=N",
        "-GPSLongitude=0.34",
        "-GPSLongitudeRef=E",
    )
    exif(
        jpg(lib / "2005" / "2005 - Noël" / "IMG_1.jpg"),
        "-DateTimeOriginal=2006:01:01 00:30:12",
        "-GPSLatitude=48.85",
        "-GPSLatitudeRef=N",
        "-GPSLongitude=2.35",
        "-GPSLongitudeRef=E",
        "-XMP:Description=Réveillon",
        "-Orientation#=6",
    )
    jpg(lib / "vrac" / "scan.jpg")
    # Paire RAW + JPEG : une seule photo, le DNG est le fichier d'origine.
    exif(jpg(lib / "1980" / "x.jpg"), "-DateTimeOriginal=1980:05:01 10:00:00")
    (lib / "1980" / "x.DNG").write_bytes(b"pas un vrai DNG")
    # XMP annexe : tags et date partielle.
    y = jpg(lib / "1990" / "y.jpg")
    subprocess.run(
        [
            "exiftool",
            "-q",
            "-o",
            str(lib / "1990" / "y.xmp"),
            "-XMP:Subject=Mer",
            "-XMP:HierarchicalSubject=Personnes|Paul",
            "-XMP-photoshop:DateCreated=1990:08",
            str(y),
        ],
        check=True,
    )
    # Ignorés : dossiers cachés, Synology, fichiers non image.
    jpg(lib / ".stversions" / "old.jpg")
    jpg(lib / "@eaDir" / "thumb.jpg")
    (lib / "1990" / "notes.txt").write_text("x")
    return lib


@pytest.fixture
def db(tmp_path):
    d = Database(f"sqlite:///{tmp_path / 'g.db'}")
    d.upgrade()
    yield d
    d.dispose()


def scanner(db, library, tmp_path, **kw):
    return Scanner(db, library, tmp_path / "thumbs", workers=2, **kw)


def photo(s, rel):
    return s.scalar(select(Photo).where(Photo.rel_path == rel))


def test_walk_groups_and_skips(library):
    entries = {e.rel.as_posix(): e for e in walk(library)}
    assert sorted(entries) == [
        "1966/1966 - Voyage/001.jpg",
        "1966/1966 - Voyage/002.jpg",
        "1967/20261111_124822.jpg",
        "1980/x.jpg",
        "1990/y.jpg",
        "2005/2005 - Noël/IMG_1.jpg",
        "vrac/scan.jpg",
    ]
    assert entries["1980/x.jpg"].raw_rel == "1980/x.DNG"
    assert entries["1990/y.jpg"].sidecar == library / "1990" / "y.xmp"


@needs_exiftool
def test_full_scan(db, library, tmp_path):
    st = scanner(db, library, tmp_path).scan()
    assert (st.seen, st.added, st.thumbs, st.no_date, st.complete, st.errors) == (7, 7, 7, 1, True, [])
    with db.session() as s:
        p = photo(s, "1966/1966 - Voyage/001.jpg")
        assert (p.year, p.month, p.date_precision, p.date_source) == (1966, None, DatePrecision.YEAR, DateSource.EXIF)
        assert p.folder.rel_path == "1966/1966 - Voyage" and p.folder.parent.rel_path == "1966"
        assert p.folder.parent.parent.rel_path == ""

        scan = photo(s, "1967/20261111_124822.jpg")
        assert (scan.year, scan.date_source, scan.lat, scan.lon) == (1967, DateSource.PATH, None, None)

        real = photo(s, "2005/2005 - Noël/IMG_1.jpg")
        assert real.taken_at == datetime(2006, 1, 1, 0, 30, 12) and real.date_precision is DatePrecision.TIME
        assert (round(real.lat, 2), round(real.lon, 2), real.description) == (48.85, 2.35, "Réveillon")
        assert (real.width, real.height) == (480, 640)  # orientation 6 : dimensions affichées

        assert photo(s, "vrac/scan.jpg").date_source is DateSource.UNKNOWN
        assert photo(s, "1980/x.jpg").raw_path == "1980/x.DNG"

        side = photo(s, "1990/y.jpg")
        assert (side.year, side.month, side.date_precision) == (1990, 8, DatePrecision.MONTH)
        assert {(t.category, t.name) for t in side.tags} == {(TagCategory.THEME, "Mer"), (TagCategory.PERSON, "Paul")}

        uid = p.uid
    for size in thumbs.SIZES:
        with Image.open(thumbs.thumb_path(tmp_path / "thumbs", uid, size)) as im:
            assert im.format == "WEBP" and max(im.size) == min(size, 640)


@needs_exiftool
def test_incremental_rescan(db, library, tmp_path):
    sc = scanner(db, library, tmp_path)
    sc.scan()
    st = sc.scan()
    assert (st.added, st.updated, st.unchanged, st.removed, st.thumbs) == (0, 0, 7, 0, 0)

    # Fichier modifié, XMP annexe modifié, miniature effacée, photo ajoutée, photo supprimée.
    changed = library / "vrac" / "scan.jpg"
    exif(changed, "-DateTimeOriginal=1975:06:01 12:00:00")
    side = library / "1990" / "y.xmp"
    exif(side, "-XMP:Subject+=Plage")
    future = time.time_ns() + 5_000_000_000
    os.utime(side, ns=(future, future))
    with db.session() as s:
        uid = photo(s, "1966/1966 - Voyage/002.jpg").uid
    thumbs.remove_thumbs(tmp_path / "thumbs", uid)
    jpg(library / "1966" / "1966 - Voyage" / "003.jpg")
    gone = library / "2005" / "2005 - Noël" / "IMG_1.jpg"
    with db.session() as s:
        gone_uid = photo(s, "2005/2005 - Noël/IMG_1.jpg").uid
    gone.unlink()
    # dossier vidé puis retiré du disque : il quitte l'index (vide mais présent sur disque, il resterait affiché)
    gone.parent.rmdir()
    gone.parent.parent.rmdir()

    st = sc.scan()
    assert (st.added, st.updated, st.unchanged, st.removed, st.thumbs) == (1, 2, 4, 1, 4)
    with db.session() as s:
        assert photo(s, "vrac/scan.jpg").month == 6
        assert "Plage" in {t.name for t in photo(s, "1990/y.jpg").tags}
        assert photo(s, "2005/2005 - Noël/IMG_1.jpg") is None
        # Dossiers devenus vides retirés, tags orphelins aussi.
        assert s.scalar(select(Folder).where(Folder.rel_path.like("2005%"))) is None
    assert not thumbs.has_thumbs(tmp_path / "thumbs", gone_uid)
    assert thumbs.has_thumbs(tmp_path / "thumbs", uid)


@needs_exiftool
def test_orphan_tags_removed(db, library, tmp_path):
    sc = scanner(db, library, tmp_path)
    sc.scan()
    (library / "1990" / "y.xmp").unlink()
    sc.scan()
    with db.session() as s:
        assert s.scalar(select(func.count()).select_from(Tag)) == 0


@needs_exiftool
def test_empty_library_keeps_index(db, library, tmp_path):
    sc = scanner(db, library, tmp_path)
    sc.scan()
    empty = tmp_path / "vide"
    empty.mkdir()
    st = scanner(db, empty, tmp_path).scan()
    assert not st.complete and st.removed == 0 and "montage absent" in st.errors[0]
    with db.session() as s:
        assert s.scalar(select(func.count()).select_from(Photo)) == 7


@needs_exiftool
def test_unreadable_is_not_missing(db, library, tmp_path, monkeypatch):
    """Un dossier ou une photo présents mais illisibles restent dans l'index ; ce qui a vraiment disparu en sort."""
    sc = scanner(db, library, tmp_path)
    sc.scan()
    (library / "1980" / "x.jpg").unlink()
    (library / "1980" / "x.DNG").unlink()
    scandir, stat = os.scandir, Path.stat

    def no_folder(path="."):
        if os.path.basename(path) == "1966":
            raise PermissionError(13, "accès refusé", str(path))
        return scandir(path)

    def no_file(self, **kwargs):
        if self.name == "scan.jpg":
            raise PermissionError(13, "accès refusé", str(self))
        return stat(self, **kwargs)

    monkeypatch.setattr(os, "scandir", no_folder)
    monkeypatch.setattr(Path, "stat", no_file)
    st = sc.scan()
    monkeypatch.undo()
    assert st.removed == 1 and any("1966" in e for e in st.errors) and any("scan.jpg" in e for e in st.errors), st
    with db.session() as s:
        assert photo(s, "1980/x.jpg") is None
        assert photo(s, "1966/1966 - Voyage/002.jpg") and photo(s, "vrac/scan.jpg")
    st = sc.scan()
    assert (st.added, st.removed, st.errors) == (0, 0, [])


@needs_exiftool
def test_interrupted_first_scan_resumes(db, library, tmp_path):
    class Stop(Exception):
        pass

    def stop(_stats):
        raise Stop

    with pytest.raises(Stop):
        scanner(db, library, tmp_path, batch=3).scan(progress=stop)
    with db.session() as s:
        assert s.scalar(select(func.count()).select_from(Photo)) == 3  # premier lot validé
    st = scanner(db, library, tmp_path, batch=3).scan()
    assert (st.added, st.unchanged, st.complete) == (4, 3, True)


def test_missing_library(db, tmp_path):
    with pytest.raises(FileNotFoundError):
        scanner(db, tmp_path / "absente", tmp_path).scan()


@needs_exiftool
def test_scan_api(settings, paths, library):
    import shutil

    from app.main import create_app

    shutil.copytree(library, paths.library, dirs_exist_ok=True)  # la bibliothèque de l'instance de test
    client = authed(create_app(settings))
    r = client.post("/api/library/scan")
    assert r.status_code == 202
    inst(client.app).scan_job.wait(30)
    status = client.get("/api/library/scan").json()
    assert status["running"] is False and status["error"] is None
    assert status["stats"]["complete"] is True and status["stats"]["added"] == 7
