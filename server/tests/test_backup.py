"""Sauvegarde PBS (homelab#462) : ce que Galadriel prépare pour Homelab Manager."""

from __future__ import annotations

import json
import sqlite3
import threading
import time

from conftest import INSTANCE, authed, inst

from app import backup
from app.console.__main__ import main as console
from app.db.models import Tag
from app.main import create_app


def wait_for(cond, timeout=10.0):
    end = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < end, "délai dépassé"
        time.sleep(0.05)


def test_instances_are_described_for_the_plugin(settings, capsys, monkeypatch):
    monkeypatch.setenv("GALADRIEL_DATA", str(settings.data))
    assert console(["instances", "--json"]) == 0
    (item,) = json.loads(capsys.readouterr().out)
    assert item["id"] == INSTANCE and item["group"] == f"galadriel-{INSTANCE}"
    assert item["root"] == f"instances/{INSTANCE}"  # premier segment : la racine
    assert "library" in item["include"] and "archive" in item["include"] and "inbox" not in item["include"]
    (inbox,) = item["extra"]
    assert inbox["path"] == f"inbox/{INSTANCE}" and ".syncthing.*.tmp" in inbox["exclude"]
    assert "state/thumbs" in item["exclude"] and "state/galadriel.db" in item["exclude"]


def test_a_backup_freezes_writes_then_releases_them(settings):
    app = create_app(settings)
    try:
        client, instance = authed(app), inst(app)
        with instance.db.session() as s:
            tag = Tag(name="mer")
            s.add(tag)
            s.flush()
            tags = [tag.id]
        body = {"name": "Vacances", "tags": tags}
        assert client.post("/api/library/albums", json=body).status_code < 300
        out = backup.prepare(instance.paths, wait=10)
        assert out["frozen"] and instance.frozen
        # la consultation continue, les écritures attendent
        assert client.get("/api/library/albums").status_code == 200
        r = client.post("/api/library/albums", json={"name": "Pendant", "tags": tags})
        assert r.status_code == 503 and r.json()["detail"] == "backup_in_progress"
        # le verrou d'écriture est tenu : un scan ou une opération attendrait
        assert not instance.write_lock.acquire(blocking=False)
        # l'instantané est une base complète, avec l'album, et l'export JSON est là
        snap = instance.paths.state / "snapshot"
        with sqlite3.connect(snap / "galadriel.db") as c:
            assert c.execute("SELECT name FROM album").fetchall() == [("Vacances",)]
        assert json.loads((snap / "albums-favoris.json").read_text())
        backup.release(instance.paths)
        wait_for(lambda: not instance.frozen)
        assert client.post("/api/library/albums", json={"name": "Après", "tags": tags}).status_code < 300
    finally:
        app.state.hub.dispose()


def test_a_freeze_waits_for_a_running_write_and_expires_by_itself(settings):
    app = create_app(settings)
    try:
        instance = inst(app)
        instance.write_lock.acquire()  # un scan en cours
        done = {}
        t = threading.Thread(
            target=lambda: done.setdefault("out", backup.prepare(instance.paths, wait=10, hours=1 / 1800))
        )
        t.start()
        time.sleep(1.5)
        assert "out" not in done  # pas d'accusé tant que le scan tient le verrou
        instance.write_lock.release()
        t.join(10)
        assert done["out"]["frozen"]
        # 2 secondes d'échéance : l'instance se dégèle seule, même sans backup-release
        wait_for(lambda: not instance.frozen)
        assert instance.write_lock.acquire(blocking=False)
        instance.write_lock.release()
    finally:
        app.state.hub.dispose()


def test_prepare_gives_up_without_a_server(paths):
    paths.create()
    try:
        backup.prepare(paths, wait=0.5)
    except backup.BackupError:
        pass
    else:
        raise AssertionError("pas de serveur : le gel ne peut pas être accordé")
    assert not backup.Freeze(paths).requested()  # la demande est retirée


def test_core_snapshot(settings):
    out = backup.snapshot_core(settings.core_db)
    with sqlite3.connect(out) as c:
        assert c.execute("SELECT id FROM instance").fetchall() == [(INSTANCE,)]


def test_restore_check_finds_what_is_missing(settings, tmp_path):
    from conftest import make_scan

    app = create_app(settings)
    try:
        instance = inst(app)
        (instance.paths.library / "2001").mkdir(parents=True)
        make_scan(instance.paths.library / "2001" / "a.jpg")
        make_scan(instance.paths.library / "2001" / "b.jpg")
        assert instance.scanner(make_thumbs=False).scan().complete
        backup.prepare(instance.paths, wait=10)
        backup.release(instance.paths)
    finally:
        app.state.hub.dispose()
    root = instance.paths.state.parent
    report = backup.check_restore(root)
    assert report["ok"] and report["photos"] == 2, report
    (root / "library" / "2001" / "b.jpg").unlink()
    report = backup.check_restore(root)
    assert not report["ok"] and report["missing"] == 1 and "2001/b.jpg" in report["problems"][0]
    assert backup.check_restore(tmp_path / "vide")["ok"] is False
