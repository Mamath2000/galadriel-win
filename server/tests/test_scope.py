"""Périmètre d'un partage (homelab#417, #426) : aucun accès hors périmètre, même en devinant une adresse. Un compte de
l'instance, lui, voit toute la bibliothèque, quel que soit son rôle (homelab#460)."""

from datetime import datetime
from pathlib import PurePosixPath

import pytest
from conftest import authed, inst
from PIL import Image

from app.db.models import DatePrecision, DateSource, Folder, Photo, PhotoTag, Tag, TagCategory
from app.library import thumbs
from app.main import create_app
from app.service import photo_id

A, SUB, B = "2001/Alpha", "2001/Alpha/Sous", "2002/Beta"


@pytest.fixture
def world(paths, settings):
    """Quatre dossiers (racine, Alpha et son sous-dossier, Beta) et des photos taguées « famille » ou « secret »."""
    paths.library.mkdir(parents=True, exist_ok=True)
    app = create_app(settings)
    db = inst(app).db
    ids: dict[str, int] = {}
    with db.session() as s:
        root = Folder(rel_path="", name="")
        s.add(root)
        s.flush()
        folders = {}
        parent = {"2001": root, "2002": root}
        for rel in ("2001", "2002", A, SUB, B):
            par = parent.get(rel) or folders[rel.rsplit("/", 1)[0]]
            f = Folder(rel_path=rel, name=rel.rsplit("/", 1)[-1], parent_id=par.id)
            s.add(f)
            s.flush()
            folders[rel] = f
            ids[f"folder:{rel}"] = f.id
        ids["folder:"] = root.id
        famille = Tag(category=TagCategory.THEME, name="famille")
        secret = Tag(category=TagCategory.THEME, name="secret")
        s.add_all([famille, secret])
        s.flush()
        ids["tag:famille"], ids["tag:secret"] = famille.id, secret.id

        def add(rel, folder, tag=None):
            p = Photo(
                uid=photo_id(PurePosixPath(rel)),
                rel_path=rel,
                folder_id=folders[folder].id,
                size=1,
                mtime_ns=1,
                search_text=rel.lower(),
                lat=47.5,
                lon=-3.1,
            )
            p.set_date(None, None, DateSource.UNKNOWN)
            s.add(p)
            s.flush()
            if tag:
                s.add(PhotoTag(photo_id=p.id, tag_id=ids[f"tag:{tag}"]))
            ids[f"photo:{rel}"] = p.id
            return p

        add(f"{A}/a1.jpg", A, "famille")
        add(f"{A}/a2.jpg", A)
        add(f"{SUB}/s1.jpg", SUB)
        add(f"{B}/b1.jpg", B, "famille")  # dans Beta, mais tagué famille
        add(f"{B}/b2.jpg", B, "secret")
        add(f"{B}/b3.jpg", B)
    uids = {k.split(":", 1)[1]: photo_id(PurePosixPath(k.split(":", 1)[1])) for k in ids if k.startswith("photo:")}
    for uid in uids.values():  # miniatures présentes : un refus vient du périmètre, pas d'un fichier absent
        thumbs.thumb_path(paths.thumbs, uid, 320).parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (8, 8)).save(thumbs.thumb_path(paths.thumbs, uid, 320), "WEBP")
    return app, ids, uids, settings


class Shared:
    """La consultation d'un partage : mêmes routes que la bibliothèque, sous `/api/shared/<partage>`."""

    def __init__(self, client, share_id):
        self.client, self.base = client, f"/api/shared/{share_id}"

    def get(self, path, **kw):
        return self.client.get(f"{self.base}{path}", **kw)


class Library(Shared):
    def __init__(self, client):
        self.client, self.base = client, "/api/library"


def scoped(world, folders=(), tags=()):
    """Un partage ouvert à Claire, qui n'a d'autre accès à ce périmètre que lui."""
    app, ids, uids, settings = world
    owner, claire = authed(app), authed(app, "reader", "claire")
    user = claire.get("/api/auth/me").json()["id"]
    body = {
        "name": "x",
        "folders": [ids[f"folder:{f}"] for f in folders],
        "tags": [ids[f"tag:{t}"] for t in tags],
        "users": [user],
    }
    share = owner.post("/api/shares", json=body).json()
    return owner, Shared(claire, share["id"]), uids, ids


def names(view, **params):
    items = []
    cursor = None
    while True:
        r = view.get("/photos", params={**params, **({"cursor": cursor} if cursor else {})}).json()
        items += [i["name"] for i in r["items"]]
        cursor = r["next"]
        if not cursor:
            return sorted(items)


@pytest.mark.parametrize("role", ["reader", "operator", "owner"])
def test_every_role_sees_the_whole_library(world, role):
    app, ids, uids, settings = world
    view = Library(authed(app, role))
    assert len(names(view)) == 6 and view.get("/summary").json()["total"] == 6
    assert {t["name"] for t in view.get("/tags").json()} == {"famille", "secret"}
    for uid in uids.values():
        assert view.get(f"/photos/{uid}").status_code == 200
        assert view.get(f"/photos/{uid}/thumb/320").status_code == 200


def test_a_folder_scope_includes_its_subfolders_only(world):
    owner, view, uids, ids = scoped(world, folders=[A])
    assert names(view) == ["a1.jpg", "a2.jpg", "s1.jpg"]
    assert view.get("/summary").json()["total"] == 3
    shown = {f["rel_path"]: f["total"] for f in view.get("/folders").json()}
    assert shown[A] == 3 and shown[SUB] == 1 and not {"2002", B} & set(shown)  # Beta n'existe pas pour elle
    assert view.get(f"/folders/{ids['folder:' + B]}").status_code == 404
    assert view.get("/photos", params={"folder": ids["folder:" + B]}).status_code == 404
    assert view.get("/photos", params={"folder": ids["folder:" + B], "direct": True}).status_code == 404
    detail = view.get(f"/folders/{ids['folder:' + A]}").json()
    assert detail["total"] == 3 and [c["name"] for c in detail["children"]] == ["Sous"]
    assert detail["tags"] == [{"id": ids["tag:famille"], "name": "famille", "category": "theme", "count": 1}]
    for rel in ("b1.jpg", "b2.jpg", "b3.jpg"):
        uid = uids[f"{B}/{rel}"]
        assert view.get(f"/photos/{uid}").status_code == 404
        assert view.get(f"/photos/{uid}/thumb/320").status_code == 404
        assert view.get(f"/photos/{uid}/image").status_code == 404
    assert view.get(f"/photos/{uids[A + '/a1.jpg']}/thumb/320").status_code == 200
    assert view.get(f"/photos/{uids[A + '/a1.jpg']}").status_code == 200


def test_a_tag_scope_reaches_photos_in_any_folder(world):
    owner, view, uids, ids = scoped(world, tags=["famille"])
    assert names(view) == ["a1.jpg", "b1.jpg"]
    assert {A, B} <= {f["rel_path"] for f in view.get("/folders").json()}
    assert names(view, folder=ids["folder:" + B]) == ["b1.jpg"]  # Beta : seulement la photo taguée
    tags = view.get("/tags").json()
    assert [(t["name"], t["count"]) for t in tags] == [("famille", 2)]  # « secret » n'existe pas pour elle
    assert view.get(f"/photos/{uids[B + '/b2.jpg']}").status_code == 404


def test_folders_and_tags_add_up(world):
    owner, view, uids, ids = scoped(world, folders=[SUB], tags=["secret"])
    assert names(view) == ["b2.jpg", "s1.jpg"]


def test_search_and_suggestions_do_not_leak(world):
    owner, view, uids, ids = scoped(world, folders=[A])
    r = view.get("/search", params={"q": "b1"}).json()
    assert r["items"] == []
    r = view.get("/search", params={"q": "beta"}).json()
    assert r["items"] == [] and r["suggestions"]["folders"] == []
    r = view.get("/search", params={"q": "secret"}).json()
    assert r["items"] == [] and r["suggestions"]["tags"] == []
    r = view.get("/search", params={"q": "alpha"}).json()
    assert len(r["items"]) == 3  # le chemin « alpha » : les photos du partage seulement
    assert all(f["rel_path"].startswith("2001") for f in r["suggestions"]["folders"])


def test_years_and_months_count_only_visible_photos(world):
    app, ids, uids, settings = world
    with inst(app).db.session() as s:
        for rel, when in ((f"{A}/a1.jpg", datetime(1990, 7, 14)), (f"{B}/b3.jpg", datetime(1990, 7, 15))):
            p = s.query(Photo).filter(Photo.rel_path == rel).one()
            p.set_date(when, DatePrecision.DAY, DateSource.MANUAL)
    owner, view, uids, ids = scoped(world, folders=[A])
    assert [(y["year"], y["count"]) for y in view.get("/years").json()] == [(1990, 1)]
    assert Library(owner).get("/years").json()[0]["count"] == 2
    assert view.get("/years/1990").json()["count"] == 1
    assert view.get("/years/1991").status_code == 404


def test_the_root_folder_opens_everything(world):
    owner, view, uids, ids = scoped(world, folders=[""])
    assert len(names(view)) == 6


def test_a_scope_follows_the_folder_it_names(world):
    owner, view, uids, ids = scoped(world, folders=[A])
    app = world[0]
    with inst(app).db.session() as s:
        for p in s.query(Photo).filter(Photo.folder_id == ids["folder:" + SUB]):
            s.delete(p)
        s.delete(s.get(Folder, ids["folder:" + A]))  # le dossier disparaît : le périmètre ne s'élargit pas
        s.flush()
    assert names(view) == []
