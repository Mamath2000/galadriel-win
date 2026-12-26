"""Publication de la bibliothèque vers le serveur, côté moteur local (homelab#508) : aperçu, préparation, fin."""

from __future__ import annotations

import json
import os
import shutil

import pytest
from conftest import authed, inst, make_instance
from test_folder_meta import folder_id, jpeg, scan, uid_of

from app.config import Settings
from app.library import folder_meta, publish
from app.main import create_app

pytestmark = pytest.mark.skipif(shutil.which("exiftool") is None, reason="exiftool absent")


@pytest.fixture
def pc(tmp_path):
    settings = Settings(data=tmp_path / "pc", role="editor")
    make_instance(settings)
    return create_app(settings)


def published(owner) -> dict:
    """Préparation puis fin, sans Syncthing : ce que GalWin enchaîne autour de l'envoi."""
    assert owner.post("/api/library/publish/prepare").status_code == 200
    r = owner.post("/api/library/publish/done")
    assert r.status_code == 200, r.text
    return r.json()


def test_the_first_publication_sends_everything_then_only_what_changed(pc):
    lib = inst(pc).paths.library
    jpeg(lib / "2001" / "Noël" / "a.jpg", 1)
    jpeg(lib / "2001" / "Noël" / "b.jpg", 2)
    jpeg(lib / "2002" / "Été" / "c.jpg", 3)
    (lib / "2002" / "Été" / "c.dng").write_bytes(b"raw")
    (lib / ".galadriel").mkdir()
    (lib / ".galadriel" / "corbeille.jpg").write_bytes(b"x")  # la corbeille reste sur le PC
    (lib / "2001" / ".galadriel-ordre.tmp").write_bytes(b"x")
    scan(pc)
    owner = authed(pc)

    first = owner.get("/api/library/publish").json()
    assert first["first"] is True and first["pending"] is True
    assert (first["added"], first["modified"], first["deleted"]) == (3, 0, 0)  # le RAW suit son JPEG
    assert first["files"] == 4 and first["renamed"] == []
    assert not (lib / "2001" / "Noël" / folder_meta.META).exists()  # l'aperçu n'écrit rien

    prepared = owner.post("/api/library/publish/prepare").json()
    assert (lib / "2001" / "Noël" / folder_meta.META).is_file() and (lib / "2002" / folder_meta.META).is_file()
    assert prepared["files"] > 4  # les `.galadriel.json` partent avec
    done = owner.post("/api/library/publish/done").json()
    assert done["pending"] is False and done["first"] is False and done["published_at"]
    assert first["folders"] == {"new": ["", "2001", "2001/Noël", "2002", "2002/Été"], "changed": []}
    assert done["folders"] == {"new": [], "changed": []}

    # dans GalWin : un dossier renommé, une photo supprimée, une modifiée, une ajoutée
    r = owner.post(
        "/api/library/ops",
        json={"kind": "rename_folder", "folder": folder_id(owner, "2001/Noël"), "name": "Noël en Bretagne"},
    )
    assert r.status_code == 200, r.text
    r = owner.post("/api/library/ops", json={"kind": "delete_photos", "uids": [uid_of(owner, "c.jpg")]})
    assert r.status_code == 200, r.text
    jpeg(lib / "2001" / "Noël en Bretagne" / "b.jpg", 9)
    jpeg(lib / "2003" / "d.jpg", 4)
    after = owner.get("/api/library/publish").json()
    assert after["renamed"] == [{"from": "2001/Noël", "to": "2001/Noël en Bretagne"}]
    assert (after["added"], after["modified"], after["deleted"], after["moved"]) == (1, 1, 1, 0), after
    # à dire avant de partager (homelab#519) : jamais publié, ou modifié depuis (renommé, une photo changée ou en moins)
    assert after["folders"] == {"new": ["2003"], "changed": ["", "2001", "2001/Noël en Bretagne", "2002", "2002/Été"]}
    assert after["added_examples"] == ["2003/d.jpg"] and after["deleted_examples"] == ["2002/Été/c.jpg"]
    assert published(owner)["pending"] is False


def test_photos_renamed_with_their_folder_are_neither_added_nor_deleted(pc):
    lib = inst(pc).paths.library
    jpeg(lib / "1987" / "Noël" / "Noël - 001.jpg", 1)
    jpeg(lib / "1987" / "Noël" / "Noël - 002.jpg", 2)
    scan(pc)
    owner = authed(pc)
    published(owner)
    r = owner.post(
        "/api/library/ops", json={"kind": "rename_folder", "folder": folder_id(owner, "1987/Noël"), "name": "Été"}
    )
    assert r.status_code == 200, r.text
    assert (lib / "1987" / "Été" / "Été - 001.jpg").is_file()
    preview = owner.get("/api/library/publish").json()
    assert (preview["added"], preview["deleted"], preview["moved"]) == (0, 0, 2), preview
    assert preview["renamed"] == [{"from": "1987/Noël", "to": "1987/Été"}]


def test_a_favorite_alone_is_worth_a_publication(pc):
    lib = inst(pc).paths.library
    jpeg(lib / "A" / "x.jpg", 1)
    scan(pc)
    owner = authed(pc)
    published(owner)
    owner.put(f"/api/library/photos/{uid_of(owner, 'x.jpg')}/favorite")
    preview = owner.get("/api/library/publish").json()
    assert preview["pending"] is True and preview["files"] == 1 and preview["modified"] == 0


def test_done_without_prepare_changes_nothing(pc):
    jpeg(inst(pc).paths.library / "A" / "x.jpg", 1)
    scan(pc)
    owner = authed(pc)
    assert owner.post("/api/library/publish/done").json()["first"] is True


# --- PC délié puis relié (homelab#518) ---


def relink(pc, server: dict, known: dict | None = None, published_at: str | None = None) -> None:
    """Ce que GalWin dépose en reliant le PC : l'état du serveur, et ce que ce PC y avait publié."""
    state = inst(pc).paths.state
    (state / publish.RELINKED).write_text(
        json.dumps({**server, "known": known, "published_at": published_at}), encoding="utf-8"
    )


def test_relinked_to_an_empty_server_everything_is_to_publish_again(pc):
    lib = inst(pc).paths.library
    jpeg(lib / "2001" / "a.jpg", 1)
    scan(pc)
    owner = authed(pc)
    assert published(owner)["pending"] is False
    relink(pc, {"files": {}, "folders": {}}, known=publish.snapshot(lib)["files"])
    preview = owner.get("/api/library/publish").json()
    assert preview["pending"] is True and preview["first"] is True and preview["added"] == 1, preview
    assert not (inst(pc).paths.state / publish.RELINKED).exists()
    assert owner.post("/api/library/publish/prepare").json()["aside"] == {}
    assert owner.post("/api/library/publish/done").json()["pending"] is False


def test_relinked_to_the_same_server_only_what_changed_is_to_publish(pc):
    lib = inst(pc).paths.library
    for name, shade in (("garde", 1), ("supprime", 2), ("modifie", 3)):
        jpeg(lib / "2001" / f"{name}.jpg", shade)
    jpeg(lib / "2002" / "Noël" / "x.jpg", 4)
    scan(pc)
    owner = authed(pc)
    published(owner)
    server = publish.snapshot(lib)
    known = dict(server["files"])
    server["files"]["2001/inconnue.jpg"] = [12, 1]  # jamais venue de ce PC
    server["files"]["2001/garde.jpg"][1] += 1_000_000_000  # date arrondie par l'autre système de fichiers
    # pendant la coupure
    (lib / "2001" / "supprime.jpg").unlink()
    jpeg(lib / "2001" / "modifie.jpg", 200)
    os.utime(lib / "2001" / "modifie.jpg", (1, 1))
    jpeg(lib / "2001" / "ajoute.jpg", 5)
    r = owner.post(
        "/api/library/ops", json={"kind": "rename_folder", "folder": folder_id(owner, "2002/Noël"), "name": "Été"}
    )
    assert r.status_code == 200, r.text

    relink(pc, server, known, "2026-12-01T10:00:00+00:00")
    preview = owner.get("/api/library/publish").json()
    assert (preview["added"], preview["modified"], preview["deleted"], preview["moved"]) == (1, 1, 1, 0), preview
    assert preview["renamed"] == [{"from": "2002/Noël", "to": "2002/Été"}]
    assert preview["kept"] == 1 and preview["first"] is False and preview["published_at"].startswith("2026-12-01")
    aside = owner.post("/api/library/publish/prepare").json()["aside"]
    assert {"2001/supprime.jpg", "2001/modifie.jpg", "2002/Noël/x.jpg"} <= set(aside), aside
    assert not {"2001/garde.jpg", "2001/inconnue.jpg", "2001/ajoute.jpg"} & set(aside), aside
    # une publication interrompue garde la liste ; une publication finie l'oublie
    assert owner.post("/api/library/publish/prepare").json()["aside"] == aside
    assert owner.post("/api/library/publish/done").json()["pending"] is False
    assert owner.post("/api/library/publish/prepare").json()["aside"] == {}


def test_photos_of_another_library_are_never_announced_as_deleted(pc):
    lib = inst(pc).paths.library
    jpeg(lib / "2001" / "a.jpg", 1)
    scan(pc)
    owner = authed(pc)
    relink(pc, {"files": {"1950/b.jpg": [10, 1], "2001/a.jpg": [10, 1]}, "folders": {"f" * 32: "1950"}})
    prepared = owner.post("/api/library/publish/prepare").json()
    assert prepared["deleted"] == 0 and prepared["kept"] == 2 and prepared["aside"] == {}, prepared
