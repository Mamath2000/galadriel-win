"""Albums (règles sur des tags) : liste, aperçu, création, modification, suppression, photos d'un album."""

from datetime import datetime
from pathlib import PurePosixPath

import pytest
from conftest import authed, inst
from sqlalchemy import select

from app.db.models import DatePrecision, DateSource, Folder, Photo, Tag, TagCategory
from app.main import create_app
from app.service import photo_id


@pytest.fixture
def client(paths, settings):
    paths.library.mkdir(parents=True, exist_ok=True)
    app = create_app(settings)
    with inst(app).db.session() as s:
        root = Folder(rel_path="", name="")
        s.add(root)
        s.flush()
        a = Folder(rel_path="a", name="a", parent_id=root.id)
        b = Folder(rel_path="b", name="b", parent_id=root.id)
        s.add_all([a, b])
        noel, paul, mer = Tag(name="Noël"), Tag(name="Paul", category=TagCategory.PERSON), Tag(name="Mer")
        s.add_all([noel, paul, mer])
        s.flush()

        def add(rel, folder, year, tags):
            p = Photo(uid=photo_id(PurePosixPath(rel)), rel_path=rel, folder_id=folder.id, size=1, mtime_ns=1)
            p.set_date(datetime(year, 12, 24), DatePrecision.DAY, DateSource.EXIF)
            p.tags = tags
            s.add(p)

        add("a/1.jpg", a, 1977, [noel, paul])
        add("a/2.jpg", a, 1978, [noel])
        add("b/3.jpg", b, 1990, [noel, paul])
        add("b/4.jpg", b, 1990, [mer])
    return authed(app)


def tag_ids(client, *names):
    with inst(client.app).db.session() as s:
        return [s.scalar(select(Tag.id).where(Tag.name == n)) for n in names]


def test_preview(client):
    noel, paul = tag_ids(client, "Noël", "Paul")
    p = client.post("/api/library/albums/preview", json={"tags": [noel, paul], "match": "all"}).json()
    assert (p["count"], p["first_year"], p["last_year"], p["folders"], len(p["cover"])) == (2, 1977, 1990, 2, 2)
    p = client.post("/api/library/albums/preview", json={"tags": [noel, paul], "match": "any"}).json()
    assert p["count"] == 3
    p = client.post("/api/library/albums/preview", json={"tags": [noel], "year_from": 1978, "year_to": 1989}).json()
    assert p["count"] == 1
    assert client.post("/api/library/albums/preview", json={"tags": [9999]}).status_code == 422
    assert client.post("/api/library/albums/preview", json={"tags": []}).status_code == 422
    bad = {"tags": [noel], "year_from": 1990, "year_to": 1980}
    assert client.post("/api/library/albums/preview", json=bad).status_code == 422


def test_create_update_delete(client):
    noel, paul, mer = tag_ids(client, "Noël", "Paul", "Mer")
    r = client.post("/api/library/albums", json={"name": "  Noëls  avec Paul ", "tags": [noel, paul]})
    assert r.status_code == 201
    a = r.json()
    assert (a["name"], a["match"], a["count"], a["year_from"]) == ("Noëls avec Paul", "all", 2, None)
    assert sorted(t["name"] for t in a["tags"]) == ["Noël", "Paul"]

    dup = client.post("/api/library/albums", json={"name": "noëls avec paul", "tags": [mer]})
    assert dup.status_code == 409  # nom déjà pris (sans tenir compte des majuscules)

    a = client.put(
        f"/api/library/albums/{a['id']}", json={"name": "Noëls", "tags": [noel], "match": "any", "year_to": 1980}
    ).json()
    assert (a["name"], a["count"], a["year_to"]) == ("Noëls", 2, 1980)
    assert client.get("/api/library/summary").json()["albums"] == [{"id": a["id"], "name": "Noëls"}]

    # Photos de l'album, et l'album dans le détail d'une photo.
    items = client.get(f"/api/library/photos?album={a['id']}").json()["items"]
    assert len(items) == 2
    assert client.get(f"/api/library/photos/{items[0]['uid']}").json()["albums"] == [{"id": a["id"], "name": "Noëls"}]

    assert client.delete(f"/api/library/albums/{a['id']}").status_code == 204
    assert client.get(f"/api/library/albums/{a['id']}").status_code == 404
    assert client.get("/api/library/photos?album=1").status_code == 404
    assert len(client.get("/api/library/tags").json()) == 3  # les tags restent


def test_album_follows_tags(client):
    (mer,) = tag_ids(client, "Mer")
    a = client.post("/api/library/albums", json={"name": "Mer", "tags": [mer]}).json()
    assert a["count"] == 1
    with inst(client.app).db.session() as s:
        p = s.scalar(select(Photo).where(Photo.rel_path == "a/1.jpg"))
        p.tags = [*p.tags, s.get(Tag, mer)]
    assert client.get(f"/api/library/albums/{a['id']}").json()["count"] == 2


def test_list_sorted(client):
    noel, mer = tag_ids(client, "Noël", "Mer")
    client.post("/api/library/albums", json={"name": "B", "tags": [noel]})
    client.post("/api/library/albums", json={"name": "a", "tags": [mer]})
    assert [a["name"] for a in client.get("/api/library/albums").json()] == ["a", "B"]
    assert [a["name"] for a in client.get("/api/library/albums?sort=count").json()] == ["B", "a"]
    assert [a["name"] for a in client.get("/api/library/albums?sort=recent").json()][0] in ("a", "B")
