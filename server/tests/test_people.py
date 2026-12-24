"""Identification des personnes : analyse d'un dossier, groupes, rattachements, noms écrits dans les photos, annulation
et copie pour le serveur. La reconnaissance elle-même est simulée : chaque photo de test a ses visages annoncés."""

import sqlite3

import numpy as np
import pytest
from conftest import authed, inst
from PIL import Image
from sqlalchemy import select

from app.db.models import LibraryOp, Photo
from app.library import Scanner
from app.library.exiftool import run_once
from app.library.ops import Request
from app.main import create_app
from app.metadata import exiftool_available
from app.people import cluster, engine
from app.people.engine import Found
from app.people.service import People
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

    def faces(self, path):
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
