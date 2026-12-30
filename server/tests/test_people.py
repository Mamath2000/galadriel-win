"""Identification des personnes : analyse d'un dossier, groupes, rattachements, noms écrits dans les photos, annulation
et copie pour le serveur. La reconnaissance elle-même est simulée : chaque photo de test a ses visages annoncés."""

import sqlite3
import threading
import time

import cv2
import numpy as np
import pytest
from conftest import authed, inst
from PIL import Image, ImageOps
from sqlalchemy import select

from app.atelier.files import PhotoFile
from app.db.models import LibraryOp, Photo
from app.images import rotate_image
from app.library import Scanner
from app.library.exiftool import run_once
from app.library.ops import Request
from app.main import create_app
from app.metadata import exiftool_available
from app.people import cluster, engine
from app.people.atelier import placed
from app.people.engine import Found
from app.people.service import Job, People
from app.people.store import Backup, Store

needs_exiftool = pytest.mark.skipif(not exiftool_available(), reason="exiftool absent")

DIM = 128
WHO = {"paul": 0, "luc": 1, "nora": 2, "jeanne": 3, "paul-enfant": 4}


def vector(who: str, seed: int, spread: float = 0.6) -> np.ndarray:
    """Empreinte d'une personne : sa direction propre, plus un écart propre à la photo (ressemblance vers 0,7)."""
    v = np.random.default_rng(seed).normal(size=DIM).astype(np.float32)
    v[: len(WHO)] = 0
    v *= spread / np.linalg.norm(v)
    v[WHO[who]] = 1
    return v / np.linalg.norm(v)


class FakeEngine:
    """Rend les visages annoncés pour chaque fichier (`shown`), et compte les photos analysées."""

    shown: dict[str, list[tuple[str, int]]] = {}
    seen: list[str] = []

    def __init__(self, _models):
        pass

    def faces(self, path, rotate=0):
        self.seen.append(path.name)
        if path.name not in self.shown:
            raise OSError("illisible")
        return [
            Found((0.1 + 0.3 * i, 0.2, 0.2, 0.3), 0.9, vector(who, seed), b"\xff\xd8vignette")
            for i, (who, seed) in enumerate(self.shown[path.name])
        ]


def jpeg(path, n: int):
    path.parent.mkdir(parents=True, exist_ok=True)
    noise = np.random.default_rng(n).integers(0, 255, (48, 64, 3), np.uint8)
    Image.fromarray(noise).save(path, "JPEG")


@pytest.fixture
def world(paths, settings, monkeypatch):
    """Deux dossiers. « Plage » : Paul (4 photos, une avec Luc), Luc (3), Nora (seule sur 1)."""
    monkeypatch.setattr(engine, "load", FakeEngine)
    monkeypatch.setattr(FakeEngine, "seen", [])
    shown = {
        "p1.jpg": [("paul", 1)],
        "p2.jpg": [("paul", 2)],
        "p3.jpg": [("paul", 3), ("luc", 4)],
        "l1.jpg": [("luc", 5)],
        "l2.jpg": [("luc", 6)],
        "n1.jpg": [("nora", 7)],
        "rien.jpg": [],
        "m1.jpg": [("paul", 11)],
        "m2.jpg": [("paul", 12)],
        "m3.jpg": [("luc", 13)],
    }
    monkeypatch.setattr(FakeEngine, "shown", shown)
    for i, name in enumerate(shown):
        jpeg(paths.library / "2001" / ("Montagne" if name[0] == "m" else "Plage") / name, i)
    app = create_app(settings)
    Scanner(inst(app).db, paths.library, paths.thumbs).scan()
    return World(app, paths)


class World:
    def __init__(self, app, paths):
        self.app, self.paths = app, paths
        self.client = authed(app)
        self.people: People = inst(app).people
        self.folders = {f["name"]: f["id"] for f in self.client.get("/api/library/folders").json()}

    def analyze(self, folder: str):
        r = self.client.post("/api/people/analyze", json={"folder": self.folders[folder]})
        assert r.status_code == 202, r.text
        self.people.wait()
        job = self.see()["job"]
        assert not job["running"] and job["phase"] == "done", job
        return job

    def see(self) -> dict:
        r = self.client.get("/api/people")
        assert r.status_code == 200, r.text
        return r.json()

    def act(self, kind: str, **body) -> dict:
        r = self.client.post("/api/people/actions", json={"kind": kind, **body})
        assert r.status_code == 200, r.text
        self.people.wait()
        return r.json()

    def undo(self) -> dict:
        r = self.client.post("/api/people/undo")
        assert r.status_code == 200, r.text
        self.people.wait()
        return r.json()

    def loose(self, lone=False) -> list[dict]:
        return self.client.get(f"/api/people/groups?lone={str(lone).lower()}").json()

    def person(self, name: str) -> dict:
        pid = next(p["id"] for p in self.see()["people"] if p["name"] == name)
        return self.client.get(f"/api/people/persons/{pid}").json()

    def group_of(self, photo: str) -> dict:
        """Le groupe (sans personne) du premier visage de cette photo."""
        return next(g for g in self.loose() + self.loose(True) for f in g["faces"] if f["uid"] == self.uid(photo))

    def uid(self, name: str) -> str:
        with inst(self.app).db.session() as s:
            return s.scalar(select(Photo.uid).where(Photo.rel_path.like(f"%/{name}")))

    def names(self, name: str) -> set[str]:
        """Personnes taguées sur une photo, relues dans le fichier."""
        path = next(self.paths.library.rglob(name))
        out = run_once(["-s3", "-sep", "\n", "-XMP-lr:HierarchicalSubject", str(path)])
        return {t.split("|")[1] for t in out.decode().splitlines() if t.startswith("Personnes|")}


# --- regroupement ---


def test_merge_never_joins_faces_of_a_photo_nor_separated_groups():
    v = np.array([vector("paul", i, 0.3) for i in range(4)])
    ones = np.ones(4)
    assert cluster.merge(v, ones, [[0], [1], [2], [3]]) == [0, 0, 0, 0]
    label = cluster.merge(v, ones, [[0], [0], [2], [3]])
    assert label[0] != label[1] and len(set(label)) == 2
    # l'interdiction vaut aussi pour les groupes qui se forment ensuite
    label = cluster.merge(v, ones, [[0], [1], [2], [3]], apart=[(0, 1)])
    assert label[0] != label[1] and len(set(label)) == 2


def test_merge_is_the_plain_average_linkage():
    """Le calcul accéléré donne les mêmes groupes que la définition, fusion par fusion."""
    who = list(WHO)
    v = np.array([vector(who[i % 5], i, 1.0) for i in range(60)])
    photos = [[i // 2] for i in range(60)]
    label = cluster.merge(v, np.ones(60), photos)
    groups = [[i] for i in range(60)]
    while True:
        best = (cluster.THRESHOLD, None)
        for a in range(len(groups)):
            for b in range(a):
                if {p for i in groups[a] for p in photos[i]} & {p for i in groups[b] for p in photos[i]}:
                    continue
                s = float(np.mean([[v[i] @ v[j] for j in groups[b]] for i in groups[a]]))
                if s > best[0]:
                    best = (s, (a, b))
        if best[1] is None:
            break
        a, b = best[1]
        groups[b] += groups.pop(a)
    assert {frozenset(g) for g in groups} == {frozenset(np.flatnonzero(np.array(label) == k)) for k in set(label)}


def test_halves_separate_two_people():
    who = ["paul", "luc", "paul", "luc", "luc", "paul", "paul"]
    side = cluster.halves(np.array([vector(w, i) for i, w in enumerate(who)]))
    assert [bool(s) for s in side] == [w == "luc" for w in who]
    assert not cluster.halves(np.array([vector("paul", 1)])).any()


# --- empreinte de l'image ---


@needs_exiftool
def test_fingerprint_ignores_metadata_and_follows_the_pixels(tmp_path):
    a, b = tmp_path / "a.jpg", tmp_path / "b.jpg"
    jpeg(a, 1)
    jpeg(b, 2)
    before = engine.fingerprint(a)
    assert before != engine.fingerprint(b)
    run_once(["-overwrite_original", "-XMP-dc:Subject=Paul", "-IPTC:Keywords=Paul", str(a)])
    assert engine.fingerprint(a) == before
    run_once(["-overwrite_original", "-n", "-EXIF:Orientation=6", str(a)])
    assert engine.fingerprint(a) == (before[0], 6)
    png = tmp_path / "c.png"
    Image.open(b).save(png)
    before = engine.fingerprint(png)
    run_once(["-overwrite_original", "-XMP-dc:Subject=Paul", str(png)])
    assert engine.fingerprint(png) == before


def test_recrop_uses_the_orientation_of_the_analysis(tmp_path):
    """Photo tournée depuis l'analyse : le cadre vaut pour l'ancienne orientation."""
    path = tmp_path / "a.jpg"
    img = np.zeros((400, 600, 3), np.uint8)
    img[50:150, 100:200] = (255, 0, 0)
    exif = Image.Exif()
    exif[0x0112] = 6
    Image.fromarray(img).save(path, "JPEG", exif=exif, quality=95)
    crop = engine.recrop(path, (100 / 600, 50 / 400, 100 / 600, 100 / 400), 1)
    out = tmp_path / "crop.jpg"
    out.write_bytes(crop)
    r, g, _ = Image.open(out).getpixel((80, 80))
    assert r > 200 and g < 60


# --- analyse d'un dossier ---


def test_folder_analysis_groups_faces_and_changes_no_photo(world):
    before = {p: p.read_bytes() for p in world.paths.library.rglob("*.jpg")}
    assert world.see()["analyzed"] == 0 and not world.paths.people.exists()
    job = world.analyze("Plage")
    assert (job["total"], job["faces"], job["skipped"], job["failed"]) == (7, 7, 0, 0)
    seen = world.see()
    assert (seen["loose"], seen["lone"], seen["excluded"], seen["people"]) == (2, 1, 0, [])
    sizes = sorted(len(g["faces"]) for g in world.loose())
    assert sizes == [3, 3]
    assert world.loose(lone=True)[0]["faces"][0]["uid"] == world.uid("n1.jpg")
    face = world.loose()[0]["faces"][0]["id"]
    r = world.client.get(f"/api/people/faces/{face}/image")
    assert r.status_code == 200 and r.headers["vary"] == "Cookie"
    assert {p: p.read_bytes() for p in world.paths.library.rglob("*.jpg")} == before


def test_a_photo_is_analyzed_once_and_an_unreadable_one_is_reported(world):
    del FakeEngine.shown["rien.jpg"]
    assert world.analyze("Plage")["failed"] == 1
    n = len(FakeEngine.seen)
    job = world.analyze("Plage")
    assert job["skipped"] == 6 and FakeEngine.seen[n:] == ["rien.jpg"]


@pytest.mark.parametrize("name", ["galadriel-people", "galadriel-names"])
def test_a_thread_about_to_start_can_be_waited_for(world, monkeypatch, name):
    """Attendre (ou fermer) pendant que l'analyse ou l'écriture des noms démarre : pas de fil joint avant son départ."""
    people, starting, real = world.people, threading.Event(), threading.Thread.start

    def slow(thread):
        if thread.name == name:
            starting.set()
            time.sleep(0.3)
        real(thread)

    monkeypatch.setattr(threading.Thread, "start", slow)
    launch = {
        "galadriel-people": lambda: people._start(Job(label="essai"), lambda job: None),
        "galadriel-names": lambda: people._kick("essai"),
    }[name]
    caller = threading.Thread(target=launch)
    caller.start()
    assert starting.wait(10)
    people.wait(10)
    caller.join(10)
    assert not people.job.running and people._writer() is None


def test_missing_folder_and_empty_requests_are_refused(world):
    post = world.client.post
    assert post("/api/people/analyze", json={"folder": 9999}).status_code == 404
    assert post("/api/people/analyze", json={}).status_code == 422
    assert post("/api/people/analyze", json={"uids": ["x"]}).status_code == 404
    assert post("/api/people/actions", json={"kind": "attach", "groups": [1]}).status_code == 422
    assert post("/api/people/actions", json={"kind": "detach"}).status_code == 422
    assert post("/api/people/undo").status_code == 422
    assert world.client.get("/api/people/persons/1").status_code == 404


# --- nommer ---


@needs_exiftool
def test_a_confirmed_name_is_written_and_undone(world):
    world.analyze("Plage")
    done = world.act("attach", groups=[world.group_of("p1.jpg")["id"]], name="Paul")
    assert "Paul" in done["summary"]
    assert [world.names(n) for n in ("p1.jpg", "p2.jpg", "p3.jpg", "l1.jpg")] == [{"Paul"}] * 3 + [set()]
    seen = world.see()
    assert [(p["name"], p["groups"], p["faces"], p["to_confirm"]) for p in seen["people"]] == [("Paul", 1, 3, 0)]
    assert seen["names"] == {"pending": 0, "writing": False, "error": None, "failed": 0}
    with inst(world.app).db.session() as s:  # inscrit à l'historique de la bibliothèque
        assert s.scalar(select(LibraryOp.summary)) == "Personnes : Paul ajouté sur 3 photos"
    world.undo()
    assert world.names("p1.jpg") == set() and world.see()["people"] == [] and world.see()["undo"] is None
    # les photos taguées ne sont pas analysées de nouveau
    n = len(FakeEngine.seen)
    world.analyze("Plage")
    assert len(FakeEngine.seen) == n


@needs_exiftool
def test_naming_one_folder_proposes_the_name_in_the_next_without_writing_it(world):
    world.analyze("Plage")
    first = world.group_of("p1.jpg")["id"]
    world.act("attach", groups=[first], name="Paul")
    world.analyze("Montagne")
    paul = world.person("Paul")
    assert [(g["state"], len(g["faces"])) for g in paul["groups"]] == [("auto", 2), ("confirmed", 3)]
    assert world.names("m1.jpg") == set()
    done = world.act("attach", groups=[paul["groups"][0]["id"]], person=paul["id"])
    assert f"réuni au groupe {first}" in done["summary"]
    assert [len(g["faces"]) for g in world.person("Paul")["groups"]] == [5]
    assert world.names("m1.jpg") == {"Paul"}


@needs_exiftool
def test_review_gathers_what_waits_in_a_folder(world):
    def review(folder=None):
        r = world.client.get("/api/people/review", params={} if folder is None else {"folder": folder})
        assert r.status_code == 200, r.text
        return r.json()

    assert review() == []  # rien d'analysé
    world.analyze("Plage")
    world.act("attach", groups=[world.group_of("p1.jpg")["id"]], name="Paul")
    world.analyze("Montagne")
    paul = world.person("Paul")
    luc, nora = world.group_of("l1.jpg"), world.group_of("n1.jpg")
    auto = next(g for g in paul["groups"] if g["state"] == "auto")
    # Paul à confirmer, à la montagne ; Luc sur les deux ; Nora, isolée, à la plage ; jamais le groupe confirmé
    assert {g["id"] for g in review()} == {auto["id"], luc["id"], nora["id"]}
    assert {g["id"] for g in review(world.folders["Plage"])} == {luc["id"], nora["id"]}
    there = {g["id"]: g for g in review(world.folders["Montagne"])}
    assert set(there) == {auto["id"], luc["id"]}
    assert there[auto["id"]]["person"] == {"id": paul["id"], "name": "Paul"} and there[luc["id"]]["person"] is None
    # groupe entier, le visage du dossier d'abord
    assert len(there[luc["id"]]["faces"]) == len(luc["faces"])
    assert there[luc["id"]]["faces"][0]["uid"] == world.uid("m3.jpg")
    assert world.client.get("/api/people/review?folder=99999").status_code == 404
    world.act("attach", groups=[auto["id"]], person=paul["id"])
    assert {g["id"] for g in review(world.folders["Montagne"])} == {luc["id"]}


@needs_exiftool
def test_a_removed_group_is_never_proposed_again(world):
    world.analyze("Plage")
    world.act("attach", groups=[world.group_of("p1.jpg")["id"]], name="Paul")
    world.analyze("Montagne")
    wrong = world.person("Paul")["groups"][0]["id"]
    world.act("detach", groups=[wrong])
    assert world.group_of("m1.jpg")["id"] == wrong and world.group_of("m1.jpg")["guess"] is None
    world.analyze("Montagne")
    world.analyze("Plage")
    assert len(world.person("Paul")["groups"]) == 1
    # même si la personne n'a plus aucun groupe entre-temps
    world.act("detach", groups=[world.person("Paul")["groups"][0]["id"]])
    assert world.see()["people"] == [] and world.names("p1.jpg") == set()


@needs_exiftool
def test_faces_of_a_wrong_person_are_taken_out_and_stay_apart(world):
    """Un groupe confirmé qui mélange Paul et Luc : la coupure proposée les sépare, et rien ne les réunit ensuite."""
    world.analyze("Plage")
    luc, paul = world.group_of("l1.jpg"), world.group_of("p1.jpg")
    picked = [f["id"] for f in luc["faces"] if f["uid"] != world.uid("p3.jpg")]
    world.act("attach", faces=[*[f["id"] for f in world.loose(True)[0]["faces"]], *picked[:1]], name="Nora")
    nora = world.person("Nora")["groups"]
    assert [len(g["faces"]) for g in nora] == [2]
    cut = world.client.get(f"/api/people/groups/{nora[0]['id']}/cut").json()["faces"]
    assert len(cut) == 1
    assert world.names("l1.jpg") | world.names("l2.jpg") == {"Nora"}
    world.act("split", faces=picked[:1])
    assert world.names("l1.jpg") | world.names("l2.jpg") == set() and world.names("n1.jpg") == {"Nora"}
    world.act("attach", groups=[paul["id"]], name="Paul")
    world.analyze("Montagne")
    apart = next(g for g in world.loose(True) + world.loose() if picked[0] in [f["id"] for f in g["faces"]])
    assert luc["id"] != apart["id"]  # séparé de son groupe d'origine par l'utilisateur : il n'y retourne pas


@needs_exiftool
def test_a_hand_made_tag_is_kept_and_teaches_the_name(world):
    client = world.client
    for name in ("p1.jpg", "p3.jpg"):
        body = {"uids": [world.uid(name)], "add": [{"name": "Paul", "category": "person"}]}
        assert client.post("/api/library/tags/apply", json=body).status_code == 200
    world.analyze("Plage")
    paul = world.person("Paul")  # d'après p1 : un seul visage, une seule personne
    assert [(g["state"], len(g["faces"])) for g in paul["groups"]] == [("auto", 3)]
    world.act("attach", groups=[paul["groups"][0]["id"]], person=paul["id"])
    assert world.names("p2.jpg") == {"Paul"}
    world.act("detach", groups=[paul["groups"][0]["id"]])
    assert [world.names(n) for n in ("p1.jpg", "p2.jpg", "p3.jpg")] == [{"Paul"}, set(), {"Paul"}]
    assert world.see()["people"] == []  # refusé : le tag ne le propose plus


@needs_exiftool
def test_a_name_undone_in_the_history_is_not_written_again(world):
    world.analyze("Plage")
    world.act("attach", groups=[world.group_of("p1.jpg")["id"]], name="Paul")
    op = world.client.get("/api/library/ops").json()[0]["id"]
    assert world.client.post(f"/api/library/ops/{op}/undo").status_code == 200
    world.act("attach", groups=[world.group_of("l1.jpg")["id"]], name="Luc")
    assert world.names("p1.jpg") == set() and world.names("l1.jpg") == {"Luc"}


@needs_exiftool
def test_rename_corrects_the_photos_and_joins_a_known_name(world):
    world.analyze("Plage")
    world.act("attach", groups=[world.group_of("p1.jpg")["id"]], name="Pual")
    pid = world.person("Pual")["id"]
    paul = world.act("rename", person=pid, name="Paul")["person"]
    assert world.client.get(f"/api/people/persons/{pid}").status_code == 404 and paul == world.person("Paul")["id"]
    assert world.names("p1.jpg") == {"Paul"}
    world.act("rename", person=world.person("Paul")["id"], name="PAUL")
    assert world.names("p1.jpg") == {"PAUL"}
    world.act("attach", groups=[world.group_of("l1.jpg")["id"]], name="Luc")
    world.act("rename", person=world.person("Luc")["id"], name="Paul")
    assert [p["name"] for p in world.see()["people"]] == ["PAUL"]
    assert world.names("l1.jpg") == {"PAUL"} and world.names("p3.jpg") == {"PAUL"}
    r = world.client.post(
        "/api/people/actions", json={"kind": "rename", "person": world.person("PAUL")["id"], "name": "a|b"}
    )
    assert r.status_code == 422


@needs_exiftool
def test_excluded_faces_are_forgotten_until_taken_back(world):
    world.analyze("Plage")
    face = world.loose(True)[0]["faces"][0]["id"]
    world.act("exclude", faces=[face])
    world.act("exclude", groups=[world.group_of("l1.jpg")["id"]])
    seen = world.see()
    assert (seen["loose"], seen["lone"], seen["excluded"]) == (1, 0, 4)
    world.analyze("Montagne")
    assert world.see()["excluded"] == 4
    assert [f["id"] for f in world.client.get("/api/people/excluded").json()][-1] != 0
    world.act("restore", faces=[face])
    assert world.see()["excluded"] == 3 and world.group_of("n1.jpg")["faces"][0]["id"] == face
    world.undo()
    assert world.see()["excluded"] == 4


def test_undo_restores_every_table(world):
    """Une suite d'actions puis autant d'annulations : la base des visages revient exactement au même état."""
    world.analyze("Plage")
    people = world.people
    people._kick = lambda user: None  # sans écrire dans les photos

    def dump():
        with people.store.tx() as c:
            return {
                t: [tuple(r) for r in c.execute(f"SELECT * FROM {t} ORDER BY 1, 2")]
                for t in ("person", "grp", "face", "refusal", "apart")
            }

    states = [dump()]
    paul, luc = world.group_of("p1.jpg"), world.group_of("l1.jpg")
    lone = world.loose(True)[0]["faces"][0]["id"]
    steps = [
        ("attach", {"groups": [paul["id"]], "name": "Paul"}),
        ("split", {"faces": [paul["faces"][0]["id"]]}),
        ("attach", {"faces": [lone, luc["faces"][0]["id"]], "name": "Nora"}),
        ("detach", {"groups": [paul["id"]]}),
        ("exclude", {"faces": [luc["faces"][1]["id"]]}),
        ("attach", {"groups": [paul["id"]], "name": "Nora"}),
    ]
    for kind, body in steps:
        world.act(kind, **body)
        states.append(dump())
    assert all(a != b for a, b in zip(states, states[1:], strict=False))
    for state in reversed(states[:-1]):
        world.undo()
        assert dump() == state


# --- photos déplacées, index refait ---


@needs_exiftool
def test_faces_follow_moved_reordered_and_reindexed_photos(world):
    world.analyze("Plage")
    world.act("attach", groups=[world.group_of("p1.jpg")["id"]], name="Paul")
    app, ops = world.app, inst(world.app).ops

    def shown() -> set[str]:
        with inst(app).db.session() as s:
            uids = [f["uid"] for g in world.person("Paul")["groups"] for f in g["faces"]]
            return {p.rel_path.rsplit("/", 1)[-1] for p in s.scalars(select(Photo).where(Photo.uid.in_(uids)))}

    before = {p.name: p.read_bytes() for p in world.paths.library.rglob("*.jpg")}
    ops.run(Request("rename_folder", folder=world.folders["Plage"], name="Mer"), None)
    assert shown() == {"p1.jpg", "p2.jpg", "p3.jpg"}
    # deux photos échangent leur nom hors de Galadriel : chacune garde ses visages
    mer = next(p for p in world.paths.library.rglob("p1.jpg")).parent
    (mer / "p1.jpg").rename(mer / "x")
    (mer / "n1.jpg").rename(mer / "p1.jpg")
    (mer / "x").rename(mer / "n1.jpg")
    Scanner(inst(app).db, world.paths.library, world.paths.thumbs).scan()
    with inst(app).db.session() as s:  # index reconstruit : autres identifiants
        for p in s.scalars(select(Photo)).all():
            s.delete(p)
    Scanner(inst(app).db, world.paths.library, world.paths.thumbs).scan()
    n = len(FakeEngine.seen)
    world.folders = {f["name"]: f["id"] for f in world.client.get("/api/library/folders").json()}
    world.analyze("Mer")
    assert len(FakeEngine.seen) == n
    faces = {f["uid"] for g in world.person("Paul")["groups"] for f in g["faces"]}
    assert world.uid("n1.jpg") in faces and world.uid("p1.jpg") not in faces
    assert (mer / "n1.jpg").read_bytes() == before["p1.jpg"]


def test_an_edited_photo_keeps_the_names_of_its_faces(world):
    """Image modifiée hors de Galadriel : analysée de nouveau, un visage reconnu garde son groupe."""
    world.analyze("Plage")
    group = world.group_of("p1.jpg")
    path = next(world.paths.library.rglob("p1.jpg"))
    jpeg(path, 99)
    FakeEngine.shown["p1.jpg"] = [("nora", 8), ("paul", 1)]
    Scanner(inst(world.app).db, world.paths.library, world.paths.thumbs).scan()
    assert world.analyze("Plage")["faces"] == 2
    after = next(g for g in world.loose() if g["id"] == group["id"])
    assert {f["id"] for f in after["faces"]} == {f["id"] for f in group["faces"]}


# --- une photo dans la visionneuse ---


def see_photo(world, name: str) -> dict:
    r = world.client.get(f"/api/people/photos/{world.uid(name)}")
    assert r.status_code == 200, r.text
    return r.json()


def identify(world, name: str) -> dict:
    r = world.client.post("/api/people/analyze", json={"uids": [world.uid(name)]})
    assert r.status_code == 202, r.text
    world.people.wait()
    return see_photo(world, name)


def test_a_photo_shows_its_faces_once_identified(world):
    assert see_photo(world, "p3.jpg")["status"] == "new" and not FakeEngine.seen  # la regarder ne lance rien
    look = identify(world, "p3.jpg")
    assert look["status"] == "done" and FakeEngine.seen == ["p3.jpg"]
    assert [f["box"] for f in look["faces"]] == [[0.1, 0.2, 0.2, 0.3], [0.4, 0.2, 0.2, 0.3]]
    assert see_photo(world, "p1.jpg")["status"] == "new"  # les autres n'en ont pas eu
    world.act("name", faces=[look["faces"][0]["id"]], name="Paul")
    paul, luc = see_photo(world, "p3.jpg")["faces"]
    assert (paul["state"], paul["person"]["name"], luc["person"]) == ("confirmed", "Paul", None)
    assert see_photo(world, "p3.jpg")["status"] == "done"  # le tag écrit change le fichier, pas l'image
    world.act("exclude", faces=[luc["id"]])
    assert [f["excluded"] for f in see_photo(world, "p3.jpg")["faces"]] == [False, True]
    assert identify(world, "rien.jpg") == {"status": "done", "error": None, "rotate": 0, "faces": []}
    assert world.client.get("/api/people/photos/inconnue").status_code == 404


@needs_exiftool
def test_sure_names_accepted_on_the_seen_photo_only(world):
    """« Modifier le dossier », photo suivante : le nom sûr est écrit dans la photo vue, et dans elle seule."""
    world.analyze("Plage")
    world.act("attach", groups=[world.group_of("p1.jpg")["id"]], name="Paul")
    world.analyze("Montagne")
    [face] = see_photo(world, "m1.jpg")["faces"]
    assert face["state"] == "auto" and face["person"]["name"] == "Paul"
    assert world.names("m1.jpg") == set()
    world.act("confirm", pairs=[[face["id"], face["person"]["id"]]])
    assert see_photo(world, "m1.jpg")["faces"][0]["state"] == "confirmed"
    assert world.names("m1.jpg") == {"Paul"}
    assert see_photo(world, "m2.jpg")["faces"][0]["state"] == "auto" and world.names("m2.jpg") == set()


def test_the_people_of_the_folder_are_proposed_first(world):
    """Bouton « parmi les personnes du dossier » : un visage peu ressemblant reçoit leur nom, comme douteux ; les noms
    confirmés, sûrs ou refusés ne changent pas, et rien n'est enregistré."""
    faint = [vector("paul", 32, 3.5), vector("luc", 31)]  # trop loin de Paul pour lui être proposé d'habitude
    boxes = [(0.1, 0.2, 0.2, 0.3), (0.4, 0.2, 0.2, 0.3)]
    world.analyze("Plage")
    for name, who in (("p1.jpg", "Paul"), ("l1.jpg", "Luc")):
        world.act("attach", groups=[world.group_of(name)["id"]], name=who)
    found = [Found(b, 0.9, v, b"\xff\xd8vignette") for b, v in zip(boxes, faint, strict=True)]
    FakeEngine.faces, before = (lambda self, path, rotate=0: found), FakeEngine.faces
    try:
        far, luc = identify(world, "m1.jpg")["faces"]
    finally:
        FakeEngine.faces = before
    ids = {p["name"]: p["id"] for p in world.see()["people"]}
    assert far["person"] is None and (luc["state"], luc["person"]["name"]) == ("auto", "Luc")

    def favour(*people: str) -> list[dict]:
        r = world.client.get(f"/api/people/photos/{world.uid('m1.jpg')}", params={"among": [ids[p] for p in people]})
        assert r.status_code == 200, r.text
        return r.json()["faces"]

    assert favour("Paul", "Luc") == [{**far, "state": "guess", "person": {"id": ids["Paul"], "name": "Paul"}}, luc]
    assert favour("Luc") == [far, luc]  # Luc est déjà sur la photo
    assert see_photo(world, "m1.jpg")["faces"] == [far, luc]
    world.act("name", faces=[far["id"]], person=ids["Paul"])
    world.act("detach", groups=[see_photo(world, "m1.jpg")["faces"][0]["group"]])
    assert favour("Paul", "Luc")[0]["person"] is None  # « ce n'est pas elle » est retenu


def test_a_photo_that_cannot_be_identified_says_why(world, monkeypatch):
    del FakeEngine.shown["p1.jpg"]
    assert identify(world, "p1.jpg")["error"] == "photo illisible"

    def offline(_models):
        raise OSError("modèles introuvables")

    monkeypatch.setattr(engine, "load", offline)
    look = identify(world, "p2.jpg")
    assert (look["status"], look["error"]) == ("error", "modèles introuvables")
    assert see_photo(world, "p3.jpg")["status"] == "new"


def test_frames_follow_a_turned_photo_and_leave_a_replaced_one(world):
    look = identify(world, "p1.jpg")
    path = next(world.paths.library.rglob("p1.jpg"))
    scan = Scanner(inst(world.app).db, world.paths.library, world.paths.thumbs).scan
    run_once(["-overwrite_original", "-n", "-Orientation=6", str(path)])
    scan()
    turned = see_photo(world, "p1.jpg")
    assert turned["status"] == "done" and [f["id"] for f in turned["faces"]] == [f["id"] for f in look["faces"]]
    assert turned["faces"][0]["box"] == pytest.approx([0.5, 0.1, 0.3, 0.2])
    jpeg(path, 99)
    scan()
    assert see_photo(world, "p1.jpg") == {"status": "new", "error": None, "rotate": 0, "faces": []}


@pytest.mark.parametrize("old", range(1, 9))
@pytest.mark.parametrize("new", range(1, 9))
def test_reoriented_frames_match_the_pixels(old, new):
    raw = Image.new("L", (100, 60))
    raw.paste(255, (10, 20, 40, 30))

    def frame(orientation):
        img = raw.copy()
        img.getexif()[0x0112] = orientation
        img = ImageOps.exif_transpose(img)
        x0, y0, x1, y1 = img.getbbox()
        return x0 / img.width, y0 / img.height, (x1 - x0) / img.width, (y1 - y0) / img.height

    assert engine.reoriented(frame(old), old, new) == pytest.approx(frame(new))


# --- copie pour le serveur ---


def test_the_backup_comes_back_on_an_empty_pc(world, tmp_path):
    world.analyze("Plage")
    world.people._kick = lambda user: None
    world.act("attach", groups=[world.group_of("p1.jpg")["id"]], name="Paul")
    world.people.backup.flush()
    copy = world.paths.people_backup / "people.db"
    assert copy.is_file() and [p.name for p in copy.parent.iterdir()] == ["people.db"]
    assert inst(world.app).atelier.lots() == []  # l'atelier l'ignore
    fresh = Store(tmp_path / "neuf" / "people.db")
    assert Backup(fresh, copy.parent).restore()
    with fresh.tx() as c:
        assert [r["name"] for r in c.execute("SELECT name FROM person")] == ["Paul"]
    assert not Backup(fresh, copy.parent).restore()  # jamais par-dessus un travail existant


def test_the_backup_of_another_pc_is_never_overwritten(world, tmp_path):
    folder = world.paths.people_backup
    other = Store(tmp_path / "autre.db")
    with other.tx() as c:
        c.execute(
            "INSERT INTO photo (pid, rel, size, mtime_ns, sig, orientation, checked) VALUES (1, 'a', 1, 1, 'x', 1, '')"
        )
    first = Backup(other, folder)
    first.soon()
    first.flush()
    kept = (folder / "people.db").read_bytes()
    world.people.backup.restore = lambda: False  # la copie arrive après la première analyse
    world.analyze("Plage")
    world.people.backup.flush()
    others = [p for p in folder.iterdir() if p.name != "people.db"]
    assert [p.read_bytes() for p in others] == [kept]
    with sqlite3.connect(folder / "people.db") as c:
        assert c.execute("SELECT count(*) FROM photo").fetchone()[0] == 7


def test_the_server_never_opens_the_faces(settings, paths):
    """Sur le serveur (`viewer`), ni route, ni fichier : la copie y est gardée telle quelle."""
    from app.config import Settings

    app = create_app(Settings(data=settings.data, role="viewer"))
    assert authed(app).get("/api/people").status_code == 404
    assert not paths.people.exists()


# --- atelier ---


class Workshop(World):
    """Des photos arrivées du téléphone, analysées et rangées dans l'atelier, avec les personnes connues du dossier
    « Plage »."""

    def __init__(self, app, paths):
        super().__init__(app, paths)
        inst(app).inbox.stable_seconds = 0

    def arrive(self, **photos):
        """Dépose des photos (nom -> visages) dans la boîte d'arrivée, et attend l'atelier puis l'identification."""
        for i, (name, faces) in enumerate(photos.items()):
            FakeEngine.shown[f"{name}.jpg"] = faces
            jpeg(self.paths.inbox / "tel" / f"{name}.jpg", 1000 + i)
        r = self.client.post("/api/atelier/inbox/analyze")
        assert r.status_code == 202, r.text
        deadline = time.time() + 30
        while any(j["running"] for j in self.client.get("/api/atelier/jobs").json()["jobs"]):
            assert time.time() < deadline
            time.sleep(0.02)
        time.sleep(0.05)
        self.people.wait()
        lots = self.client.get("/api/atelier/lots").json()["lots"]
        self.lot = self.client.get(f"/api/atelier/lots/{lots[0]['id']}").json()
        self.ids = {p["name"]: p["id"] for p in self.lot["photos"]}

    def look(self, name: str) -> dict:
        r = self.client.get(f"/api/people/atelier/{self.ids[name]}")
        assert r.status_code == 200, r.text
        return r.json()

    def who(self, name: str) -> list[tuple]:
        return [(f["person"] and f["person"]["name"], f["state"]) for f in self.look(name)["faces"]]

    def patch(self, name: str, **body):
        r = self.client.patch(f"/api/atelier/photos/{self.ids[name]}", json=body)
        assert r.status_code == 200, r.text

    def start(self, identify=None):
        gid = self.lot["groups"][0]["id"]
        body = {"options": {}, "label": "Fête", "date": "2020"} | ({} if identify is None else {"identify": identify})
        r = self.client.post(f"/api/atelier/groups/{gid}/start", json=body)
        assert r.status_code == 200, r.text
        self.people.wait()
        return gid


@pytest.fixture
def workshop(world):
    w = Workshop(world.app, world.paths)
    w.analyze("Plage")
    for g in w.loose():
        w.act("attach", groups=[g["id"]], name="Paul" if len(g["faces"]) == 3 and _is(w, g, "paul") else "Luc")
    assert {p["name"] for p in w.see()["people"]} == {"Paul", "Luc"}
    return w


def _is(w, group, who):
    with w.people.store.tx() as c:
        v = np.frombuffer(
            c.execute("SELECT vector FROM face WHERE id = ?", (group["faces"][0]["id"],)).fetchone()[0], np.float32
        )
    return int(np.argmax(v[: len(WHO)])) == WHO[who]


def test_arrivals_are_identified_on_their_own(workshop):
    workshop.arrive(a=[("paul", 21)], b=[("paul", 22), ("jeanne", 23)], c=[])
    assert workshop.who("a") == [("Paul", "auto")]
    assert workshop.who("b") == [("Paul", "auto"), (None, None)]
    assert workshop.look("c") == {"status": "done", "error": None, "rotate": 0, "faces": []}
    found = {f["id"] for n in "ab" for f in workshop.look(n)["faces"]}
    assert set(workshop.client.get("/api/people/job").json()["recent"]) == found  # bande de l'écran Lots
    assert workshop.see()["names"]["pending"] == 0  # rien à écrire pour une photo de l'atelier
    waiting = [
        g
        for p in workshop.see()["people"]
        if p["name"] == "Paul"
        for g in workshop.client.get(f"/api/people/persons/{p['id']}").json()["groups"]
    ]
    face = next(f for g in waiting for f in g["faces"] if f["atelier"])
    assert face["uid"] is None and face["atelier"]["id"] in workshop.ids.values()
    # déjà analysées : un retour sur l'écran Lots ne refait rien
    seen = len(FakeEngine.seen)
    workshop.client.post("/api/atelier/arrivals")
    workshop.people.wait()
    assert len(FakeEngine.seen) == seen


def test_naming_one_face_leaves_its_lookalikes_open(workshop):
    """Nommer un visage dans Retoucher ne dit rien de ceux des autres photos : ils sont proposés, jamais écartés."""
    workshop.arrive(a=[("jeanne", 31)], b=[("jeanne", 32)], c=[("paul", 33)], d=[("paul", 34)])
    face = workshop.look("a")["faces"][0]
    workshop.act("name", faces=[face["id"]], name="Jeanne")
    assert workshop.who("a") == [("Jeanne", "confirmed")]
    assert workshop.who("b") == [("Jeanne", "auto")]
    paul = workshop.look("c")["faces"][0]
    workshop.act("confirm", pairs=[[paul["id"], paul["person"]["id"]]])
    assert workshop.who("c") == [("Paul", "confirmed")] and workshop.who("d") == [("Paul", "auto")]
    # ce qui n'est plus tel qu'affiché n'est pas confirmé
    other = workshop.look("d")["faces"][0]
    assert workshop.act("confirm", pairs=[[other["id"], face["id"] + 999]])["summary"] == "rien à confirmer"
    assert workshop.who("d") == [("Paul", "auto")]
    # une correction, elle, est retenue
    luc = next(p["id"] for p in workshop.see()["people"] if p["name"] == "Luc")
    workshop.act("name", faces=[other["id"]], person=luc)
    assert workshop.who("d") == [("Luc", "confirmed")]


def test_ignoring_a_face_and_taking_it_back(workshop):
    workshop.arrive(a=[("paul", 41), ("nora", 42)])
    nora = workshop.look("a")["faces"][1]["id"]
    workshop.act("exclude", faces=[nora])
    assert [f["excluded"] for f in workshop.look("a")["faces"]] == [False, True]
    assert workshop.look("a")["status"] == "done"
    workshop.act("restore", faces=[nora])
    assert [f["excluded"] for f in workshop.look("a")["faces"]] == [False, False]


def test_not_identifying_a_group(workshop):
    workshop.arrive(a=[("paul", 51)], b=[("paul", 52)])
    assert workshop.lot["identify"] is True
    workshop.start(identify=False)
    assert workshop.look("a") == {"status": "off", "error": None, "rotate": 0, "faces": []}
    lot = workshop.client.get(f"/api/atelier/lots/{workshop.lot['lot']['id']}").json()
    assert lot["identify"] is False  # proposé aux groupes suivants
    with workshop.people.store.tx() as c:
        assert c.execute("SELECT count(*) FROM photo WHERE atelier <> ''").fetchone()[0] == 0
    workshop.client.post("/api/atelier/arrivals")
    workshop.people.wait()
    assert workshop.look("a")["status"] == "off"
    # sur une photo, à la demande
    workshop.client.post(f"/api/people/atelier/{workshop.ids['a']}/detect")
    workshop.people.wait()
    assert workshop.who("a") == [("Paul", "auto")] and workshop.look("b")["status"] == "off"
    # et retour en arrière pour tout le groupe
    workshop.start(identify=True)
    assert workshop.who("b") == [("Paul", "auto")]


def test_a_photo_set_aside_keeps_its_names(workshop):
    workshop.arrive(a=[("nora", 61)], b=[("paul", 62)])
    workshop.act("name", faces=[workshop.look("a")["faces"][0]["id"]], name="Nora")
    workshop.patch("a", state="discarded")
    nora = next(p for p in workshop.see()["people"] if p["name"] == "Nora")
    assert nora["faces"] == 1  # celui de la bibliothèque, proposé
    workshop.patch("a", state="todo")
    seen = len(FakeEngine.seen)
    workshop.look("a")
    workshop.people.wait()
    assert workshop.who("a") == [("Nora", "confirmed")] and len(FakeEngine.seen) == seen


def test_turning_a_photo_searches_again(workshop):
    workshop.arrive(a=[("paul", 71)])
    seen = len(FakeEngine.seen)
    workshop.patch("a", rotate=90)
    assert workshop.look("a")["status"] == "waiting"
    workshop.people.wait()
    assert workshop.look("a")["status"] == "done" and len(FakeEngine.seen) == seen + 1


@needs_exiftool
def test_export_writes_confirmed_names_and_faces_follow(workshop):
    """Cadres simulés : le 1er visage en x 0,1–0,3, le 2e en 0,4–0,6, le 3e en 0,7–0,9."""
    workshop.arrive(a=[("paul", 81), ("luc", 82), ("jeanne", 83)], b=[("paul", 84)])
    faces = workshop.look("a")["faces"]
    workshop.act("confirm", pairs=[[f["id"], f["person"]["id"]] for f in faces[:2]])
    workshop.act("name", faces=[faces[2]["id"]], name="Jeanne")
    gid = workshop.start(identify=True)
    # Paul est coupé par le cadre ; b est validée sans que son nom proposé soit confirmé
    crop = [[0.35, 0], [1, 0], [1, 1], [0.35, 1]]
    workshop.patch("a", corners=crop, rotate=0, state="checked", tags=[{"category": "person", "name": "Jeanne"}])
    workshop.patch("b", state="checked")
    plan = workshop.client.get("/api/atelier/execute/preview", params={"group": gid}).json()
    assert [[t["name"] for t in p["tags"]] for p in plan["groups"][0]["files"]] == [["Jeanne", "Luc"], []]
    r = workshop.client.post("/api/atelier/execute", json={"groups": [gid]})
    assert r.status_code == 202, r.text
    inst(workshop.app).plan_run.wait(60)
    status = workshop.client.get("/api/atelier/execute").json()["status"]
    assert not status["error"] and not status["warnings"], status
    out = sorted((workshop.paths.library / "2020").rglob("*.jpg"))
    tags = [str(run_once(["-json", "-XMP-dc:Subject", str(f)])) for f in out]
    assert "Luc" in tags[0] and "Jeanne" in tags[0] and "Paul" not in tags[0] and "Paul" not in tags[1]
    with workshop.people.store.tx() as c:
        rows = c.execute(
            "SELECT p.id, p.rel, p.atelier, p.missing FROM photo p WHERE p.rel LIKE '2020/%' ORDER BY rel"
        ).fetchall()
        assert [(r["atelier"], r["missing"]) for r in rows] == [(None, 0), (None, 0)]
        x = [r["x"] for r in c.execute("SELECT x FROM face WHERE photo = ? ORDER BY x", (rows[0]["id"],))]
        assert np.allclose(x, [0.05 / 0.65, 0.35 / 0.65])
        written = {r["name"] for r in c.execute("SELECT name FROM written WHERE photo = ?", (rows[0]["id"],))}
        assert written == {"Luc"}  # Jeanne est aussi un tag posé à la main : jamais retiré
    # pas analysées une seconde fois, et le nom resté en attente s'écrit quand on le confirme
    seen = len(FakeEngine.seen)
    paul = next(p for p in workshop.see()["people"] if p["name"] == "Paul")
    group = next(
        g for g in workshop.client.get(f"/api/people/persons/{paul['id']}").json()["groups"] if g["state"] == "auto"
    )
    workshop.act("attach", groups=[group["id"]], person=paul["id"])
    assert "Paul" in str(run_once(["-json", "-XMP-dc:Subject", str(out[1])]))
    assert len(FakeEngine.seen) == seen


@pytest.mark.parametrize("rotate", [0, 90, 180, 270])
def test_faces_are_placed_in_the_final_image(rotate):
    """Le cadre remis à l'endroit (`unrotated`) puis replacé dans l'image tournée revient au même."""
    box = (0.1, 0.2, 0.3, 0.15)
    assert np.allclose(placed(engine.unrotated(box, rotate), PhotoFile(rotate=rotate)), box)
    assert np.allclose(
        placed(engine.unrotated(box, rotate), PhotoFile(rotate=rotate, flip=True)), (0.6, 0.2, 0.3, 0.15)
    )
    img = np.zeros((40, 60), np.uint8)
    img[4:12, 6:12] = 255  # HG
    turned = np.asarray(rotate_image(Image.fromarray(img), rotate))
    ys, xs = np.nonzero(turned)
    u, v, w, h = placed((0.1, 0.1, 0.1, 0.2), PhotoFile(rotate=rotate))
    assert np.allclose(
        (u, v, u + w, v + h),
        (
            xs.min() / turned.shape[1],
            ys.min() / turned.shape[0],
            (xs.max() + 1) / turned.shape[1],
            (ys.max() + 1) / turned.shape[0],
        ),
    )
    assert np.array_equal(turned, cv2.rotate(img, engine.TURNS[rotate]) if rotate else img)


def test_a_database_of_the_first_version_is_upgraded(tmp_path):
    store = Store(tmp_path / "people.db")
    with store.tx() as c:
        c.execute("INSERT INTO person (name, key) VALUES ('Paul', 'paul')")
        c.executescript(
            "DROP TRIGGER undo_photo_u; DROP TABLE folder_detect; ALTER TABLE photo DROP COLUMN detect;"
            " ALTER TABLE photo DROP COLUMN muted;"
            " DROP INDEX photo_atelier; ALTER TABLE photo DROP COLUMN atelier; DROP TABLE skip;"
            " PRAGMA user_version = 1; BEGIN;"
        )
    with store.tx() as c:
        assert c.execute("SELECT name FROM person").fetchone()[0] == "Paul"
        assert c.execute("SELECT count(*) FROM photo WHERE atelier IS NULL").fetchone()[0] == 0
        assert c.execute("PRAGMA user_version").fetchone()[0] == 3
        triggers = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'")}
        assert {"undo_photo_u", "undo_folder_detect_i", "undo_folder_detect_u", "undo_folder_detect_d"} <= triggers


def test_a_person_is_proposed_once_per_photo(workshop):
    """Deux visages qui ressemblent à Paul sur une photo : un seul reçoit son nom, le choix à la main reste libre."""
    workshop.arrive(a=[("paul", 91), ("paul", 92)], b=[("paul", 93)])
    assert sorted(workshop.who("a"), key=str) == [("Paul", "auto"), (None, None)]
    named, other = sorted(workshop.look("a")["faces"], key=lambda f: f["person"] is None)
    workshop.act("confirm", pairs=[[named["id"], named["person"]["id"]]])
    assert sorted(workshop.who("a"), key=str) == [("Paul", "confirmed"), (None, None)]
    workshop.act("name", faces=[other["id"]], person=named["person"]["id"])
    assert workshop.who("a") == [("Paul", "confirmed")] * 2


def test_the_best_face_takes_the_name_and_the_other_gets_the_next_one_in_doubt():
    paul, luc, nora = 1, 2, 3
    ranked = {
        10: [(0.60, paul), (0.45, luc)],  # le même photo que 11 : le plus ressemblant garde Paul
        11: [(0.50, paul), (0.40, luc)],
        12: [(0.55, paul), (0.20, nora)],  # autre photo : Paul aussi
        13: [(0.50, nora), (0.10, luc)],  # Nora y est déjà confirmée, et personne d'autre ne ressemble
        14: [(0.70, luc), (0.69, paul)],  # hésitation : passe après les noms sûrs, même moins ressemblants
        15: [(0.40, luc)],
    }
    photos = {10: {1}, 11: {1}, 12: {2}, 13: {3}, 14: {4}, 15: {4}}
    assert People._share_out(ranked, photos, {nora: {3}}) == {
        10: (paul, None),
        11: (None, luc),
        12: (paul, None),
        14: (None, paul),
        15: (luc, None),
    }


def test_a_large_group_does_not_repeat_a_name_on_one_photo(workshop):
    """Un groupe garde sa personne malgré une photo où elle est déjà ; cette photo ne la montre qu'une fois."""
    workshop.arrive(a=[("paul", 91), ("nora", 92)])
    first, second = workshop.look("a")["faces"]
    with workshop.people.store.tx() as c:
        c.execute("UPDATE grp SET person = ?, state = 'auto' WHERE id = ?", (first["person"]["id"], second["group"]))
    assert workshop.who("a") == [("Paul", "auto"), (None, None)]
