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
