"""Corbeille de la bibliothèque dans GalWin : ce qu'une suppression ou un scan retire y va, seul le propriétaire la
vide ; rapport de scan et photos de l'aperçu de publication."""

from __future__ import annotations

import os
import shutil
from pathlib import PurePosixPath

import pytest
from conftest import authed, inst, make_instance
from test_folder_meta import folder_id, jpeg, scan, uid_of

from app.config import Settings
from app.db.models import LibraryOp
from app.library import publish, thumbs
from app.library.trash import TRASH
from app.main import create_app
from app.service import photo_id

pytestmark = pytest.mark.skipif(shutil.which("exiftool") is None, reason="exiftool absent")
A_AND_C = ("2001/a.jpg", "2002/a.jpg")


@pytest.fixture
def pc(tmp_path):
    settings = Settings(data=tmp_path / "pc", role="editor")
    make_instance(settings)
    return create_app(settings)


@pytest.fixture
def lib(pc):
    root = inst(pc).paths.library
    jpeg(root / "2001" / "a.jpg", 1, "Plage")
    jpeg(root / "2001" / "b.jpg", 90)
    jpeg(root / "2002" / "c.jpg", 200)
    scan(pc)
    return root


def job_scan(pc) -> dict:
    """Le scan tel que l'interface le lance ; rend son rapport."""
    owner = authed(pc)
    assert owner.post("/api/library/scan").status_code == 202
    inst(pc).scan_job.wait(30)
    return owner.get("/api/library/scan/report").json()


def delete(owner, *names: str) -> dict:
    r = owner.post("/api/library/ops", json={"kind": "delete_photos", "uids": [uid_of(owner, n) for n in names]})
    assert r.status_code == 200, r.text
    return r.json()


def thumb(owner, op: int, uid: str):
    return owner.get(f"/api/library/trash/{op}/{uid}/thumb/320")


def rels(photos: list[dict]) -> list[str]:
    return [p["rel"] for p in photos]


def test_a_deletion_is_shown_with_its_own_thumbnail_and_restored(pc, lib):
    owner = authed(pc)
    uid = uid_of(owner, "a.jpg")
    before = owner.get(f"/api/library/photos/{uid}/thumb/320").content
    op = delete(owner, "a.jpg")
    [entry] = owner.get("/api/library/trash").json()
    assert (entry["id"], entry["count"], entry["restorable"]) == (op["id"], 1, True) and entry["size"] > 0
    assert entry["photos"] == [{"uid": uid, "rel": "2001/a.jpg"}]
    # une autre photo prend le même nom, donc le même identifiant : chacune garde sa miniature
    jpeg(lib / "2001" / "a.jpg", 250)
    scan(pc)
    assert thumb(owner, op["id"], uid).content == before
    assert owner.get(f"/api/library/photos/{uid}/thumb/320").content != before
    (lib / "2001" / "a.jpg").unlink()
    scan(pc)
    assert owner.post(f"/api/library/ops/{op['id']}/undo").status_code == 200
    assert (lib / "2001" / "a.jpg").is_file()
    assert owner.get(f"/api/library/photos/{uid}/thumb/320").content == before
    assert thumb(owner, op["id"], uid).status_code == 404
    assert [e["kind"] for e in owner.get("/api/library/trash").json()] == ["missing"]  # l'autre a.jpg


def test_the_thumbnail_of_an_older_deletion_is_made_again(pc, lib):
    owner = authed(pc)
    uid = uid_of(owner, "a.jpg")
    op = delete(owner, "a.jpg")
    shutil.rmtree(inst(pc).paths.trash)
    assert thumb(owner, op["id"], uid).status_code == 200


def test_only_the_owner_empties_the_trash_and_only_what_was_shown(pc, lib):
    owner = authed(pc)
    uid = uid_of(owner, "a.jpg")
    old, recent = delete(owner, "a.jpg"), delete(owner, "c.jpg")
    with inst(pc).db.session() as s:
        for op in s.query(LibraryOp):
            op.created_at = op.created_at.replace(year=2000)
    inst(pc).recover()  # au démarrage : rien n'expire
    assert owner.get("/api/library/ops").json()[0]["trash_until"] is None
    assert len(owner.get("/api/library/trash").json()) == 2

    jpeg(lib / "2001" / "a.jpg", 250)
    scan(pc)
    os.chmod(next((lib / TRASH).rglob("a.jpg")), 0o444)  # Windows refuse de supprimer un fichier en lecture seule
    body = {"ids": [old["id"]]}
    assert authed(pc, "operator").post("/api/library/trash/empty", json=body).status_code == 403
    assert owner.post("/api/library/trash/empty", json=body).json() == {"emptied": 1, "photos": 1}
    assert [e["id"] for e in owner.get("/api/library/trash").json()] == [recent["id"]]
    assert [p.name for p in (lib / TRASH).rglob("*.jpg")] == ["c.jpg"]
    assert (lib / "2001" / "a.jpg").is_file()
    assert owner.get(f"/api/library/photos/{uid}/thumb/320").status_code == 200  # celle de la nouvelle photo
    assert owner.post(f"/api/library/ops/{old['id']}/undo").status_code == 422
    assert owner.post("/api/library/trash/empty", json=body).json()["emptied"] == 0


def test_emptying_never_leaves_the_folder_of_its_entry(pc, lib):
    owner = authed(pc)
    op = delete(owner, "a.jpg")
    with inst(pc).db.session() as s:
        row = s.get(LibraryOp, op["id"])
        row.data = row.data.replace(inst(pc).ops.trash.pending(s)[0].data.split('"trash": "')[1].split('"')[0], "..")
    assert owner.post("/api/library/trash/empty", json={"ids": [op["id"]]}).status_code == 422
    assert (lib / "2001" / "b.jpg").is_file() and list((lib / TRASH).rglob("a.jpg"))


def test_what_a_scan_no_longer_finds_leaves_a_card_and_its_thumbnail(pc, lib, tmp_path):
    owner = authed(pc)
    uid = uid_of(owner, "a.jpg")
    owner.put(f"/api/library/photos/{uid}/favorite")
    before = owner.get(f"/api/library/photos/{uid}/thumb/320").content
    shutil.move(lib / "2001" / "a.jpg", tmp_path / "ailleurs.jpg")
    found = job_scan(pc)["found"]
    assert found["missing"] == [{"uid": uid, "rel": "2001/a.jpg"}] and found["counts"]["missing"] == 1
    assert owner.get(f"/api/library/photos/{uid}").status_code == 404
    [entry] = owner.get("/api/library/trash").json()
    assert (entry["kind"], entry["id"], entry["restorable"], entry["size"]) == ("missing", found["trash"], False, 0)
    card = entry["photos"][0]
    assert card["rel"] == "2001/a.jpg" and card["tags"] == ["Plage"] and card["favorite"] is True
    assert thumb(owner, entry["id"], uid).content == before
    assert not owner.get("/api/library/ops").json()[0]["undoable"]
    assert "hors de GalWin" in owner.post(f"/api/library/ops/{entry['id']}/undo").json()["detail"]
    # remise à sa place dans l'Explorateur : elle n'est plus disparue
    shutil.move(tmp_path / "ailleurs.jpg", lib / "2001" / "a.jpg")
    job_scan(pc)
    assert owner.get("/api/library/trash").json() == []


def test_a_photo_renamed_in_the_explorer_is_not_missing(pc, lib):
    (lib / "2001" / "a.jpg").rename(lib / "2002" / "z.jpg")
    found = job_scan(pc)["found"]
    assert [(p["from"], p["rel"]) for p in found["renamed"]] == [("2001/a.jpg", "2002/z.jpg")]
    assert found["added"] == [] and found["missing"] == [] and authed(pc).get("/api/library/trash").json() == []


def test_a_scan_that_finds_nothing_keeps_the_last_report(pc, lib):
    jpeg(lib / "2003" / "d.jpg", 5)
    first = job_scan(pc)
    assert rels(first["found"]["added"]) == ["2003/d.jpg"]
    assert job_scan(pc)["found"] == first["found"]


def test_a_folder_that_takes_the_place_of_another(pc, lib):
    """Dossier supprimé, un autre renommé à sa place : les photos du premier sont à la corbeille sous leur vrai nom."""
    owner = authed(pc)
    jpeg(lib / "2002" / "a.jpg", 33)
    scan(pc)
    images = {n: owner.get(f"/api/library/photos/{photo_id(PurePosixPath(n))}/thumb/320").content for n in A_AND_C}
    assert images["2001/a.jpg"] != images["2002/a.jpg"]
    assert owner.post("/api/library/publish/prepare").status_code == 200  # chaque dossier a son identité
    scan(pc)
    shutil.rmtree(lib / "2001")
    (lib / "2002").rename(lib / "2001")
    report = job_scan(pc)
    assert report["errors"] == []
    assert sorted(rels(report["found"]["missing"])) == ["2001/a.jpg", "2001/b.jpg"]
    assert report["found"]["folders"] == [{"from": "2002", "to": "2001"}]
    uid = photo_id(PurePosixPath("2001/a.jpg"))
    assert owner.get(f"/api/library/photos/{uid}/thumb/320").content == images["2002/a.jpg"]
    assert thumb(owner, report["found"]["trash"], uid).content == images["2001/a.jpg"]


def test_the_server_has_no_trash(tmp_path):
    """Sur le serveur, ce qui disparaît a été supprimé par une publication : dans la corbeille de Syncthing."""
    settings = Settings(data=tmp_path / "srv")
    make_instance(settings)
    app = create_app(settings)
    lib = inst(app).paths.library
    jpeg(lib / "a.jpg")
    jpeg(lib / "b.jpg", 9)
    scan(app)
    (lib / "a.jpg").unlink()
    assert rels(job_scan(app)["found"]["missing"]) == ["a.jpg"]
    with inst(app).db.session() as s:
        assert s.query(LibraryOp).count() == 0
    assert authed(app).get("/api/library/trash").status_code == 404
    assert authed(app, "reader").get("/api/library/scan/report").status_code == 403


# --- publication ------------------------------------------------------------------------------------------------------


def published(owner) -> None:
    assert owner.post("/api/library/publish/prepare").status_code == 200
    assert owner.post("/api/library/publish/done").status_code == 200


def test_the_photos_to_publish_are_listed_with_their_thumbnails(pc, lib):
    owner = authed(pc)
    published(owner)
    r = owner.post(
        "/api/library/ops", json={"kind": "rename_folder", "folder": folder_id(owner, "2001"), "name": "Mer"}
    )
    assert r.status_code == 200, r.text
    op = delete(owner, "a.jpg")  # publiée sous 2001/, supprimée sous Mer/
    r = owner.post(
        "/api/library/ops", json={"kind": "rename_folder", "folder": folder_id(owner, "Mer"), "name": "Océan"}
    )
    assert r.status_code == 200, r.text
    (lib / "2002" / "c.jpg").unlink()
    jpeg(lib / "2002" / "d.jpg", 77)
    missing = job_scan(pc)["found"]["trash"]
    listed = owner.get("/api/library/publish/photos").json()
    assert rels(listed["added"]) == ["2002/d.jpg"] and listed["modified"] == listed["moved"] == []
    assert owner.get(f"/api/library/photos/{listed['added'][0]['uid']}/thumb/320").status_code == 200
    assert {(p["rel"], p["trash"]) for p in listed["deleted"]} == {("Océan/a.jpg", op["id"]), ("2002/c.jpg", missing)}
    for p in listed["deleted"]:
        assert thumb(owner, p["trash"], p["uid"]).status_code == 200
    # corbeille vidée : la photo reste annoncée, sans miniature
    owner.post("/api/library/trash/empty", json={"ids": [op["id"], missing]})
    assert [p["trash"] for p in owner.get("/api/library/publish/photos").json()["deleted"]] == [None, None]


def test_an_unreadable_folder_is_not_published_as_deleted(pc, lib, monkeypatch):
    owner = authed(pc)
    published(owner)
    scandir = os.scandir

    def refused(path="."):
        if os.path.basename(path) == "2001":
            raise PermissionError(13, "accès refusé", str(path))
        return scandir(path)

    monkeypatch.setattr(os, "scandir", refused)
    preview = owner.get("/api/library/publish").json()
    assert (preview["pending"], preview["deleted"], preview["unreadable"]) == (False, 0, ["2001"]), preview
    published(owner)
    monkeypatch.undo()
    # la publication faite entre-temps n'a rien oublié
    preview = owner.get("/api/library/publish").json()
    assert (preview["pending"], preview["unreadable"]) == (False, []), preview
    assert publish.settle(None, {"files": {}, "folders": {}, "unreadable": ["x"]})["files"] == {}


def test_thumbs_and_trash_do_not_share_a_folder(pc):
    paths = inst(pc).paths
    assert thumbs.thumb_path(paths.thumbs, "0" * 16, 320).parents[1] != paths.trash
