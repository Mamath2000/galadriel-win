"""Transfert de la boîte d'arrivée vers l'atelier partagé avec le PC GalWin (homelab#507) : délai, stabilité, noms
portables Windows, et un atelier où rien d'existant n'est jamais modifié."""

from __future__ import annotations

import hashlib
import sys
import time
from datetime import datetime

import pytest
from conftest import authed, inst, make_linear_dng, open_lot
from fastapi.testclient import TestClient
from PIL import Image

from app.atelier.inbox import _plan_names
from app.auth.sessions import utcnow
from app.db.core import SyncStation, User
from app.main import create_app
from app.portable import is_portable, portable
from app.sync.device_id import from_bytes
from app.sync.requests import station_token, token_hash

LOT = "test-op - Scans"
HOUR = 3600


def jpeg(path, shade: int = 0) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 48), (120, shade, 30)).save(path, "JPEG")


def digest(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def app(settings):
    return create_app(settings)


@pytest.fixture
def station(app):
    """Le PC GalWin déclaré, tel que l'appairage l'inscrit ; rend son client (jeton seul)."""
    authed(app)
    token = station_token("test")
    with app.state.core.session() as s:
        owner = s.query(User.id).filter(User.username == "test-owner").scalar()
        s.add(
            SyncStation(
                instance_id="test",
                device_id=from_bytes(bytes(range(32))),
                user_id=owner,
                name="PC",
                added_at=utcnow(),
                token_hash=token_hash(token),
            )
        )
    return TestClient(app, headers={"Authorization": f"Bearer {token}"})


def later(app, seconds: float) -> None:
    """Fait comme si `seconds` s'étaient écoulées depuis l'arrivée des fichiers."""
    inst(app).inbox.clock = lambda: time.time() + seconds


def test_portable_names():
    for bad, good in (
        ("a:b.jpg", "a_b.jpg"),
        ('a?*"<>|.jpg', "a______.jpg"),
        ("CON.jpg", "_CON.jpg"),
        ("com1", "_com1"),
        ("lpt9.tar.gz", "_lpt9.tar.gz"),
        ("photo.", "photo_"),
        ("photo ", "photo_"),
        ("", "_"),
    ):
        assert portable(bad) == good and is_portable(good), bad
    for fine in ("Été à Noël.jpg", "console.jpg", "CONS.jpg", "a (2).jpg", ".stfolder", "x..jpg"):
        assert portable(fine) == fine


def test_nothing_moves_before_the_delay_then_everything_does(app, station):
    paths = inst(app).paths
    jpeg(paths.inbox / LOT / "Été 1.jpg")
    make_linear_dng(paths.inbox / LOT / "Été 1.dng")  # un RAW de même nom : la même photo
    loop = app.state.hub.transfers
    later(app, 60)  # stable, mais trop récent
    assert loop.poll() == 0 and sorted(p.name for p in (paths.inbox / LOT).iterdir()) == ["Été 1.dng", "Été 1.jpg"]
    later(app, HOUR + 1)
    assert loop.poll() == 1
    (lot,) = [d for d in paths.atelier.iterdir() if not d.name.startswith(".")]
    assert lot.name.endswith(" - " + LOT)
    assert sorted(p.name for p in lot.iterdir()) == ["Été 1.dng", "Été 1.jpg"]
    assert not (paths.atelier / "plan.json").exists()  # le PC est le seul à écrire le plan et les JSON
    assert not list(lot.glob("*.json"))
    assert loop.poll() == 0  # plus rien à faire


def test_the_delay_is_a_setting_of_the_station(app, station):
    owner = authed(app)
    assert owner.patch("/api/sync/station", json={"transfer_delay": 120}).json()["station"]["transfer_delay"] == 120
    assert owner.patch("/api/sync/station", json={"transfer_delay": -1}).status_code == 422
    paths = inst(app).paths
    jpeg(paths.inbox / LOT / "a.jpg")
    later(app, 121)
    assert app.state.hub.transfers.poll() == 1


def test_only_instances_with_a_station_and_not_frozen_are_transferred(app):
    authed(app)
    paths = inst(app).paths
    jpeg(paths.inbox / LOT / "a.jpg")
    later(app, 2 * HOUR)
    assert app.state.hub.transfers.poll() == 0  # sans PC GalWin, l'atelier reste celui du serveur
    assert (paths.inbox / LOT / "a.jpg").is_file()


def test_process_now_skips_the_delay_but_not_the_stability(app, station):
    paths = inst(app).paths
    jpeg(paths.inbox / LOT / "a.jpg")
    later(app, 5)  # arrivé il y a 5 s : encore en écriture
    assert station.post("/api/sync/station/process").status_code == 202
    inst(app).transfer.wait(30)
    assert (paths.inbox / LOT / "a.jpg").is_file()
    later(app, 31)
    r = station.post("/api/sync/station/process")
    assert r.status_code == 202 and r.json()["started"] is True
    inst(app).transfer.wait(30)
    assert not (paths.inbox / LOT / "a.jpg").exists()
    last = station.get("/api/sync/station").json()["transfer"]["last"]
    assert last["by"] == "now" and last["moved"] == 1 and last["error"] is None


def test_the_station_sees_what_waits_in_numbers_only(app, station):
    """Écran Lots de GalWin (homelab#514) : réception, attente du délai et heure du transfert, sans nom de fichier."""
    paths = inst(app).paths
    seen = lambda: station.get("/api/sync/station").json()["inbox"]  # noqa: E731
    nothing = {"receiving": 0, "waiting": 0, "unreadable": 0, "transfer_at": None}
    assert seen() == nothing
    jpeg(paths.inbox / LOT / "secret-a.jpg")
    jpeg(paths.inbox / LOT / "secret-b.jpg")
    (paths.inbox / LOT / ".syncthing.secret-c.jpg.tmp").write_bytes(b"x")
    (paths.inbox / LOT / "secret.json").write_text("{}", encoding="utf-8")  # jamais transféré : pas annoncé
    arrived = time.time()
    assert seen() == nothing | {"receiving": 3}
    later(app, 60)
    got = seen()
    assert (got["receiving"], got["waiting"], got["unreadable"]) == (1, 2, 0)
    assert abs(datetime.fromisoformat(got["transfer_at"]).timestamp() - (arrived + HOUR)) < 10
    authed(app).patch("/api/sync/station", json={"transfer_delay": 120})
    assert abs(datetime.fromisoformat(seen()["transfer_at"]).timestamp() - (arrived + 120)) < 10
    assert "secret" not in station.get("/api/sync/station").text
    later(app, HOUR + 1)
    assert app.state.hub.transfers.poll() == 1
    assert seen() == nothing | {"receiving": 1}


def test_an_unreadable_image_is_not_announced_as_leaving(app, station):
    paths = inst(app).paths
    broken = paths.inbox / LOT / "a.jpg"
    broken.parent.mkdir(parents=True)
    broken.write_bytes(b"pas une image")
    later(app, HOUR + 1)
    seen = lambda: station.get("/api/sync/station").json()["inbox"]  # noqa: E731
    assert seen()["waiting"] == 1  # pas encore analysée
    assert app.state.hub.transfers.poll() == 0
    assert seen() == {"receiving": 0, "waiting": 0, "unreadable": 1, "transfer_at": None}
    jpeg(broken)  # renvoyée complète
    assert seen()["waiting"] == 1
    assert app.state.hub.transfers.poll() == 1 and seen()["unreadable"] == 0


def test_no_inbox_state_without_a_station(app):
    assert authed(app).get("/api/sync/station").json()["inbox"] is None


def test_an_existing_atelier_file_is_never_touched(app, station):
    """Une photo de même nom déjà dans l'atelier (et son JSON, écrit par le PC) : la nouvelle prend un autre nom."""
    paths = inst(app).paths
    jpeg(paths.inbox / LOT / "a.jpg", 10)
    later(app, 2 * HOUR)
    assert app.state.hub.transfers.poll() == 1
    (lot,) = [d for d in paths.atelier.iterdir() if not d.name.startswith(".")]
    (lot / "a.json").write_text('{"state": "checked"}', encoding="utf-8")
    (paths.atelier / "plan.json").write_text('{"groups": []}', encoding="utf-8")
    before = {p.name: digest(p) for p in [*lot.iterdir(), paths.atelier / "plan.json"]}
    jpeg(paths.inbox / LOT / "a.jpg", 200)
    jpeg(paths.inbox / LOT / "A.JPG" if sys.platform != "win32" else paths.inbox / LOT / "b.jpg", 90)
    later(app, 4 * HOUR)
    assert app.state.hub.transfers.poll() == 1
    assert {p.name: digest(p) for p in [*lot.iterdir(), paths.atelier / "plan.json"] if p.name in before} == before
    names = {p.name.casefold() for p in lot.iterdir()}
    assert len(names) == len(list(lot.iterdir())) == 4  # aucune collision de casse, aucun fichier perdu
    # Sous Linux, A.JPG passe avant a.jpg (ordre des noms) : l'un prend « (2) », l'autre « (3) ».
    expected = {"a (2).jpg", "a (3).jpg"} if sys.platform != "win32" else {"a (2).jpg", "b.jpg"}
    assert names == {"a.jpg", "a.json"} | expected


@pytest.mark.skipif(sys.platform == "win32", reason="noms interdits : impossibles à créer sous Windows")
def test_names_windows_refuses_are_renamed(app, station):
    paths = inst(app).paths
    for name in ("12:30.jpg", "CON.jpg", "fin.", "a.jpg", "A.jpg"):
        jpeg(paths.inbox / LOT / name)
    make_linear_dng(paths.inbox / LOT / "12:30.dng")
    later(app, 2 * HOUR)
    assert app.state.hub.transfers.poll() == 1
    (lot,) = [d for d in paths.atelier.iterdir() if not d.name.startswith(".")]
    names = sorted(p.name for p in lot.iterdir())
    assert all(is_portable(n) for n in names), names
    assert {"12_30.jpg", "12_30.dng", "_CON.jpg", "fin_"} <= set(names)
    assert len({n.casefold() for n in names}) == len(names) == 6


def test_plan_names_treats_case_and_portability_as_conflicts(tmp_path):
    dest = tmp_path / "lot"
    dest.mkdir()
    (dest / "a.jpg").write_bytes(b"a")
    (dest / "a.json").write_bytes(b"{}")
    src = tmp_path / "src"
    src.mkdir()
    raw = src / "a.dng"
    raw.write_bytes(b"r")
    assert _plan_names([raw], dest) == {}  # un RAW qui rejoint son JPEG n'est pas un conflit
    other = src / "b.jpg"
    other.write_bytes(b"b")
    assert _plan_names([src / "a.jpg", other], dest) == {"a.jpg": "a (2).jpg"}


def test_a_lot_already_there_under_another_case_receives_the_photos(app, station):
    paths = inst(app).paths
    jpeg(paths.inbox / LOT / "a.jpg")
    later(app, 2 * HOUR)
    app.state.hub.transfers.poll()
    (lot,) = [d for d in paths.atelier.iterdir() if not d.name.startswith(".")]
    if sys.platform == "win32":
        return  # le même dossier, de toute façon
    lot.rename(lot.with_name(lot.name.upper()))
    jpeg(paths.inbox / LOT / "b.jpg")
    later(app, 4 * HOUR)
    app.state.hub.transfers.poll()
    assert [d.name for d in paths.atelier.iterdir() if not d.name.startswith(".")] == [lot.name.upper()]


def test_transferred_photos_are_placed_by_date_when_galwin_reads_the_lots(app, paths):
    """Le serveur n'écrit pas le plan : le moteur local range les photos reçues à leur date (l'écran Lots le demande),
    et une photo arrivée plus tard rejoint sa place sans retrier les autres (homelab#507)."""
    import subprocess

    lot = paths.atelier / "2001-05 - test-op - Scans"
    for name, day in (("a", 3), ("b", 1), ("c", 2)):
        jpeg(lot / f"{name}.jpg")
        subprocess.run(
            [
                "exiftool",
                "-q",
                "-overwrite_original",
                f"-DateTimeOriginal=2001:05:0{day} 10:00:00",
                str(lot / f"{name}.jpg"),
            ],
            check=True,
        )
    owner = authed(app)
    assert owner.post("/api/atelier/arrivals").json() == {"placed": 3}
    lots = owner.get("/api/atelier/lots").json()["lots"]
    assert [x["name"] for x in lots] == [lot.name]
    stems = lambda: [p["name"] for p in owner.get(f"/api/atelier/lots/{lots[0]['id']}").json()["photos"]]  # noqa: E731
    assert stems() == ["b", "c", "a"]
    jpeg(lot / "d.jpg")
    subprocess.run(
        ["exiftool", "-q", "-overwrite_original", "-DateTimeOriginal=2001:05:02 12:00:00", str(lot / "d.jpg")],
        check=True,
    )
    assert owner.post("/api/atelier/arrivals").json() == {"placed": 1}
    assert owner.post("/api/atelier/arrivals").json() == {"placed": 0}
    assert stems() == ["b", "c", "d", "a"]


def test_the_last_lot_to_receive_photos_comes_first(app, paths):
    import json
    import os

    def lot(name, *stems, taken):
        for stem in stems:
            f = paths.atelier / name / f"{stem}.jpg"
            jpeg(f)
            os.utime(f, (taken, taken))

    owner = authed(app)
    names = lambda: [x["name"] for x in owner.get("/api/atelier/lots").json()["lots"]]  # noqa: E731
    lot("2001-01 - Vieux", "a", taken=1_000_000_000)
    lot("2002-01 - Récent", "a", taken=1_100_000_000)
    lot("2003-01 - Milieu", "a", taken=1_050_000_000)
    assert names() == ["2002-01 - Récent", "2003-01 - Milieu", "2001-01 - Vieux"]  # rien de noté : date des fichiers
    owner.post("/api/atelier/arrivals")
    lot("2001-01 - Vieux", "b", taken=1_000_000_000)  # de vieilles photos, mais les dernières arrivées
    assert owner.post("/api/atelier/arrivals").json() == {"placed": 1}
    assert names()[0] == "2001-01 - Vieux"
    # travailler dans un autre lot ne change pas l'ordre
    before = names()
    lid = owner.get("/api/atelier/lots").json()["lots"][-1]["id"]
    assert owner.post(f"/api/atelier/lots/{lid}/sort-by-date").status_code == 200
    assert names() == before
    # lot parti : son arrivée est oubliée
    assert owner.post(f"/api/atelier/lots/{lid}/archive").status_code == 200
    arrived = json.loads((paths.atelier / "plan.json").read_text(encoding="utf-8"))["arrived"]
    assert set(arrived) == set(before[:-1])


def test_each_lot_remembers_where_its_photos_come_from(app, paths, monkeypatch):
    """Reçues du serveur (atelier relié par Syncthing) ou de la boîte d'arrivée du PC, ou les deux."""
    owner = authed(app)
    origins = lambda: {x["name"]: x["origins"] for x in owner.get("/api/atelier/lots").json()["lots"]}  # noqa: E731
    phone, local = "2001-05 - test-op - Scans", datetime.now().strftime("%Y-%m") + " - Carte"

    jpeg(paths.atelier / phone / "a.jpg")
    owner.post("/api/atelier/arrivals")
    assert origins() == {phone: []}  # PC non relié : on ne sait pas

    (paths.atelier / ".stfolder").mkdir()
    jpeg(paths.atelier / phone / "b.jpg")
    owner.post("/api/atelier/arrivals")
    assert origins() == {phone: ["mobile"]}

    jpeg(paths.inbox / "Carte" / "c.jpg")
    later(app, HOUR)
    # pendant l'analyse, ses photos déjà déplacées ne passent pas pour celles d'un mobile
    seen = []
    invalidate = inst(app).atelier.invalidate

    def moved(*args):
        invalidate(*args)
        if not seen:
            seen.append((paths.atelier / local / "c.jpg").exists())
            seen.append(owner.post("/api/atelier/arrivals").json())

    monkeypatch.setattr(inst(app).atelier, "invalidate", moved)
    open_lot(owner, "Carte")
    assert seen == [True, {"placed": 0}]
    assert origins() == {phone: ["mobile"], local: ["inbox"]}

    jpeg(paths.atelier / local / "d.jpg")
    owner.post("/api/atelier/arrivals")
    assert origins()[local] == ["inbox", "mobile"]

    lid = next(x["id"] for x in owner.get("/api/atelier/lots").json()["lots"] if x["name"] == local)
    assert owner.post(f"/api/atelier/lots/{lid}/archive").status_code == 200
    assert inst(app).atelier.read_plan().origins == {phone: ["mobile"]}  # lot parti : oublié
