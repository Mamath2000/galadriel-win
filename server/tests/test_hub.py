"""Plusieurs instances dans un processus (homelab#459) : ouverture, panne d'une instance, aiguillage, plafond de scans.
L'étanchéité, route par route, est dans `test_isolation.py`."""

from __future__ import annotations

import shutil
import threading
import time

import pytest
from conftest import authed, inst, make_instance, served
from fastapi.testclient import TestClient

from app import hub as hub_module
from app.db.__main__ import main as db_command
from app.library.__main__ import main as library_command
from app.library.job import ScanJob, ScanSlots
from app.library.scanner import ScanReport, ScanStats
from app.main import create_app


@pytest.fixture
def app(settings):
    return create_app(settings)


def test_the_app_starts_without_any_instance(tmp_path):
    from app.config import Settings

    client = TestClient(create_app(Settings(data=tmp_path / "data")))
    assert client.get("/api/health").json()["status"] == "ok"
    assert client.get("/api/auth/status").json()["no_accounts"] is True


def test_an_instance_created_while_running_is_served_at_once(app, settings):
    make_instance(settings, "nouvelle")  # ce que fait la console, dans un autre processus
    assert authed(app, "owner", "eve", instance="nouvelle").get("/api/library/summary").json()["total"] == 0


def test_one_broken_instance_does_not_stop_the_others(settings, monkeypatch):
    broken = make_instance(settings, "cassee")
    good = broken.database.read_bytes()
    broken.database.write_bytes(b"pas une base SQLite" * 100)
    app = create_app(settings)
    assert authed(app).get("/api/library/summary").status_code == 200
    victim = authed(app, "owner", "victime", instance="cassee")
    r = victim.get("/api/library/summary")
    assert r.status_code == 503 and r.json()["detail"] == "instance_unavailable"
    assert victim.get("/api/auth/me").status_code == 200  # la session, elle, est dans la base commune
    # réparée, elle revient sans redémarrage, après le délai entre deux essais
    broken.database.write_bytes(good)
    assert victim.get("/api/library/summary").status_code == 503
    monkeypatch.setattr(hub_module, "RETRY_AFTER", 0.0)
    assert victim.get("/api/library/summary").status_code == 200


def test_a_missing_folder_is_never_replaced_by_an_empty_instance(settings):
    """Disque absent au démarrage : recréer des dossiers vides ferait croire à une bibliothèque perdue."""
    paths = make_instance(settings, "absente")
    shutil.rmtree(paths.state.parent)
    app = create_app(settings)
    assert app.state.hub.get("absente") is None and not paths.state.parent.exists()


def test_requests_without_a_target_are_refused(app):
    anonymous = TestClient(app)
    assert anonymous.get("/api/library/summary").status_code == 401
    assert anonymous.get("/api/nimporte/quoi").status_code == 401
    assert authed(app).get("/api/nimporte/quoi").status_code == 404
    for uid in ("1", "0123456789abcdef", "..%2f..", "x" * 5000):
        assert anonymous.get(f"/api/shared/{uid}/info").status_code == 404, uid


def test_routing_does_not_keep_an_idle_session_alive(app, monkeypatch):
    """Un rafraîchissement de fond ne repousse pas la fin de session, aiguillage compris."""
    seen = []
    accounts = app.state.auth
    original = accounts.session_user
    monkeypatch.setattr(accounts, "session_user", lambda *a, **kw: seen.append(kw["background"]) or original(*a, **kw))
    authed(app).get("/api/library/summary")
    assert seen == [True]


def test_failed_links_are_counted_once_for_the_whole_server(app, settings):
    make_instance(settings, "voisins")
    client = TestClient(app)
    codes = [client.post("/api/shared/open", json={"token": f"faux-{i}"}).status_code for i in range(6)]
    assert codes[:5] == [403] * 5 and codes[5] == 429


# --- plafond de scans -----------------------------------------------------------------------------------------------


class SlowScanner:
    report = ScanReport()

    def __init__(self):
        self.started, self.release = threading.Event(), threading.Event()

    def scan(self, progress=None) -> ScanStats:
        self.started.set()
        assert self.release.wait(10)
        return ScanStats()


def wait_until(condition, timeout=5.0) -> None:
    end = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < end, "délai dépassé"
        time.sleep(0.01)


def test_scans_of_two_instances_take_turns():
    slots = ScanSlots(1)
    a, b = SlowScanner(), SlowScanner()
    lock_b = threading.Lock()
    one, two = ScanJob(lambda: a, threading.Lock(), slots), ScanJob(lambda: b, lock_b, slots)
    assert one.start() and a.started.wait(5)
    assert two.start() and not b.started.wait(0.3)
    assert one.status()["waiting"] is False
    assert two.status()["running"] is True and two.status()["waiting"] is True
    assert not lock_b.locked()  # en attendant son tour, une instance peut toujours écrire
    a.release.set()
    assert b.started.wait(5)
    wait_until(lambda: two.status()["waiting"] is False)
    b.release.set()
    two.wait(5)
    assert two.status() == {**two.status(), "running": False, "waiting": False, "error": None}


def test_the_time_of_the_last_scan_survives_a_restart(tmp_path):
    scanner = SlowScanner()
    scanner.scan = lambda progress=None: ScanStats(finished_at="2026-12-29T18:42:00")
    report = tmp_path / "scan.json"
    job = ScanJob(lambda: scanner, threading.Lock(), report=report)
    assert job.status()["scanned_at"] is None
    assert job.start()
    job.wait(5)
    assert job.status()["scanned_at"] == "2026-12-29T18:42:00"
    again = ScanJob(lambda: scanner, threading.Lock(), report=report).status()
    assert again["stats"] is None and again["scanned_at"] == "2026-12-29T18:42:00"


def test_a_scan_blocked_by_its_own_instance_leaves_its_place():
    slots = ScanSlots(1)
    a, b = SlowScanner(), SlowScanner()
    busy = threading.Lock()
    one, two = ScanJob(lambda: a, busy, slots), ScanJob(lambda: b, threading.Lock(), slots)
    with busy:  # longue écriture dans la première instance
        assert one.start() and two.start()
        assert b.started.wait(5) and not a.started.is_set()
        b.release.set()
        two.wait(5)
    a.release.set()
    one.wait(5)
    assert a.started.is_set() and one.status()["error"] is None


def test_all_instances_share_the_same_places(app, settings):
    make_instance(settings, "voisins")
    jobs = [inst(app).scan_job, inst(app, "voisins").scan_job]
    assert jobs[0]._slots is jobs[1]._slots is app.state.hub.scan_slots


# --- commandes ------------------------------------------------------------------------------------------------------


def test_commands_name_their_instance(settings, monkeypatch, capsys):
    monkeypatch.setenv("GALADRIEL_DATA", str(settings.data))
    make_instance(settings, "voisins")
    assert db_command(["upgrade"]) == 0
    assert capsys.readouterr().out.split("\n")[:2] == ["test : à jour", "voisins : à jour"]
    assert db_command(["export", "--instance", "voisins"]) == 0
    assert "/instances/voisins/state/backups/" in capsys.readouterr().out.replace("\\", "/")
    assert library_command(["scan", "--instance", "absente"]) == 2
    assert "instance inconnue" in capsys.readouterr().err
    with pytest.raises(SystemExit):  # jamais d'instance devinée
        db_command(["reset"])


def test_served_objects_belong_to_their_instance(app, settings):
    make_instance(settings, "voisins")
    for name in ("test", "voisins"):
        one = served(app, name)
        assert one.instance.id == one.auth.instance == name and one.shares.db is one.instance.db


def test_a_lot_name_never_leaves_the_inbox():
    from datetime import date

    from app.hub import lot_name

    day = date(2026, 12, 16)
    assert lot_name("Noël 1987", day) == "2026-12-16 - Noël 1987"
    assert lot_name("../../etc/passwd", day) == "2026-12-16 - etc passwd"
    assert lot_name(" .. ", day) == "2026-12-16 - Partage"
