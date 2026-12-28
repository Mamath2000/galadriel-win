"""E-mail quotidien des photos en attente dans la boîte d'arrivée (homelab#472)."""

from __future__ import annotations

import time
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from conftest import authed, inst, make_scan
from sqlalchemy import select

from app.db.core import Mail, User
from app.inbox_notice import InboxNotifier
from app.mail.queue import set_enabled
from app.mail.templates import INBOX_WAITING, Context, render
from app.main import create_app

PARIS = ZoneInfo("Europe/Paris")


@pytest.fixture
def app(settings):
    app = create_app(settings)
    set_enabled(app.state.core, True)
    owner = authed(app)  # test-owner
    authed(app, "operator")
    with app.state.core.session() as s:
        for u in s.scalars(select(User)):
            u.email = f"{u.username}@example.org"
    app.state.owner = owner
    return app


class Clock:
    def __init__(self, at: datetime):
        self.at = at

    def __call__(self) -> datetime:
        return self.at


def notifier(app, clock: Clock) -> InboxNotifier:
    return InboxNotifier(app.state.core, lambda: [inst(app)], now=clock, hour=9, zone=PARIS)


def arrive(app, *names: str, lot: str = "alice - Scans") -> None:
    """Des scans, vus comme stables : l'horloge de la boîte d'arrivée a deux minutes d'avance (le `ctime` d'un
    fichier ne se règle pas)."""
    instance = inst(app)
    instance.inbox.clock = lambda: time.time() + 120
    d = instance.paths.inbox / lot
    d.mkdir(parents=True, exist_ok=True)
    for n in names:
        make_scan(d / n, size=(200, 150))


def mails(app) -> list[Mail]:
    with app.state.core.session() as s:
        return list(s.scalars(select(Mail).where(Mail.kind == INBOX_WAITING).order_by(Mail.id)))


def test_owners_are_told_once_a_day_and_only_of_something_new(app):
    clock = Clock(datetime(2026, 12, 17, 8, 0, tzinfo=PARIS))
    n = notifier(app, clock)
    assert n.poll() == 0  # rien dans la boîte
    arrive(app, "a.jpg", "b.jpg")
    assert n.poll() == 0  # avant 9 h
    clock.at = clock.at.replace(hour=9, minute=5)
    assert n.poll() == 1  # le propriétaire, pas l'opérateur
    (m,) = mails(app)
    assert m.recipient == "test-owner@example.org" and m.params == {"photos": 2, "lots": 1}
    assert m.ref.startswith("inbox:")
    clock.at = clock.at.replace(hour=18)
    assert n.poll() == 0  # même jour
    clock.at = datetime(2026, 12, 18, 9, 30, tzinfo=PARIS)
    assert n.poll() == 0  # lendemain, mais rien de nouveau
    time.sleep(1.1)
    arrive(app, "c.jpg", lot="2026-12-18 lot")
    assert n.poll() == 1  # nouvelle arrivée : nouvel e-mail
    assert mails(app)[-1].params == {"photos": 3, "lots": 2}
    assert n.poll() == 0


def test_temporary_and_fresh_files_do_not_count(app):
    clock = Clock(datetime(2026, 12, 17, 10, 0, tzinfo=PARIS))
    d = inst(app).paths.inbox / "alice - Scans"
    d.mkdir(parents=True)
    (d / ".syncthing.a.jpg.tmp").write_bytes(b"en cours")
    make_scan(d / "b.jpg", size=(200, 150))  # arrivé à l'instant
    assert notifier(app, clock).poll() == 0


def test_nothing_is_queued_without_smtp_or_when_turned_off(app):
    clock = Clock(datetime(2026, 12, 17, 10, 0, tzinfo=PARIS))
    arrive(app, "a.jpg")
    set_enabled(app.state.core, False)
    assert notifier(app, clock).poll() == 0 and mails(app) == []
    set_enabled(app.state.core, True)
    r = app.state.owner.put("/api/account/notifications", json={"inbox": False})
    assert r.status_code == 200
    assert app.state.owner.get("/api/auth/me").json()["notify_inbox"] is False
    assert notifier(app, clock).poll() == 0
    app.state.owner.put("/api/account/notifications", json={"inbox": True})
    assert notifier(app, clock).poll() == 1


def test_only_an_owner_sets_the_inbox_notice(app):
    assert authed(app, "operator").put("/api/account/notifications", json={"inbox": False}).status_code == 403


def test_a_frozen_instance_is_skipped(app):
    clock = Clock(datetime(2026, 12, 17, 10, 0, tzinfo=PARIS))
    arrive(app, "a.jpg")
    inst(app).frozen = True
    try:
        assert notifier(app, clock).poll() == 0
    finally:
        inst(app).frozen = False


def test_the_message_has_counts_and_no_file_name():
    c = Context(
        name="Alice", username="alice", url="https://gal.example", instance="Famille", params={"photos": 12, "lots": 3}
    )
    subject, text, page = render(INBOX_WAITING, c)
    assert "12 photos attendent" in text and "3 lots" in text
    assert "https://" not in text and "/#/atelier" not in page  # l'atelier est dans GalWin, pas sur le site
    assert subject == "Des photos attendent dans la boîte d'arrivée"
