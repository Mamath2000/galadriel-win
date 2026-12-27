"""Identité des dossiers et favoris dans `.galadriel.json` (homelab#509) : écrits par le moteur local (GalWin), lus
par le scan partout. Un dossier renommé ou déplacé dans GalWin garde, sur le serveur, ses partages, ses favoris et
ses tags.

La publication (Syncthing, homelab#508) est jouée ici par une copie de la bibliothèque du PC vers celle du serveur.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile

import pytest
from conftest import authed, inst, make_instance
from PIL import Image

from app.config import Settings
from app.db.models import Favorite, Folder, Photo, PhotoTag
from app.library import folder_meta
from app.main import create_app

pytestmark = pytest.mark.skipif(shutil.which("exiftool") is None, reason="exiftool absent")


def jpeg(path, shade: int = 0, subject: str | None = None) -> None:
    """Le tag est écrit avant de ranger la photo : sous Windows, un chemin accentué en argument n'arrive pas à exiftool
    (le moteur, lui, lui passe ses chemins en UTF-8)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(suffix=".jpg")
    os.close(fd)
    Image.new("RGB", (64, 48), (120, shade, 30)).save(tmp, "JPEG")
    if subject:
        subprocess.run(["exiftool", "-q", "-overwrite_original", f"-Subject={subject}", tmp], check=True)
    shutil.move(tmp, path)


def publish(src, dst) -> None:
    """Ce que fait la publication : la bibliothèque du serveur devient celle du PC, sans la corbeille (`.galadriel/`)
    ni les temporaires ; fichiers inchangés gardés tels quels (taille et date)."""
    keep = set()
    for root, dirs, files in os.walk(src):
        dirs[:] = [d for d in dirs if d != ".galadriel"]
        for name in files:
            rel = os.path.relpath(os.path.join(root, name), src)
            keep.add(rel)
            target = dst / rel
            source = src / rel
            if (
                not target.exists()
                or target.stat().st_size != source.stat().st_size
                or target.stat().st_mtime_ns != source.stat().st_mtime_ns
            ):
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
    for root, _dirs, files in os.walk(dst, topdown=False):
        for name in files:
            rel = os.path.relpath(os.path.join(root, name), dst)
            if rel not in keep:
                os.remove(os.path.join(root, name))
        if root != str(dst) and not os.listdir(root):
            os.rmdir(root)


@pytest.fixture
def pc(tmp_path):
    settings = Settings(data=tmp_path / "pc", role="editor")
    make_instance(settings)
    return create_app(settings)


@pytest.fixture
def server(tmp_path):
    settings = Settings(data=tmp_path / "serveur")
    make_instance(settings)
    return create_app(settings)


def scan(app):
    stats = inst(app).scanner().scan()
    assert stats.complete, stats
    return stats


def folder_id(client, rel: str) -> int:
    return next(f["id"] for f in client.get("/api/library/folders").json() if f["rel_path"] == rel)


def uid_of(client, name: str) -> str:
    return next(p["uid"] for p in client.get("/api/library/photos?limit=500").json()["items"] if p["name"] == name)


def stamp(app) -> None:
    """Avant une publication : chaque dossier a son identité (`folder_meta.sync_all`)."""
    with inst(app).db.session() as s:
        folder_meta.sync_all(s, inst(app).paths.library)


def test_galwin_writes_identity_and_favorites_and_the_server_follows_renames(pc, server):
    lib = inst(pc).paths.library
    jpeg(lib / "2001" / "Noël" / "a.jpg", 1, "Mer")
    jpeg(lib / "2001" / "Noël" / "b.jpg", 2)
    jpeg(lib / "2002" / "Été" / "c.jpg", 3)
    scan(pc)
    owner = authed(pc)
    assert owner.put(f"/api/library/photos/{uid_of(owner, 'a.jpg')}/favorite").status_code == 204
    meta = json.loads((lib / "2001" / "Noël" / folder_meta.META).read_text(encoding="utf-8"))
    assert meta["favorites"] == ["a.jpg"] and len(meta["id"]) == 32
    stamp(pc)  # les autres dossiers ont aussi leur identité avant la première publication
    assert (lib / "2002" / "Été" / folder_meta.META).is_file()

    srv_lib = inst(server).paths.library
    publish(lib, srv_lib)
    scan(server)
    admin = authed(server)
    noel = folder_id(admin, "2001/Noël")
    share = admin.post("/api/shares", json={"name": "Noël", "folders": [noel]}).json()
    with inst(server).db.session() as s:
        a = s.query(Photo).filter(Photo.rel_path == "2001/Noël/a.jpg").one()
        a_id, tags = a.id, s.query(PhotoTag).filter(PhotoTag.photo_id == a.id).count()
        assert s.get(Favorite, a_id) is not None and tags == 1
        assert s.query(Folder).filter(Folder.rel_path == "2001/Noël").one().uid == meta["id"]

    # dans GalWin : renommer le dossier partagé, et déplacer un autre dossier dessous
    r = owner.post(
        "/api/library/ops",
        json={"kind": "rename_folder", "folder": folder_id(owner, "2001/Noël"), "name": "Noël en Bretagne"},
    )
    assert r.status_code == 200, r.text
    r = owner.post(
        "/api/library/ops",
        json={
            "kind": "move_folder",
            "folder": folder_id(owner, "2002/Été"),
            "parent": folder_id(owner, "2001/Noël en Bretagne"),
        },
    )
    assert r.status_code == 200, r.text
    assert (
        json.loads((lib / "2001" / "Noël en Bretagne" / folder_meta.META).read_text(encoding="utf-8"))["id"]
        == meta["id"]
    )

    publish(lib, srv_lib)
    stats = scan(server)
    assert stats.moved == 2 and stats.removed == 0 and stats.added == 0, stats
    assert folder_id(admin, "2001/Noël en Bretagne") == noel  # la même ligne : le partage tient
    assert admin.get(f"/api/shares/{share['id']}").json()["folders"][0]["rel_path"] == "2001/Noël en Bretagne"
    seen = admin.get(f"/api/shared/{share['id']}/photos").json()["items"]
    assert sorted(p["name"] for p in seen) == ["a.jpg", "b.jpg", "c.jpg"]  # sous-dossiers compris
    with inst(server).db.session() as s:
        a = s.query(Photo).filter(Photo.rel_path == "2001/Noël en Bretagne/a.jpg").one()
        assert a.id == a_id and s.get(Favorite, a_id) is not None
        assert s.query(PhotoTag).filter(PhotoTag.photo_id == a_id).count() == 1
    # la miniature a suivi le nouvel identifiant de la photo
    assert admin.get(f"/api/library/photos/{a.uid}/thumb/320").status_code == 200


def test_favorites_follow_the_file_and_moved_photos(pc, server):
    lib = inst(pc).paths.library
    jpeg(lib / "A" / "x.jpg", 1)
    jpeg(lib / "B" / "y.jpg", 2)
    scan(pc)
    stamp(pc)  # première publication : tous les dossiers ont leur fichier
    owner = authed(pc)
    owner.put(f"/api/library/photos/{uid_of(owner, 'x.jpg')}/favorite")
    r = owner.post(
        "/api/library/ops",
        json={"kind": "move_photos", "uids": [uid_of(owner, "x.jpg")], "into": folder_id(owner, "B")},
    )
    assert r.status_code == 200, r.text
    assert json.loads((lib / "B" / folder_meta.META).read_text(encoding="utf-8"))["favorites"] == ["x.jpg"]
    assert json.loads((lib / "A" / folder_meta.META).read_text(encoding="utf-8"))["favorites"] == []
    publish(lib, inst(server).paths.library)
    scan(server)
    admin = authed(server)
    assert admin.get("/api/library/summary").json()["favorites"] == 1
    owner.delete(f"/api/library/photos/{uid_of(owner, 'x.jpg')}/favorite")
    publish(lib, inst(server).paths.library)
    scan(server)
    assert admin.get("/api/library/summary").json()["favorites"] == 0


def test_merge_keeps_the_target_identity_and_undo_brings_the_source_back(pc):
    lib = inst(pc).paths.library
    jpeg(lib / "A" / "x.jpg", 1)
    jpeg(lib / "B" / "y.jpg", 2)
    scan(pc)
    stamp(pc)
    owner = authed(pc)
    ids = {d: folder_meta.read(lib / d).id for d in ("A", "B")}
    r = owner.post(
        "/api/library/ops",
        json={"kind": "merge_folders", "folder": folder_id(owner, "A"), "into": folder_id(owner, "B")},
    )
    assert r.status_code == 200, r.text
    assert not (lib / "A").exists() and folder_meta.read(lib / "B").id == ids["B"]
    assert owner.post(f"/api/library/ops/{r.json()['id']}/undo").status_code == 200
    assert folder_meta.read(lib / "A").id == ids["A"] and (lib / "A" / "x.jpg").is_file()


def test_a_rename_without_identity_loses_the_share_without_error(server):
    """Hors GalWin, un dossier sans `.galadriel.json` renommé : ses photos sont retrouvées, le partage du dossier
    non ; rien ne bloque."""
    lib = inst(server).paths.library
    jpeg(lib / "Vieux" / "a.jpg")
    scan(server)
    admin = authed(server)
    share = admin.post("/api/shares", json={"name": "Vieux", "folders": [folder_id(admin, "Vieux")]}).json()
    (lib / "Vieux").rename(lib / "Nouveau")
    stats = scan(server)
    assert (stats.renamed, stats.removed, stats.added) == (1, 0, 0) and not stats.errors
    assert admin.get(f"/api/shares/{share['id']}").json()["folders"] == []


def test_a_broken_or_copied_identity_is_ignored_and_reported(server):
    lib = inst(server).paths.library
    jpeg(lib / "A" / "a.jpg")
    jpeg(lib / "B" / "b.jpg")
    jpeg(lib / "C" / "c.jpg")
    same = folder_meta.new_id()
    folder_meta.write(lib / "A", folder_meta.Meta(same, {"a.jpg"}))
    folder_meta.write(lib / "B", folder_meta.Meta(same, {"b.jpg"}))  # dossier copié avec son fichier
    (lib / "C" / folder_meta.META).write_text("{pas du json", encoding="utf-8")
    stats = scan(server)
    assert any("même identité" in e for e in stats.errors) and any("illisible" in e for e in stats.errors)
    with inst(server).db.session() as s:
        assert {f.rel_path: f.uid for f in s.query(Folder).filter(Folder.rel_path.in_(["A", "B", "C"]))} == {
            "A": None,
            "B": None,
            "C": None,
        }
        assert s.query(Favorite).count() == 2  # les favoris de chaque fichier lisible valent quand même


def test_a_favorite_without_its_photo_is_ignored(server):
    lib = inst(server).paths.library
    jpeg(lib / "Été" / "à.jpg")
    folder_meta.write(lib / "Été", folder_meta.Meta(folder_meta.new_id(), {"à.jpg", "parti.jpg"}))
    stats = scan(server)
    assert not stats.errors
    with inst(server).db.session() as s:
        assert s.query(Favorite).count() == 1
