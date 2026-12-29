"""Doublons (homelab#515) : empreintes calculées après le scan, et alerte de l'atelier. Le réseau est simulé."""

import os
import threading

import numpy as np
import pytest
from conftest import authed, inst, open_lot
from PIL import Image

from app.config import Settings
from app.duplicates import engine
from app.main import create_app
from app.people.engine import ModelError


class FakeEngine:
    """Empreinte = couleur moyenne centrée ; `calls` : images vraiment calculées."""

    calls: list[str] = []
    gate: threading.Event | None = None
    entered = threading.Event()

    def __init__(self, _models):
        pass

    def vector(self, path):
        if self.gate:
            self.entered.set()
            self.gate.wait(10)
        self.calls.append(path.name)
        v = np.asarray(Image.open(path).convert("RGB").resize((1, 1)), np.float32).ravel() - 128
        return v / np.linalg.norm(v)


RED, GREEN, BLUE = (220, 20, 20), (20, 220, 20), (20, 20, 220)


def photo(path, color, **save):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (400, 300), color).save(path, "JPEG", **save)


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setattr(engine, "load", FakeEngine)
    monkeypatch.setattr(FakeEngine, "calls", [])
    monkeypatch.setattr(FakeEngine, "gate", None)
    monkeypatch.setattr(FakeEngine, "entered", threading.Event())
    return FakeEngine


@pytest.fixture
def world(settings, fake):
    app = create_app(settings)
    i = inst(app)
    i.inbox.stable_seconds = 0
    photo(i.paths.library / "2001/Noël/rouge.jpg", RED)
    photo(i.paths.library / "2001/Noël/vert.jpg", GREEN)
    return i, authed(app)


def scan(i, client):
    assert client.post("/api/library/scan").status_code < 300
    i.scan_job.wait(30)
    i.duplicates.wait()


def arrive(i, client, **colors):
    for name, color in colors.items():
        photo(i.paths.inbox / "lot" / f"{name}.jpg", color, quality=60)
    job = open_lot(client, client.get("/api/atelier/inbox").json()[0]["id"])
    i.duplicates.wait()
    lot = client.get(f"/api/atelier/lots/{job['atelier_lot']}").json()
    return {p["name"].split(".")[0]: p["id"] for p in lot["photos"]}


def test_atelier_warns_of_a_photo_already_in_the_library(world):
    i, client = world
    scan(i, client)
    ids = arrive(i, client, a=RED, b=BLUE)
    r = client.get("/api/duplicates/atelier").json()
    assert r["job"]["started"] and not r["job"]["running"] and not r["job"]["error"]
    assert list(r["matches"]) == [ids["a"]]
    [twin] = r["matches"][ids["a"]]
    assert twin["rel"] == "2001/Noël/rouge.jpg" and twin["score"] > 0.95
    # mise de côté : plus rien à signaler
    assert client.patch(f"/api/atelier/photos/{ids['a']}", json={"state": "discarded"}).status_code == 200
    assert client.get("/api/duplicates/atelier").json()["matches"] == {}


def test_nothing_is_computed_before_a_scan(world, fake):
    i, client = world
    arrive(i, client, a=RED)
    assert client.get("/api/duplicates/atelier").json() == {
        "job": client.get("/api/duplicates/job").json(),
        "matches": {},
    }
    assert not client.get("/api/duplicates/job").json()["started"]
    assert not fake.calls and not i.paths.duplicates.exists()
    scan(i, client)  # le premier scan voit aussi les photos déjà dans l'atelier
    assert len(client.get("/api/duplicates/atelier").json()["matches"]) == 1


def test_prints_are_computed_once(world, fake):
    i, client = world
    scan(i, client)
    assert sorted(fake.calls) == ["rouge.jpg", "vert.jpg"]
    fake.calls.clear()
    lib = i.paths.library
    (lib / "2001/Noël/rouge.jpg").rename(lib / "2001/Noël/cadeaux.jpg")
    with (lib / "2001/Noël/vert.jpg").open("r+b") as f:  # métadonnées ajoutées : même image
        data = f.read()
        f.seek(0)
        f.write(data[:2] + b"\xff\xfe\x00\x06test" + data[2:])
    photo(lib / "2002/Été/bleu.jpg", BLUE)
    scan(i, client)
    assert fake.calls == ["bleu.jpg"]
    ids = arrive(i, client, a=RED)
    assert client.get("/api/duplicates/atelier").json()["matches"][ids["a"]][0]["rel"] == "2001/Noël/cadeaux.jpg"
    # retirée de la bibliothèque : plus d'alerte
    os.unlink(lib / "2001/Noël/cadeaux.jpg")
    scan(i, client)
    assert client.get("/api/duplicates/atelier").json()["matches"] == {}


def test_stopped_then_resumed(world, fake):
    i, client = world
    fake.gate = threading.Event()
    assert client.post("/api/library/scan").status_code < 300
    i.scan_job.wait(30)
    # le scan est fini, verrou rendu, pendant que les empreintes se calculent
    assert i.write_lock.acquire(timeout=5)
    i.write_lock.release()
    assert fake.entered.wait(10)
    assert client.post("/api/duplicates/stop").json()["stopped"]
    fake.gate.set()
    i.duplicates.wait()
    assert len(fake.calls) == 1
    i.duplicates.resume()
    i.duplicates.wait()
    assert sorted(fake.calls) == ["rouge.jpg", "vert.jpg"]


def test_unreadable_photo_and_missing_model(world, fake, monkeypatch):
    i, client = world
    (i.paths.library / "2001/Noël/casse.jpg").write_bytes(b"\xff\xd8rien")
    scan(i, client)
    job = client.get("/api/duplicates/job").json()
    assert job["phase"] == "done" and len(fake.calls) == 2

    def absent(_models):
        raise ModelError("modèle introuvable")

    monkeypatch.setattr(engine, "load", absent)
    photo(i.paths.library / "2002/Été/bleu.jpg", BLUE)
    scan(i, client)
    job = client.get("/api/duplicates/job").json()
    assert job["phase"] == "error" and "introuvable" in job["error"]
    monkeypatch.setattr(engine, "load", FakeEngine)
    scan(i, client)
    assert client.get("/api/duplicates/job").json()["error"] is None and "bleu.jpg" in fake.calls


def test_server_has_no_duplicates(tmp_path, fake):
    app = create_app(Settings(data=tmp_path / "d", role="viewer", totp_key="ab" * 32))
    paths = {r.path for r in app.routes if hasattr(r, "path")}
    assert not any("duplicates" in p for p in paths)


def test_flat_image_has_no_print(tmp_path):
    e = object.__new__(engine.Engine)  # sans le réseau : une image unie s'arrête avant lui
    photo(tmp_path / "ciel.jpg", BLUE)
    assert e.vector(tmp_path / "ciel.jpg") is None


def pairs(client, **q):
    r = client.get("/api/duplicates/pairs", params=q)
    assert r.status_code == 200, r.text
    return r.json()


def names(r):
    return [{p["rel"].split("/")[-1] for p in pair["photos"]} for pair in r["pairs"]]


def test_pairs_of_the_library(world):
    i, client = world
    assert pairs(client)["pairs"] == [] and not i.paths.duplicates.exists()
    lib = i.paths.library
    (lib / "2002").mkdir()
    (lib / "2002/copie.jpg").write_bytes((lib / "2001/Noël/rouge.jpg").read_bytes())
    photo(lib / "2002/proche.jpg", (200, 40, 30))
    scan(i, client)
    r = pairs(client)
    assert r["total"] == 3 and names(r)[0] == {"rouge.jpg", "copie.jpg"}
    assert [p["same"] for p in r["pairs"]] == [True, False, False]
    assert {"width", "height", "size", "tags", "favorite"} <= set(r["pairs"][0]["photos"][0])
    assert pairs(client, limit=1)["total"] == 3 and len(pairs(client, limit=1)["pairs"]) == 1


def test_pairs_above_the_chosen_score(world):
    i, client = world
    lib = i.paths.library
    (lib / "2002").mkdir()
    (lib / "2002/copie.jpg").write_bytes((lib / "2001/Noël/rouge.jpg").read_bytes())
    photo(lib / "2002/proche.jpg", (200, 110, 60))
    scan(i, client)
    scores = [p["score"] for p in pairs(client)["pairs"]]
    assert len(scores) == 3 and scores[1] < 0.95
    r = pairs(client, min_score=0.95)
    assert r["total"] == 1 and names(r) == [{"rouge.jpg", "copie.jpg"}]
    assert client.get("/api/duplicates/pairs", params={"min_score": 2}).status_code == 422


def test_refused_pair_never_comes_back(world):
    i, client = world
    lib = i.paths.library
    photo(lib / "2002/proche.jpg", (200, 40, 30))
    scan(i, client)
    [pair] = pairs(client)["pairs"]
    uids = [p["uid"] for p in pair["photos"]]
    assert client.post("/api/duplicates/refuse", json={"uids": uids}).status_code == 200
    assert pairs(client)["total"] == 0
    # renommée, et empreintes recalculées depuis rien : la réponse tient
    (lib / "2002/proche.jpg").rename(lib / "2002/autre.jpg")
    i.duplicates.store.path.unlink()
    scan(i, client)
    assert pairs(client)["total"] == 0
    # annulée
    uids = [
        p["uid"] for p in client.get("/api/library/photos").json()["items"] if p["name"] in ("autre.jpg", "rouge.jpg")
    ]
    assert client.post("/api/duplicates/refuse", json={"uids": uids, "refused": False}).status_code == 200
    assert pairs(client)["total"] == 1
    assert client.post("/api/duplicates/refuse", json={"uids": [uids[0], "0" * 16]}).status_code == 404


def test_deleted_then_restored(world):
    i, client = world
    photo(i.paths.library / "2002/proche.jpg", (200, 40, 30))
    scan(i, client)
    [pair] = pairs(client)["pairs"]
    gone = pair["photos"][0]
    op = client.post("/api/library/ops", json={"kind": "delete_photos", "uids": [gone["uid"]]})
    assert op.status_code == 200, op.text
    assert not (i.paths.library / gone["rel"]).exists()
    assert pairs(client)["total"] == 0
    i.duplicates.wait()
    assert client.post(f"/api/library/ops/{op.json()['id']}/undo").status_code == 200
    i.duplicates.wait()
    assert (i.paths.library / gone["rel"]).exists() and pairs(client)["total"] == 1


def test_pairs_by_blocks(monkeypatch):
    """Plusieurs blocs : mêmes paires que la comparaison entière, chacune une fois."""
    from app.duplicates import service

    v = np.random.default_rng(1).normal(size=(2500, 8)).astype(np.float32)
    v /= np.linalg.norm(v, axis=1, keepdims=True)
    monkeypatch.setattr(service, "THRESHOLD", 0.95)
    found = service._similar(v)
    a, b = np.nonzero(np.triu(v @ v.T >= 0.95, 1))
    assert len(a) > 100 and {(x, y) for _, x, y in found} == set(zip(a.tolist(), b.tolist(), strict=True))
    assert [s for s, _, _ in found] == sorted((s for s, _, _ in found), reverse=True)
    monkeypatch.setattr(service, "MAX_PAIRS", 10)
    assert service._similar(v) == found[:10]
    assert service._similar(np.zeros((0, 0), np.float32)) == []
