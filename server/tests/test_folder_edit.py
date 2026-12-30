"""Écran « Modifier le dossier » (homelab#533) : tout enregistré en une fois, annulé en une fois, et détection des
personnes coupée par dossier ou par photo. Bibliothèque et reconnaissance simulée de `test_people.py`."""

import pytest
from conftest import inst
from sqlalchemy import select
from test_people import FakeEngine, World, jpeg, needs_exiftool, world  # noqa: F401 - fixture

from app.db.models import Folder, LibraryOp, Photo, TagCategory
from app.library import Scanner

pytestmark = needs_exiftool
URL = "/api/library/folder-edit"


@pytest.fixture
def w(world):  # noqa: F811
    return Desk(world)


class Desk:
    def __init__(self, base: World):
        self.world, self.client, self.people = base, base.client, base.people
        self.lib = base.paths.library

    def id(self, path: str) -> int:
        return next(f["id"] for f in self.client.get("/api/library/folders").json() if f["rel_path"] == path)

    def view(self, path: str) -> dict:
        r = self.client.get(f"{URL}/{self.id(path)}")
        assert r.status_code == 200, r.text
        return r.json()

    def photo(self, path: str, name: str) -> dict:
        return next(p for p in self.view(path)["photos"] if p["name"] == name)

    def uids(self, path: str, *names: str) -> list[str]:
        by = {p["name"]: p["uid"] for p in self.view(path)["photos"]}
        return [by[n] for n in names] if names else list(by.values())

    def save(self, path: str, status: int = 200, **body) -> dict:
        r = self.client.post(URL, json={"folder": self.id(path), **body})
        assert r.status_code == status, r.text
        self.people.wait()
        return r.json()

    def undo(self, saved: dict) -> None:
        r = self.client.post(f"{URL}/undo", json={"steps": saved["steps"]})
        assert r.status_code == 200, r.text
        self.people.wait()

    def names(self, path: str) -> list[str]:
        return [p["name"] for p in self.view(path)["photos"]]

    def tags(self, path: str, name: str) -> set[str]:
        return {t["name"] for t in self.photo(path, name)["tags"]}

    def ops(self) -> int:
        with inst(self.world.app).db.session() as s:
            return len(s.scalars(select(LibraryOp)).all())

    def files(self) -> set[str]:
        found = (p.relative_to(self.lib).as_posix() for p in self.lib.rglob("*") if not p.name.startswith("."))
        return {f for f in found if not f.startswith(".")}

    def named(self) -> None:
        """Plage analysée : Paul confirmé sur p1, p2 et p3 ; Luc et Nora sans nom."""
        self.world.analyze("Plage")
        self.world.act("attach", groups=[self.world.group_of("p1.jpg")["id"]], name="Paul")


PLAGE, MONTAGNE = "2001/Plage", "2001/Montagne"


def test_everything_is_saved_then_undone_at_once(w):
    before, tree = w.view(PLAGE)["photos"], w.files()
    p1, p2, l1, l2 = w.uids(PLAGE, "p1.jpg", "p2.jpg", "l1.jpg", "l2.jpg")
    rest = [u for u in w.uids(PLAGE) if u not in (p1, l1)]
    saved = w.save(
        PLAGE,
        photos=[
            {"uid": p1, "date": "2001-07", "place": "Royan", "gps": [45.6, -1.03]},
            {"uid": p2, "date": "2001-07", "add": [{"name": "Vacances", "category": "theme"}]},
        ],
        new=[{"key": "new-1", "name": "Dune"}],
        moves=[{"folder": "new-1", "uids": [p1, l1]}],
        orders=[
            {"folder": "new-1", "uids": [p1, l1]},
            {"folder": w.id(PLAGE), "uids": [l2, *(u for u in rest if u != l2)]},
        ],
    )
    assert saved["photos"] == 3 and not saved["failed"]
    dune = w.view(f"{PLAGE}/Dune")["photos"]
    assert [p["name"] for p in dune] == ["Dune - 001.jpg", "Dune - 002.jpg"]
    assert (dune[0]["taken_at"][:7], dune[0]["precision"], dune[0]["place"]) == ("2001-07", "month", "Royan")
    assert round(dune[0]["lat"], 2) == 45.6 and round(dune[0]["lon"], 2) == -1.03
    here = w.view(PLAGE)
    assert [f["path"] for f in here["folders"]] == ["Dune"] and here["folders"][0]["count"] == 2
    assert here["photos"][0]["name"] == "Plage - 001.jpg"
    assert sum("Vacances" in {t["name"] for t in p["tags"]} for p in here["photos"]) == 1

    w.undo(saved)
    assert w.files() == tree and not (w.lib / PLAGE / "Dune").exists()
    after = w.view(PLAGE)["photos"]
    drop = ("size",)
    assert [{k: v for k, v in p.items() if k not in drop} for p in after] == [
        {k: v for k, v in p.items() if k not in drop} for p in before
    ]


def test_deleted_photos_go_to_the_trash_and_come_back(w):
    """Corbeille, en même temps qu'une photo modifiée, un rangement et un ordre ; « Annuler » remet tout."""
    w.named()
    before, tree = w.view(PLAGE)["photos"], w.files()
    p1, p2, l1 = w.uids(PLAGE, "p1.jpg", "p2.jpg", "l1.jpg")
    rest = [u for u in w.uids(PLAGE) if u not in (p1, p2, l1)]
    saved = w.save(
        PLAGE,
        delete=[p1, p2],
        photos=[{"uid": l1, "place": "Royan"}, {"uid": rest[0], "off": True}],
        new=[{"key": "new-1", "name": "Dune"}],
        moves=[{"folder": "new-1", "uids": [l1]}],
        orders=[{"folder": w.id(PLAGE), "uids": rest[::-1]}],
    )
    assert (saved["photos"], saved["deleted"], saved["failed"]) == (2, 2, [])
    assert w.names(PLAGE) == [f"Plage - {i:03d}.jpg" for i in range(1, len(rest) + 1)]  # sans trou
    assert w.names(f"{PLAGE}/Dune") == ["l1.jpg"]
    trash = [p.name for p in (w.lib / ".galadriel" / "corbeille").rglob("p?.jpg")]
    assert sorted(trash) == ["p1.jpg", "p2.jpg"]
    w.undo(saved)
    assert w.files() == tree
    drop = ("size",)
    assert [{k: v for k, v in p.items() if k not in drop} for p in w.view(PLAGE)["photos"]] == [
        {k: v for k, v in p.items() if k not in drop} for p in before
    ]


def test_nothing_is_written_when_a_check_fails(w):
    n, tree = w.ops(), w.files()
    p1, p2 = w.uids(PLAGE, "p1.jpg", "p2.jpg")
    ok = {"uid": p1, "place": "Royan"}
    for body in (
        {"photos": [ok, {"uid": p2, "date": "1987-13"}]},
        {"photos": [ok], "new": [{"key": "new-1", "name": "a/b"}]},
        {"photos": [ok], "new": [{"key": "new-1", "name": "Dune"}, {"key": "new-2", "name": "dune"}]},
        {"photos": [ok], "moves": [{"folder": w.id(MONTAGNE), "uids": [p2]}]},  # hors du dossier ouvert
        {"photos": [ok], "moves": [{"folder": w.id(PLAGE), "uids": [p2]}]},  # déjà là
        {"photos": [ok], "orders": [{"folder": w.id(PLAGE), "uids": [p1, p2]}]},  # il en manque
        {"photos": [ok], "forget": ["0" * 16]},
        {"photos": [ok], "delete": ["0" * 16]},
        {"photos": [ok], "delete": [p1]},  # supprimée et modifiée
        {"delete": [p1], "orders": [{"folder": w.id(PLAGE), "uids": w.uids(PLAGE)}]},  # supprimée et rangée
    ):
        w.save(PLAGE, 422, **body)
        r = w.client.post(f"{URL}/preview", json={"folder": w.id(PLAGE), **body})
        assert r.status_code == 422 or r.json()["problems"], body
    assert w.ops() == n and w.files() == tree and w.photo(PLAGE, "p1.jpg")["place"] is None


def test_gps_is_refused_beside_a_sidecar(w):
    (w.lib / PLAGE / "p1.xmp").write_text("<x:xmpmeta xmlns:x='adobe:ns:meta/'/>", encoding="utf-8")
    r = w.save(PLAGE, 422, photos=[{"uid": u, "gps": [1, 1]} for u in w.uids(PLAGE, "p1.jpg", "p2.jpg")])
    assert "XMP annexe" in r["detail"] and "p1.jpg" in r["detail"] and "p2.jpg" not in r["detail"]


def test_a_step_that_fails_undoes_the_others(w, monkeypatch):
    w.named()
    ops = inst(w.world.app).ops
    p1 = w.uids(PLAGE, "p1.jpg")[0]
    tree, tags = w.files(), w.tags(PLAGE, "p1.jpg")
    run = ops.run

    def broken(req, user):
        if req.kind == "move_photos":
            raise OSError("disque plein")
        return run(req, user)

    monkeypatch.setattr(ops, "run", broken)
    r = w.save(
        PLAGE,
        422,
        photos=[{"uid": p1, "place": "Royan", "off": True}],
        forget=[p1],
        new=[{"key": "new-1", "name": "Dune"}],
        moves=[{"folder": "new-1", "uids": [p1]}],
    )
    assert "rien n'a été modifié" in r["detail"] and "disque plein" in r["detail"]
    p = w.photo(PLAGE, "p1.jpg")
    assert w.files() == tree and p["place"] is None and w.tags(PLAGE, "p1.jpg") == tags == {"Paul"}
    assert not p["detection"]["off"] and p["detection"]["names"] == ["Paul"]


# --- détection coupée -------------------------------------------------------------------------------------------------


def test_a_muted_photo_is_never_analyzed(w):
    p2, n1 = w.uids(PLAGE, "p2.jpg", "n1.jpg")
    w.save(PLAGE, photos=[{"uid": p2, "off": True}, {"uid": n1, "off": True}])
    job = w.world.analyze("Plage")
    assert job["off"] == 2 and not {"p2.jpg", "n1.jpg"} & set(FakeEngine.seen)
    assert w.photo(PLAGE, "p2.jpg")["detection"] == {"off": True, "own": True, "status": "new", "faces": 0, "names": []}
    assert w.client.get(f"/api/people/photos/{p2}").json()["status"] == "off"
    w.save(PLAGE, photos=[{"uid": p2, "off": False}])  # réactivée : à analyser
    assert w.photo(PLAGE, "p2.jpg")["detection"]["status"] == "new"
    w.world.analyze("Plage")
    assert "p2.jpg" in FakeEngine.seen and w.photo(PLAGE, "p2.jpg")["detection"]["faces"] == 1


def test_muting_keeps_the_names_and_hides_the_other_faces(w):
    w.named()
    folder = w.id(PLAGE)
    q = w.client.post(f"{URL}/names/preview", json={"folder": folder}).json()
    assert q["names"] == [{"name": "Paul", "photos": 3}] and len(q["uids"]) == 3
    saved = w.save(PLAGE, detection=[{"folder": folder, "off": True}])
    v = w.view(PLAGE)
    assert v["off"] and v["own"] and all(p["detection"]["off"] for p in v["photos"])
    assert w.photo(PLAGE, "p3.jpg")["detection"] | {"own": None} == {
        "off": True, "own": None, "status": "done", "faces": 1, "names": ["Paul"]
    }  # Luc, sans nom, a disparu  # fmt: skip
    assert w.tags(PLAGE, "p1.jpg") == {"Paul"}
    see = w.world.see()
    assert (see["loose"], see["lone"], see["excluded"]) == (0, 0, 0) and see["people"][0]["faces"] == 3
    look = w.client.get(f"/api/people/photos/{w.uids(PLAGE, 'p3.jpg')[0]}").json()
    assert look["status"] == "off" and [f["person"]["name"] for f in look["faces"]] == ["Paul"]

    w.undo(saved)
    see = w.world.see()
    assert (see["loose"], see["lone"]) == (1, 1) and not w.view(PLAGE)["off"]


def test_names_are_removed_on_demand_but_never_a_tag_set_by_hand(w):
    p2 = w.uids(PLAGE, "p2.jpg")[0]
    tag = {"name": "Paul", "category": TagCategory.PERSON.value}
    w.client.post("/api/library/tags/apply", json={"uids": [p2], "add": [tag]})  # à la main, avant
    w.world.analyze("Plage")  # ce tag propose déjà Paul pour tout le groupe
    w.world.act("attach", groups=[w.world.person("Paul")["groups"][0]["id"]], name="Paul")
    p1 = w.uids(PLAGE, "p1.jpg")[0]
    saved = w.save(PLAGE, photos=[{"uid": p1, "off": True}, {"uid": p2, "off": True}], forget=[p1, p2])
    assert w.tags(PLAGE, "p1.jpg") == set() and w.tags(PLAGE, "p2.jpg") == {"Paul"}
    assert w.photo(PLAGE, "p1.jpg")["detection"]["names"] == [] and w.tags(PLAGE, "p3.jpg") == {"Paul"}
    w.undo(saved)
    assert w.tags(PLAGE, "p1.jpg") == {"Paul"} and w.photo(PLAGE, "p1.jpg")["detection"]["names"] == ["Paul"]


def test_folders_follow_their_parent_and_photos_their_folder(w):
    top, sea = w.id("2001"), w.id(PLAGE)
    p1, p2 = w.uids(PLAGE, "p1.jpg", "p2.jpg")
    w.save("2001", detection=[{"folder": top, "off": True}, {"folder": sea, "off": False}])
    assert w.view("2001")["off"] and w.view(MONTAGNE)["off"] and not w.view(PLAGE)["off"]
    w.save(PLAGE, photos=[{"uid": p1, "off": True}])
    assert w.photo(PLAGE, "p1.jpg")["detection"]["own"] is True
    r = w.client.post("/api/people/analyze", json={"folder": top})  # depuis un parent
    assert r.status_code == 202
    w.people.wait()
    assert {"p1.jpg", "m1.jpg", "m2.jpg", "m3.jpg"}.isdisjoint(FakeEngine.seen) and "p2.jpg" in FakeEngine.seen
    w.save(PLAGE, detection=[{"folder": sea, "off": True}])  # comme son parent : plus de réglage propre
    v = w.view(PLAGE)
    assert v["off"] and v["own"] is None and all(p["detection"]["own"] is None for p in v["photos"])
    # une photo arrivée plus tard suit le dossier
    FakeEngine.shown["p9.jpg"] = [("paul", 99)]
    jpeg(w.lib / PLAGE / "p9.jpg", 99)
    i = inst(w.world.app)
    Scanner(i.db, i.paths.library, i.paths.thumbs).scan()
    w.world.analyze("Plage")
    assert "p9.jpg" not in FakeEngine.seen


def test_the_setting_follows_a_rename_and_an_index_rebuild(w):
    w.save(PLAGE, detection=[{"folder": w.id(PLAGE), "off": True}])
    w.save(MONTAGNE, photos=[{"uid": w.uids(MONTAGNE, "m1.jpg")[0], "off": True}])
    w.client.post("/api/library/ops", json={"kind": "rename_folder", "folder": w.id(PLAGE), "name": "Mer"})
    assert w.view("2001/Mer")["off"]
    i = inst(w.world.app)
    with i.db.session() as s:
        for p in s.scalars(select(Photo)).all():
            s.delete(p)
        for f in sorted(s.scalars(select(Folder)).all(), key=lambda f: -len(f.rel_path)):
            s.delete(f)
    Scanner(i.db, i.paths.library, i.paths.thumbs).scan()
    assert w.view("2001/Mer")["off"] and w.photo(MONTAGNE, "m1.jpg")["detection"]["own"] is True


def test_a_photo_moved_into_a_muted_folder_is_muted_and_undo_brings_it_back(w):
    w.named()
    w.save(PLAGE, new=[{"key": "new-1", "name": "Privé"}], detection=[])
    quiet = f"{PLAGE}/Privé"
    w.save(PLAGE, detection=[{"folder": w.id(quiet), "off": True}])
    p3 = w.uids(PLAGE, "p3.jpg")[0]
    saved = w.save(PLAGE, moves=[{"folder": w.id(quiet), "uids": [p3]}])
    d = w.photo(quiet, "p3.jpg")["detection"]
    assert d["off"] and d["own"] is None and d["faces"] == 1 and d["names"] == ["Paul"]
    w.undo(saved)
    assert not w.photo(PLAGE, "p3.jpg")["detection"]["off"] and w.names(quiet) == []
    w.world.analyze("Plage")  # Luc est retrouvé
    assert w.photo(PLAGE, "p3.jpg")["detection"]["faces"] == 2


def test_a_new_folder_can_be_muted_and_undone(w):
    l1 = w.uids(PLAGE, "l1.jpg")[0]
    tree = w.files()
    saved = w.save(
        PLAGE,
        new=[{"key": "new-1", "name": "Privé"}],
        moves=[{"folder": "new-1", "uids": [l1]}],
        detection=[{"folder": "new-1", "off": True}],
    )
    assert w.view(f"{PLAGE}/Privé")["off"] and w.photo(f"{PLAGE}/Privé", "l1.jpg")["detection"]["off"]
    w.undo(saved)
    assert w.files() == tree and not (w.lib / PLAGE / "Privé").exists()


def test_nothing_is_written_during_an_analysis(w, monkeypatch):
    """Des fichiers déplacés pendant qu'on les analyse seraient comptés illisibles."""
    p1 = w.uids(PLAGE, "p1.jpg")[0]
    monkeypatch.setattr(w.people.job, "running", True)
    r = w.client.post(URL, json={"folder": w.id(PLAGE), "photos": [{"uid": p1, "date": "2001"}]})
    assert r.status_code == 409 and "analyse" in r.json()["detail"]
    assert w.ops() == 0
    monkeypatch.setattr(w.people.job, "atelier", True)  # celle de l'atelier ne touche pas à la bibliothèque
    w.save(PLAGE, photos=[{"uid": p1, "date": "2001"}])
