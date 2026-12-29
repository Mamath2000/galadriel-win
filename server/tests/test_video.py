"""Vidéos : de la boîte d'arrivée au partage, sans jamais modifier leur fichier."""

import hashlib
import os
import subprocess
import time

import cv2
import numpy as np
import pytest
from conftest import authed, inst, open_lot, validate
from PIL import Image
from sqlalchemy import select

from app import video
from app.atelier.files import Atelier
from app.atelier.groups import PRESETS
from app.db.models import Photo
from app.library import Scanner
from app.library.publish import photos
from app.main import create_app
from app.metadata import exiftool_available

needs_exiftool = pytest.mark.skipif(not exiftool_available(), reason="exiftool absent")
PHONE = {"kind": "phone"}


def clip(path, *args, size=(320, 180), blue=40):
    """Deux secondes de vidéo ; `args` : métadonnées écrites par exiftool."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fourcc = "MJPG" if path.suffix.lower() == ".avi" else "mp4v"
    out = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*fourcc), 10, size)
    assert out.isOpened()
    for i in range(20):
        out.write(np.full((size[1], size[0], 3), (blue, 90 + i, 200), np.uint8))
    out.release()
    if args:
        subprocess.run(["exiftool", "-q", "-overwrite_original", *args, str(path)], check=True)
    return path


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def old(path):
    """Fichier posé depuis longtemps, hors du délai de stabilité."""
    os.utime(path, (time.time() - 3600,) * 2)
    return path


def rows(app):
    with inst(app).db.session() as s:
        return {p.rel_path: p for p in s.scalars(select(Photo))}


def scan(app, paths):
    return Scanner(inst(app).db, paths.library, paths.thumbs).scan()


# --- fichier ----------------------------------------------------------------------------------------------------------


def test_alone():
    names = ["a.jpg", "a.MOV", "b.mp4", "C.heic", "c.mov", "notes.txt", "d.AVI"]
    assert video.alone(names) == ["b.mp4", "d.AVI"]


def test_complete(tmp_path):
    whole = clip(tmp_path / "a.mp4")
    assert video.complete(whole)
    cut = tmp_path / "b.mp4"
    cut.write_bytes(whole.read_bytes()[:-200])
    assert not video.complete(cut)
    (tmp_path / "vide.avi").write_bytes(b"")
    assert not video.complete(tmp_path / "vide.avi")


def test_poster(tmp_path):
    img = video.poster(clip(tmp_path / "é t é.mp4"))
    r, g, b = img.getpixel((100, 100))
    assert img.size == (320, 180) and r > 150 > b
    (tmp_path / "x.mp4").write_bytes(b"rien de lisible")
    assert video.poster(tmp_path / "x.mp4").size == (1280, 720)  # affiche neutre


def test_published_list():
    rels = ["2001/a.jpg", "2001/a.mov", "2001/b.mp4", "2001/b.xmp", "2002/a.mov"]
    assert photos(rels) == ["2001/a.jpg", "2001/b.mp4", "2002/a.mov"]


# --- atelier ----------------------------------------------------------------------------------------------------------


def settle(monkeypatch, app):
    monkeypatch.setattr(inst(app).inbox, "stable_seconds", 0)


@needs_exiftool
def test_from_inbox_to_library(paths, settings, monkeypatch):
    app = create_app(settings)
    client = authed(app)
    settle(monkeypatch, app)
    box = paths.inbox / "Tel"
    src = clip(box / "VID_1.MP4", "-QuickTime:CreateDate=2026:07:14 10:00:05", "-Keys:GPSCoordinates=46.6, 0.2, 0")
    before = sha(src)
    Image.new("RGB", (300, 200), (150, 140, 120)).save(box / "IMG_2.jpg")
    clip(box / "IMG_2.mov")  # photo animée
    (box / "coupee.mp4").write_bytes(src.read_bytes()[:-300])

    job = open_lot(client, "Tel", PHONE)
    assert [p["name"] for p in job["result"]["pending"]] == ["Tel/coupee.mp4"]
    lots = {lot["name"]: lot for lot in client.get("/api/atelier/lots").json()["lots"]}
    lot = lots["2026-07 - Tel"]
    [p] = client.get(f"/api/atelier/lots/{lot['id']}").json()["photos"]
    assert p["video"] and p["name"] == "VID_1" and not p["has_jpeg"]
    assert p["taken"].startswith("2026-07-14T") and p["exif"]["lat"] == pytest.approx(46.6, abs=1e-3)
    [other] = [lot for name, lot in lots.items() if name != "2026-07 - Tel"]
    [still] = client.get(f"/api/atelier/lots/{other['id']}").json()["photos"]
    assert not still["video"] and still["files"] == ["IMG_2.jpg"]

    url = f"/api/atelier/photos/{p['id']}"
    assert client.get(f"{url}/thumb").headers["content-type"] == "image/webp"
    assert client.get(f"{url}/image").headers["x-galadriel-source"] == "video"
    part = client.get(f"{url}/video", headers={"Range": "bytes=0-99"})
    assert part.status_code == 206 and len(part.content) == 100 and part.headers["content-type"] == "video/mp4"
    assert client.get(f"/api/atelier/photos/{still['id']}/video").status_code == 404
    assert client.get(f"{url}/exif").status_code == 200
    assert client.post(f"{url}/detect").json() == {"corners": None}
    assert client.post(f"{url}/duplicate").status_code == 409
    assert client.patch(url, json={"rotate": 90}).status_code == 422
    r = client.patch(url, json={"tags": [{"name": "Plage", "category": "theme"}], "description": "La mer"})
    assert r.status_code == 200, r.text

    validate(client, lot["id"])
    [g] = client.get(f"/api/atelier/lots/{lot['id']}").json()["groups"]
    place = {"place": "Royan", "geo": {"lat": -45.5, "lon": -1.25}}  # le GPS de la vidéo est gardé
    assert client.patch(f"/api/atelier/groups/{g['id']}", json={"label": "Mer", **place}).status_code == 200
    preview = client.get("/api/atelier/execute/preview").json()
    assert preview["groups"][0]["files"][0]["file"] == "2026-07-14 - Mer - 001.mp4"
    assert client.post("/api/atelier/execute", json={"groups": [g["id"]]}).status_code == 202
    inst(app).plan_run.wait(60)
    status = client.get("/api/atelier/execute").json()["status"]
    assert not status["error"] and not status["warnings"] and not status["groups"][0]["failed"], status

    folder = paths.library / "2026" / "2026-07-14 - Mer"
    assert sorted(f.name for f in folder.iterdir()) == ["2026-07-14 - Mer - 001.mp4", "2026-07-14 - Mer - 001.xmp"]
    assert sha(folder / "2026-07-14 - Mer - 001.mp4") == before
    assert not [f for f in paths.archive.rglob("*") if f.suffix.lower() == ".mp4"]  # un seul exemplaire
    assert not (paths.atelier / "2026-07 - Tel").exists()
    [row] = rows(app).values()
    assert row.taken_at.isoformat()[:10] == "2026-07-14" and row.taken_at.second == 5
    assert (row.place, row.description, row.width) == ("Royan", "La mer", 320)
    assert row.lat == pytest.approx(46.6, abs=1e-3)
    kept = (row.taken_at, row.lat, row.lon)
    stats = scan(app, paths)
    assert (stats.unchanged, stats.updated, stats.added, stats.errors) == (1, 0, 0, [])
    # un index refait de zéro donne la même chose
    with inst(app).db.session() as s:
        s.delete(s.scalar(select(Photo)))
    scan(app, paths)
    [row] = rows(app).values()
    assert (row.taken_at, row.lat, row.lon) == kept and [t.name for t in _tags(app)] == ["Plage"]


def _tags(app):
    with inst(app).db.session() as s:
        return list(s.scalar(select(Photo)).tags)


@needs_exiftool
def test_scan_options_write_group_values(paths, settings):
    """Numérisation (cassette) : date et position du groupe, dans l'annexe seulement ; la photo animée part entière."""
    app = create_app(settings)
    client = authed(app)
    lot = paths.atelier / "Cassettes"
    before = sha(clip(lot / "k7.avi"))
    Image.new("RGB", (300, 200), (150, 140, 120)).save(lot / "im.jpg")
    clip(lot / "im.mov")
    lid = client.get("/api/atelier/lots").json()["lots"][0]["id"]
    [g] = client.get(f"/api/atelier/lots/{lid}").json()["groups"]
    body = {"options": PRESETS["scans"].model_dump(), "date": "1991-08", "label": "Royan"}
    body |= {"place": "Royan", "geo": {"lat": 45.6, "lon": -1.0}}
    assert client.post(f"/api/atelier/groups/{g['id']}/start", json=body).status_code == 200
    validate(client, lid)
    assert client.post("/api/atelier/execute", json={"groups": [g["id"]]}).status_code == 202
    inst(app).plan_run.wait(60)
    status = client.get("/api/atelier/execute").json()["status"]
    assert len(status["groups"][0]["exported"]) == 2, status
    [row] = [p for rel, p in rows(app).items() if rel.endswith(".avi")]
    assert sha(paths.library / row.rel_path) == before
    assert (row.year, row.month, row.date_precision.value) == (1991, 8, "month")
    assert (row.lat, row.lon) == (pytest.approx(45.6), pytest.approx(-1.0))
    assert [f.name for f in paths.archive.rglob("*.mov")] == ["im.mov"]  # avec sa photo
    assert not lot.exists()


@needs_exiftool
def test_failed_export_keeps_the_video(paths, settings, monkeypatch):
    app = create_app(settings)
    client = authed(app)
    src = clip(paths.atelier / "Lot" / "a.mp4")
    lid = client.get("/api/atelier/lots").json()["lots"][0]["id"]
    [g] = client.get(f"/api/atelier/lots/{lid}").json()["groups"]
    body = {"options": PRESETS["phone"].model_dump(), "date": "2020", "label": "Essai"}
    client.post(f"/api/atelier/groups/{g['id']}/start", json=body)
    validate(client, lid)

    def full(*_):
        raise OSError("disque plein")

    monkeypatch.setattr("app.atelier.execute._move", full)
    client.post("/api/atelier/execute", json={"groups": [g["id"]]})
    inst(app).plan_run.wait(60)
    status = client.get("/api/atelier/execute").json()["status"]
    assert "disque plein" in status["groups"][0]["failed"][0]["error"]
    assert src.is_file() and not [f for f in paths.library.rglob("*") if f.is_file()]


def test_photo_then_video_of_same_name(tmp_path):
    lot = tmp_path / "Lot"
    clip(lot / "a.mp4")
    atelier = Atelier(tmp_path)
    assert atelier.photo("Lot/a").is_video
    Image.new("RGB", (30, 20)).save(lot / "a.jpg")
    atelier.invalidate()
    [e] = atelier.photos("Lot")
    assert not e.is_video and [p.name for p in e.images] == ["a.jpg"]


# --- bibliothèque -----------------------------------------------------------------------------------------------------


@needs_exiftool
def test_library_edit_and_move(paths, settings):
    app = create_app(settings)
    client = authed(app)
    src = clip(paths.library / "2001" / "Fête" / "Fête - 001.mp4")
    clip(paths.library / "2001" / "Fête" / "b.mov")
    Image.new("RGB", (300, 200)).save(paths.library / "2001" / "Fête" / "b.jpg")
    before = sha(src)
    stats = scan(app, paths)
    assert stats.added == 2 and not stats.errors
    items = {p["name"]: p for p in client.get("/api/library/photos").json()["items"]}
    assert {n: p["video"] for n, p in items.items()} == {"Fête - 001.mp4": True, "b.jpg": False}
    url = f"/api/library/photos/{items['Fête - 001.mp4']['uid']}"
    assert client.get(f"{url}/thumb/320").status_code == 200
    assert client.get(f"{url}/image").headers["content-type"] == "image/jpeg"
    got = client.get(f"{url}/video", headers={"Range": "bytes=10-19"})
    assert got.status_code == 206 and got.content == src.read_bytes()[10:20]
    assert client.get(f"/api/library/photos/{items['b.jpg']['uid']}/video").status_code == 404

    fields = {"date": "2001-05-06", "place": "Vouillé", "lat": -46.6, "lon": -0.2}
    r = client.patch(url, json=fields)
    assert r.status_code == 200, r.text
    assert (r.json()["lat"], r.json()["lon"]) == (pytest.approx(-46.6), pytest.approx(-0.2))
    r = client.patch(url, json={"lat": 10.0, "lon": 20.0, "description": "bis"})  # annexe déjà là
    assert r.json()["lat"] == pytest.approx(10) and r.json()["place"] == "Vouillé"
    assert client.patch(url, json={"rotate": 90}).status_code == 422
    [undo, *_] = client.get("/api/library/ops").json()
    assert client.post(f"/api/library/ops/{undo['id']}/undo").status_code == 200
    assert client.get(url).json()["lat"] == pytest.approx(-46.6)
    assert sha(src) == before

    folder = next(f for f in client.get("/api/library/folders").json() if f["name"] == "Fête")
    r = client.post("/api/library/ops", json={"kind": "rename_folder", "folder": folder["id"], "name": "Bal"})
    assert r.status_code == 200, r.text
    names = sorted(f.name for f in (paths.library / "2001" / "Bal").iterdir() if not f.name.startswith("."))
    assert names == ["Bal - 001.mp4", "Bal - 001.xmp", "b.jpg", "b.mov"]


# --- partage ----------------------------------------------------------------------------------------------------------


def shared(client, folder, **options):
    r = client.post("/api/shares", json={"name": "Vidéos", "folders": [folder], "tags": [], **options})
    assert r.status_code in (200, 201), r.text
    return f"/api/shared/{r.json()['id']}"


@needs_exiftool
def test_share_hides_position(paths, settings, tmp_path):
    app = create_app(settings)
    client = authed(app)
    here = clip(paths.library / "2001" / "ici.mp4", "-Keys:GPSCoordinates=46.6, 0.2, 0")
    plain = clip(paths.library / "2001" / "sans.avi")
    scan(app, paths)
    uids = {p["name"]: p["uid"] for p in client.get("/api/library/photos").json()["items"]}
    folder = next(f["id"] for f in client.get("/api/library/folders").json() if f["name"] == "2001")
    base = shared(client, folder, hide_gps=True, allow_download=True)

    for part in ("video", "download"):
        got = client.get(f"{base}/photos/{uids['ici.mp4']}/{part}")
        assert got.status_code == 200 and got.headers["content-type"] == "video/mp4"
        out = tmp_path / f"{part}.mp4"
        out.write_bytes(got.content)
        assert video.has_position(here) and not video.has_position(out)
        assert video.poster(out).size == (320, 180)  # toujours lisible
    # sans position : servie telle quelle, sans copie sur le disque
    assert client.get(f"{base}/photos/{uids['sans.avi']}/video").content == plain.read_bytes()
    assert not list(paths.library_previews.rglob("*.avi"))

    base = shared(client, folder, hide_gps=False, allow_download=False)
    assert client.get(f"{base}/photos/{uids['ici.mp4']}/video").content == here.read_bytes()
    assert client.get(f"{base}/photos/{uids['ici.mp4']}/download").status_code == 403


@needs_exiftool
def test_share_refuses_a_position_it_cannot_remove(paths, settings, monkeypatch):
    app = create_app(settings)
    client = authed(app)
    clip(paths.library / "2001" / "ici.avi")
    scan(app, paths)
    [p] = client.get("/api/library/photos").json()["items"]
    folder = next(f["id"] for f in client.get("/api/library/folders").json() if f["name"] == "2001")
    monkeypatch.setattr(video, "has_position", lambda _: True)  # AVI : exiftool ne sait pas l'écrire
    base = shared(client, folder, hide_gps=True)
    assert client.get(f"{base}/photos/{p['uid']}/video").status_code == 409
    assert client.get(f"{base}/photos/{p['uid']}/image").status_code == 200
    assert not list(paths.library_previews.rglob("*sans-position*"))
