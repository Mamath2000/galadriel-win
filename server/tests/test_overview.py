"""État et journal d'une instance, pour son propriétaire."""

from __future__ import annotations

import time
from datetime import UTC, datetime

import pytest
from conftest import authed, inst
from PIL import Image
from sqlalchemy import select

from app.audit import record
from app.auth.sessions import utcnow
from app.db.core import Mail, MailStatus, SyncDevice, SyncFolder, SyncRequest, SyncRequestStatus, User
from app.db.models import Folder, LibraryOp, OpStatus, Photo
from app.main import create_app


def mail(user: User, status: MailStatus, error: str | None = None) -> Mail:
    now = utcnow()
    return Mail(
        kind="share",
        status=status,
        created_at=now,
        next_at=now,
        user_id=user.id,
        recipient=f"{user.username}@x.fr",
        instance_id=user.instance_id,
        params={"name": "ne doit pas sortir"},
        error=error,
    )


def test_status_counts_per_user(settings):
    app = create_app(settings)
    owner, operator = authed(app), authed(app, "operator")
    assert operator.get("/api/settings/status").status_code == operator.get("/api/settings/log").status_code == 403
    instance = inst(app)
    instance.inbox.stable_seconds = 0
    for lot, n in (("test-operator - Scans", 2), ("Divers", 1)):
        (instance.paths.inbox / lot).mkdir()
        for i in range(n):
            Image.new("RGB", (40, 30), (i, 0, 0)).save(instance.paths.inbox / lot / f"{i}.jpg")
    with app.state.core.session() as s:
        uid = s.scalar(select(User.id).where(User.username == "test-operator"))
        s.add(SyncDevice(device_id="X", instance_id="test", user_id=uid, name="Pixel", added_at=utcnow()))
        s.flush()
        s.add(SyncFolder(instance_id="test", user_id=uid, device_id="X", label="Scans", remote_id="scans",
                         dirname="test-operator - Scans", created_at=utcnow()))  # fmt: skip
    body = owner.get("/api/settings/status").json()
    rows = {u["name"]: u for u in body["users"]}
    assert rows["test-operator"]["phone"] == "Pixel" and rows["test-operator"]["phone_shares"] == 1
    assert rows["test-operator"]["inbox"]["photos"] == 2 and rows["test-operator"]["inbox"]["size"] > 0
    assert rows["test-owner"]["inbox"]["photos"] == 0 and rows[None]["inbox"]["photos"] == 1
    assert body["library"]["photos"] == 0 and body["shares"]["total"] == 0 and body["atelier"]["lots"] == 0
    assert body["storage"]["total"] > 0


def test_status_counts_videos_apart(settings):
    app = create_app(settings)
    owner = authed(app)
    with inst(app).db.session() as s:
        folder = Folder(rel_path="2024", name="2024")
        s.add(folder)
        s.flush()
        for i, name in enumerate(("a.jpg", "b.mp4", "c.MOV", "mp4.jpg")):
            s.add(Photo(uid=f"{i:016x}", rel_path=f"2024/{name}", folder_id=folder.id, size=10, mtime_ns=0))
    library = owner.get("/api/settings/status").json()["library"]
    assert (library["photos"], library["videos"], library["videos_size"]) == (2, 2, 20)


@pytest.fixture
def paris_time():
    """Serveur à l'heure de Paris ; sous Windows, sans tzset, le fuseau du poste reste en place."""
    if not hasattr(time, "tzset"):
        yield
        return
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("TZ", "Europe/Paris")
        time.tzset()
        yield
    time.tzset()


def test_status_gives_the_index_time_in_utc(settings, paris_time):
    app = create_app(settings)
    owner = authed(app)
    at = datetime(2024, 7, 1, 12, 0)  # heure locale, comme l'écrit le scanner
    with inst(app).db.session() as s:
        folder = Folder(rel_path="2024", name="2024")
        s.add(folder)
        s.flush()
        s.add(Photo(uid="0" * 16, rel_path="2024/a.jpg", folder_id=folder.id, size=10, mtime_ns=0, indexed_at=at))
    got = owner.get("/api/settings/status").json()["library"]["indexed_at"]
    assert datetime.fromisoformat(got) == at.astimezone(UTC)


def test_log_gathers_and_filters_without_leaking(settings):
    app = create_app(settings)
    owner = authed(app)
    app.state.hub.registry.create("autre", "Autre")
    authed(app, "owner", username="autre-owner", instance="autre")
    assert owner.post("/api/users", json={"username": "lea", "profile": "reader"}).status_code == 201
    record(inst(app).db, "test-owner", "share", "Partage créé : « Noël »")
    with inst(app).db.session() as s:
        s.add(LibraryOp(kind="rename_folder", status=OpStatus.FAILED, summary="Renommer « Été »", created_at=utcnow(),
                        error="disque plein"))  # fmt: skip
    with app.state.core.session() as s:
        me, other = (s.scalars(select(User).where(User.username == n)).one() for n in ("test-owner", "autre-owner"))
        s.add_all(
            [mail(me, MailStatus.SENT), mail(me, MailStatus.FAILED, "adresse refusée"), mail(other, MailStatus.SENT)]
        )
        s.add(SyncRequest(instance_id="test", kind="folder", summary="partage reçu", status=SyncRequestStatus.DONE,
                          created_at=utcnow()))  # fmt: skip
    events = owner.get("/api/settings/log").json()
    assert {e["source"] for e in events} == {"account", "share", "file", "mail", "sync"}
    assert any(e["summary"] == "Compte lea créé (lecteur)" and e["by"] == "test-owner" for e in events)
    assert "autre-owner" not in str(events) and "ne doit pas sortir" not in str(events)
    assert [e["at"] for e in events] == sorted((e["at"] for e in events), reverse=True)
    errors = owner.get("/api/settings/log?errors=true").json()
    assert {e["error"] for e in errors} == {"disque plein", "adresse refusée"}
    assert {e["source"] for e in owner.get("/api/settings/log?source=sync").json()} == {"sync"}
    assert owner.get("/api/settings/log?source=nimporte").status_code == 422
