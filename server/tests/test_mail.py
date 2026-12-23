"""E-mails (homelab#458) : réglages, file d'envoi et reprise, invitation, mot de passe oublié, alertes, partage reçu."""

import re
import smtplib
import socketserver
import threading
import time
from dataclasses import replace
from datetime import timedelta
from email import message_from_bytes, policy

import pytest
from conftest import INSTANCE, PASSWORD, authed, make_scan, served
from fastapi.testclient import TestClient

from app.auth.api import BROWSER_COOKIE, COOKIE
from app.auth.passwords import hash_password
from app.auth.sessions import utcnow
from app.config import Settings
from app.console.app import create_app as create_console
from app.console.managers import COOKIE as CONSOLE_COOKIE
from app.db.core import AccountLink, KnownBrowser, Mail, MailState, Manager, User
from app.mail.config import MailSettings
from app.mail.queue import enqueue_managers, mail_enabled, set_enabled
from app.mail.sender import GIVE_UP, KEEP, LEASE, RETRY, Later, Mailer, Refused, Unavailable, smtp_send
from app.mail.templates import BACKUP_FAILED, KINDS, Context, browser_name, render
from app.main import create_app

URL = "https://photos.example.org"
SMTP_PASSWORD = "mot-de-passe-smtp"
NEW = "un nouveau mot de passe assez long"
ACCOUNT = MailSettings(
    host="smtp.example.org",
    user="facteur",
    password=SMTP_PASSWORD,
    sender="facteur@example.org",
    public_url=URL,
)


class Post:
    """Serveur SMTP factice : retient les messages, ou lève l'erreur demandée."""

    def __init__(self):
        self.messages, self.calls, self.error = [], 0, None

    def __call__(self, settings, message):
        self.calls += 1
        if self.error is not None:
            raise self.error
        self.messages.append(message)

    @property
    def last(self) -> str:
        return self.messages[-1].get_body(("plain",)).get_content()

    def token(self) -> str:
        return re.search(re.escape(URL) + r"/#/activation/([\w-]+)", self.last).group(1)

    def subjects(self) -> list[str]:
        return [m["Subject"] for m in self.messages]


class Clock:
    """Une heure arrêtée, en avance d'un peu sur celle de Galadriel : ce qu'il vient de déposer est prêt à partir."""

    def __init__(self):
        self.at = utcnow() + timedelta(minutes=1)

    def __call__(self):
        return self.at

    def forward(self, **delta):
        self.at += timedelta(**delta)


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def post():
    return Post()


@pytest.fixture
def app(settings):
    return create_app(settings)


@pytest.fixture
def mailer(app, post, clock):
    """La console, réduite à son facteur, sur la même base commune que Galadriel."""
    m = Mailer(app.state.core, ACCOUNT, transport=post, now=clock)
    m.publish()
    return m


@pytest.fixture
def anon(app):
    return TestClient(app)


def rows(app, model=Mail) -> list:
    with app.state.core.session() as s:
        return list(s.query(model).order_by(model.id))


def add_user(app, username="sophie", email="sophie@example.org", profile="reader", **extra) -> User:
    """Compte déjà activé, avec un mot de passe choisi."""
    with app.state.core.session() as s:
        user = User(username=username, email=email, instance_id=INSTANCE, profile=profile,
                    password_hash=hash_password(PASSWORD), **extra)  # fmt: skip
        s.add(user)
    return user


def login(client, username="sophie", password=PASSWORD, agent="Mozilla/5.0 (X11; Linux x86_64) Firefox/140.0"):
    return client.post("/api/auth/login", json={"username": username, "password": password},
                       headers={"user-agent": agent})  # fmt: skip


def invite(app, **body) -> dict:
    body = {"username": "sophie", "name": "Sophie", "email": "sophie@example.org", "profile": "reader", **body}
    r = authed(app).post("/api/users", json=body)
    assert r.status_code == 201, r.text
    return r.json()


# --- réglages ------------------------------------------------------------------------------------------------------


def test_a_complete_account_can_send():
    assert ACCOUNT.enabled and SMTP_PASSWORD not in repr(ACCOUNT)
    assert "public_url" not in ACCOUNT.account() and MailSettings(**ACCOUNT.account(), public_url=URL) == ACCOUNT


@pytest.mark.parametrize(
    ("change", "named"),
    [
        ({"host": ""}, "Serveur SMTP"),
        ({"security": "tls"}, "Chiffrement"),
        ({"security": "none"}, "en clair"),
        ({"password": ""}, "vont ensemble"),
        ({"sender": ""}, "expéditeur manquante"),
        ({"sender": "facteur"}, "expéditeur invalide"),
        ({"public_url": ""}, "Adresse publique"),
        ({"public_url": "photos.example.org"}, "Adresse publique"),
    ],
)
def test_a_wrong_setting_is_named_and_disables_sending(change, named):
    s = replace(ACCOUNT, **change)
    assert not s.enabled and any(named in p for p in s.problems), s.problems
    assert SMTP_PASSWORD not in str(s.problems)


# --- textes --------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", sorted(KINDS))
def test_every_template_escapes_what_people_typed(kind):
    evil = "<script>x</script>\r\nBcc: tout@le.monde"
    context = Context(name=evil, username="sophie", url=URL, instance=evil, role="owner", link=f"{URL}/#/activation/x",
                      params=dict.fromkeys(("by", "name", "detail", "browser", "ip", "when"), evil))  # fmt: skip
    subject, text, page = render(kind, context)
    assert "\n" not in subject and "\r" not in subject
    assert "<script>" not in page and text.startswith("Bonjour ")


def test_browser_names():
    chrome = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/130.0 Safari/537.36"
    assert browser_name(chrome) == "Chrome sur Windows"
    assert browser_name(chrome + " Edg/130.0") == "Edge sur Windows"
    assert browser_name("Mozilla/5.0 (Linux; Android 15) Firefox/140.0") == "Firefox sur Android"
    assert browser_name(None) == browser_name("curl/8") == "navigateur inconnu"


# --- invitation ----------------------------------------------------------------------------------------------------


def test_an_invited_person_chooses_their_password(app, anon, mailer, post):
    made = invite(app)
    assert made["temporary_password"] is None
    assert made["user"]["activated"] is False and made["user"]["must_change_password"] is False
    assert login(anon, password="").status_code == 401  # pas de mot de passe : pas de connexion

    assert mailer.run() == 1
    (message,) = post.messages
    assert message["To"] == "sophie@example.org" and message["From"] == "Galadriel <facteur@example.org>"
    assert "Sophie" in post.last and "sophie" in post.last
    token = post.token()
    assert f"/#/activation/{token}" in message.get_body(("html",)).get_content()

    info = anon.post("/api/auth/link", json={"token": token}).json()
    assert info == {"activated": False, "username": "sophie", "name": "Sophie", "instance": "Instance test",
                    "profile": "reader"}  # fmt: skip
    weak = anon.post("/api/auth/link/password", json={"token": token, "password": "court"})
    assert weak.status_code == 422 and weak.json()["detail"] == "password_too_short"

    r = anon.post("/api/auth/link/password", json={"token": token, "password": NEW})
    assert r.status_code == 200 and r.json()["activated"] is True and "password_hash" not in r.text
    assert anon.get("/api/account/sessions").status_code == 200  # connectée
    assert login(TestClient(app), password=NEW).status_code == 200

    again = TestClient(app)
    for url, body in (("/api/auth/link", {}), ("/api/auth/link/password", {"password": NEW})):
        r = again.post(url, json={"token": token, **body})
        assert r.status_code == 403 and r.json()["detail"] == "invalid_link"


def test_neither_the_queue_nor_the_links_hold_a_token(app, mailer, post, settings):
    invite(app)
    mailer.run()
    token = post.token()
    with app.state.core.engine.connect() as c:
        dump = "\n".join(c.connection.driver_connection.iterdump())
    assert token not in dump and SMTP_PASSWORD not in dump


def test_without_mail_or_without_address_a_temporary_password_is_shown(app, anon, mailer):
    assert invite(app, username="sans-adresse", email=None)["temporary_password"]
    set_enabled(app.state.core, False)
    assert anon.get("/api/auth/status").json()["mail"] is False
    made = invite(app)
    assert made["temporary_password"] and made["user"]["must_change_password"] is True
    assert rows(app) == []


def test_a_server_whose_console_never_started_sends_nothing(app, anon):
    assert mail_enabled(app.state.core) is False
    assert anon.get("/api/auth/status").json()["mail"] is False


def test_a_link_expires(app, anon, mailer, post, clock):
    invite(app)
    mailer.run()
    token = post.token()
    app.state.auth.now = clock
    clock.forward(days=6, hours=23)
    assert anon.post("/api/auth/link", json={"token": token}).status_code == 200
    clock.forward(hours=1)
    assert anon.post("/api/auth/link", json={"token": token}).status_code == 403


def test_changing_the_address_or_the_password_kills_the_links(app, anon, mailer, post):
    admin, made = authed(app), invite(app)
    uid = made["user"]["id"]
    mailer.run()
    old = post.token()
    admin.patch(f"/api/users/{uid}", json={"email": "autre@example.org", "name": "Sophie"})
    assert anon.post("/api/auth/link", json={"token": old}).status_code == 403

    assert admin.post(f"/api/users/{uid}/send-link").status_code == 200
    mailer.run()
    assert post.messages[-1]["To"] == "autre@example.org"
    second = post.token()
    admin.patch(f"/api/users/{uid}", json={"email": "autre@example.org"})  # la même : le lien reste
    assert anon.post("/api/auth/link", json={"token": second}).status_code == 200
    app.state.auth.reset_password(uid)  # secours en ligne de commande
    assert anon.post("/api/auth/link", json={"token": second}).status_code == 403


def test_guessing_links_is_limited(app, mailer):
    client = TestClient(app)
    answers = [client.post("/api/auth/link", json={"token": f"x{i}"}).status_code for i in range(7)]
    assert answers[0] == 403 and answers[-1] == 429


def test_an_administrator_sends_a_link_without_breaking_the_current_password(app, anon, mailer, post):
    user = add_user(app)
    admin = authed(app)
    assert admin.post(f"/api/users/{user.id}/send-link").status_code == 200
    assert login(anon).status_code == 200
    mailer.run()
    assert "nouveau mot de passe" in post.messages[0]["Subject"]
    nobody = add_user(app, "sans-adresse", None)
    r = admin.post(f"/api/users/{nobody.id}/send-link")
    assert r.status_code == 409 and r.json()["detail"] == "no_email"
    set_enabled(app.state.core, False)
    assert admin.post(f"/api/users/{user.id}/send-link").json()["detail"] == "mail_disabled"


# --- mot de passe oublié -------------------------------------------------------------------------------------------


def test_forgotten_password(app, anon, mailer, post):
    add_user(app)
    elsewhere = TestClient(app)
    login(elsewhere)
    mailer.run()
    post.messages.clear()

    r = anon.post("/api/auth/forgot", json={"email": " Sophie@Example.org "})
    unknown = anon.post("/api/auth/forgot", json={"email": "inconnue@example.org"})
    assert (r.status_code, r.json()) == (unknown.status_code, unknown.json()) == (200, {"ok": True})
    assert login(TestClient(app)).status_code == 200  # l'ancien mot de passe tient tant que le lien n'a pas servi
    mailer.run()
    post.messages = [m for m in post.messages if "nouveau mot de passe" in m["Subject"]]  # sans l'alerte de connexion
    token = post.token()
    assert anon.post("/api/auth/link", json={"token": token}).json()["activated"] is True
    assert anon.post("/api/auth/link/password", json={"token": token, "password": NEW}).status_code == 200
    assert elsewhere.get("/api/account/sessions").status_code == 401  # toutes les sessions sont fermées
    assert login(TestClient(app)).status_code == 401
    mailer.run()
    assert post.subjects()[-1] == "Votre mot de passe a été changé"


def test_a_forgotten_password_request_is_limited(app, mailer):
    add_user(app)
    for _ in range(5):  # un attaquant change d'adresse IP : c'est l'adresse e-mail qui limite, en silence
        app.state.auth.forgot_password("sophie@example.org")
        mailer.run()
    assert len(rows(app)) == 3
    client = TestClient(app)
    answers = [client.post("/api/auth/forgot", json={"email": f"x{i}@y.fr"}).status_code for i in range(6)]
    assert answers == [200] * 5 + [429]


def test_someone_invited_who_forgot_gets_a_new_invitation(app, anon, mailer, post):
    invite(app)
    mailer.run()
    anon.post("/api/auth/forgot", json={"email": "sophie@example.org"})
    mailer.run()
    assert post.subjects() == ["Votre invitation sur Galadriel"] * 2


# --- alertes -------------------------------------------------------------------------------------------------------


def test_a_new_browser_raises_an_alert_only_once(app, mailer, post):
    add_user(app)
    first = TestClient(app)
    login(first)
    mailer.run()
    assert post.messages == []  # toute première connexion du compte
    assert login(first).status_code == 200
    mailer.run()
    assert post.messages == []

    other = TestClient(app)
    r = login(other)
    cookie = next(c for c in r.headers.get_list("set-cookie") if c.startswith(BROWSER_COOKIE))
    assert "HttpOnly" in cookie and "SameSite=strict" in cookie and "Path=/api/auth" in cookie
    login(other)
    mailer.run()
    assert post.subjects() == ["Nouvelle connexion à votre compte"]
    assert "Firefox sur Linux" in post.last and "testclient" in post.last
    assert other.cookies.get(BROWSER_COOKIE) not in {b.id for b in rows(app, KnownBrowser)}


def test_a_known_browser_opens_nothing(app, mailer):
    add_user(app)
    client = TestClient(app)
    login(client)
    thief = TestClient(app)
    thief.cookies.set(BROWSER_COOKIE, client.cookies.get(BROWSER_COOKIE))
    assert thief.get("/api/account/sessions").status_code == 401
    thief.cookies.set(COOKIE, client.cookies.get(BROWSER_COOKIE))
    assert thief.get("/api/account/sessions").status_code == 401


def test_an_alert_never_prevents_a_login(app, mailer, monkeypatch):
    add_user(app)
    monkeypatch.setattr(app.state.auth, "recognise", lambda *a, **k: 1 / 0)
    assert login(TestClient(app)).status_code == 200


def test_changing_a_password_sends_an_alert_but_not_replacing_a_temporary_one(app, mailer, post):
    add_user(app, must_change_password=True)
    client = TestClient(app)
    login(client)
    client.post("/api/account/password", json={"new_password": NEW})
    mailer.run()
    assert post.messages == []
    client.post("/api/account/password", json={"new_password": NEW + "!", "current_password": NEW})
    mailer.run()
    assert post.subjects() == ["Votre mot de passe a été changé"]


# --- partage reçu --------------------------------------------------------------------------------------------------


def test_people_are_told_once_about_a_share(app, paths, mailer, post):
    make_scan(paths.library / "a.jpg")
    admin = authed(app)
    served(app).instance.scan_job.start()
    served(app).instance.scan_job.wait(60)
    root = admin.get("/api/library/folders").json()[0]["id"]
    sophie, paul = add_user(app), add_user(app, "paul", "paul@example.org")
    pending = invite(app, username="invitee", email="invitee@example.org")["user"]["id"]
    mailer.run()
    post.messages.clear()

    body = {"name": "Noël 1975", "folders": [root], "users": [sophie.id, pending], "active": False}
    share = admin.post("/api/shares", json=body).json()["id"]
    mailer.run()
    assert post.messages == []  # pas encore ouvert
    admin.patch(f"/api/shares/{share}", json={"active": True})
    mailer.run()
    assert [m["To"] for m in post.messages] == ["sophie@example.org"]  # pas la personne qui n'a pas activé son compte
    assert "Noël 1975" in post.last and f"{URL}/#/galerie/{share}" in post.last

    admin.patch(f"/api/shares/{share}", json={"users": [sophie.id, paul.id]})
    admin.patch(f"/api/shares/{share}", json={"active": False})
    admin.patch(f"/api/shares/{share}", json={"active": True, "name": "Noël"})
    mailer.run()
    assert [m["To"] for m in post.messages] == ["sophie@example.org", "paul@example.org"]
    # le nom d'un partage ne reste pas dans la base commune
    assert all(m.params == {} for m in rows(app))


# --- file d'envoi --------------------------------------------------------------------------------------------------


def test_a_server_failure_suspends_everything_then_resumes(app, mailer, post, clock):
    invite(app)
    invite(app, username="paul", email="paul@example.org")
    post.error = Unavailable(f"identifiant ou mot de passe SMTP refusé : {SMTP_PASSWORD}")
    assert mailer.run() == 0
    assert post.calls == 1  # pas un essai par e-mail : le fournisseur bloquerait le compte
    assert mailer.paused_until == clock() + RETRY[0] and SMTP_PASSWORD not in mailer.last_error
    assert SMTP_PASSWORD not in rows(app)[0].error
    mailer.run()
    assert post.calls == 1
    clock.forward(minutes=1)
    mailer.run()
    assert post.calls == 2 and mailer.paused_until == clock() + RETRY[1]
    post.error = None
    clock.forward(minutes=10)
    assert mailer.run() == 2
    assert mailer.last_error is None and mailer.paused_until is None
    assert {m.status.value for m in rows(app)} == {"sent"}


def test_a_refused_address_is_dropped_and_the_others_go(app, mailer, post):
    invite(app)
    post.error = Refused("destinataire refusé : 550 inconnu")
    mailer.run()
    (mail,) = rows(app)
    assert mail.status.value == "failed" and "550" in mail.error and mail.attempts == 1
    post.error = None
    invite(app, username="paul", email="paul@example.org")
    assert mailer.run() == 1


def test_retries_are_spaced_and_end_after_a_day(app, mailer, post, clock):
    invite(app)
    post.error = Later("message refusé : 451 plus tard")
    mailer.run()
    (mail,) = rows(app)
    assert mail.status.value == "pending" and mail.next_at == clock() + RETRY[0]
    for _ in range(40):
        clock.forward(hours=1)
        mailer.run()
    (mail,) = rows(app)
    assert mail.status.value == "failed" and "451" in mail.error
    assert 10 < mail.attempts < 25 and mail.next_at - mail.created_at < GIVE_UP + LEASE + RETRY[-1]


def test_a_crash_while_sending_leaves_the_mail_in_the_queue(app, mailer, post, clock):
    invite(app)
    post.error = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        mailer.run()
    post.error = None
    assert mailer.run() == 0  # réservé : une autre console ne l'envoie pas en même temps
    clock.forward(seconds=LEASE.total_seconds())
    assert mailer.run() == 1


def test_a_retry_keeps_its_message_id_and_both_links_work(app, anon, mailer, post, clock):
    invite(app)
    sent = []

    def lost_answer(settings, message):  # parti, mais la réponse du serveur s'est perdue
        sent.append(message)
        if len(sent) == 1:
            raise Unavailable("délai dépassé")

    mailer.transport = lost_answer
    mailer.run()
    clock.forward(minutes=1)
    mailer.run()
    assert sent[0]["Message-ID"] == sent[1]["Message-ID"]
    tokens = [re.search(r"activation/([\w-]+)", m.get_body(("plain",)).get_content()).group(1) for m in sent]
    assert tokens[0] != tokens[1]
    assert anon.post("/api/auth/link/password", json={"token": tokens[0], "password": NEW}).status_code == 200
    assert anon.post("/api/auth/link", json={"token": tokens[1]}).status_code == 403
    assert rows(app, AccountLink) == []


def test_a_mail_without_purpose_is_cancelled(app, mailer, post):
    deleted, reset = invite(app)["user"]["id"], invite(app, username="paul", email="paul@example.org")["user"]["id"]
    admin = authed(app)
    admin.delete(f"/api/users/{deleted}")
    app.state.auth.reset_password(reset)  # mot de passe donné de vive voix : l'invitation n'a plus d'objet
    mailer.run()
    assert post.messages == []
    assert [(m.status.value, m.recipient) for m in rows(app)] == [
        ("cancelled", "sophie@example.org"),
        ("cancelled", "paul@example.org"),
    ]


def test_the_log_is_kept_ninety_days(app, mailer, clock):
    invite(app)
    mailer.run()
    clock.forward(seconds=KEEP.total_seconds())
    mailer.run()
    assert rows(app) == []


def test_an_account_typed_later_starts_the_sending(app, mailer, post):
    """Fil lancé sans compte : la saisie dans la console suffit, et lève la suspension due à l'ancien."""
    invite(app)
    mailer.configure(MailSettings())
    assert not mailer.settings.enabled and mailer.settings.public_url == URL
    mailer.paused_until, mailer.last_error = mailer.now() + timedelta(hours=1), "535"
    mailer.start()
    mailer.configure(ACCOUNT)
    for _ in range(100):
        if post.messages:
            break
        time.sleep(0.05)
    mailer.stop()
    assert len(post.messages) == 1 and mailer.last_error is None and mailer.paused_until is None


def test_an_old_account_failing_late_does_not_suspend_the_new_one(app, mailer):
    invite(app)

    def replaced_meanwhile(settings, message):
        mailer.configure(replace(ACCOUNT, password="un autre"))
        raise Unavailable("535 non")

    mailer.transport = replaced_meanwhile
    mailer._deliver(mailer._claim())
    assert mailer.paused_until is None and mailer.last_error is None


def test_the_thread_sends_and_stops(app, mailer, post):
    invite(app)
    mailer.start()
    for _ in range(100):
        if post.messages:
            break
        threading.Event().wait(0.05)
    mailer.stop()
    assert len(post.messages) == 1 and not mailer._thread.is_alive()


# --- SMTP, par un vrai échange -------------------------------------------------------------------------------------


class _Smtp(socketserver.StreamRequestHandler):
    def handle(self):
        srv = self.server
        self.wfile.write(b"220 ready\r\n")
        while line := self.rfile.readline().decode().strip():
            verb = line.split(" ")[0].upper()
            srv.seen.append(verb)
            reply = srv.replies.get(verb)
            if verb == "EHLO":
                self.wfile.write(b"250-test\r\n250 AUTH PLAIN\r\n")
            elif verb == "DATA" and reply is None:
                self.wfile.write(b"354 go\r\n")
                data = b""
                while not data.endswith(b"\r\n.\r\n"):
                    data += self.rfile.readline()
                srv.messages.append(message_from_bytes(data[:-5], policy=policy.default))
                self.wfile.write(b"250 ok\r\n")
            else:
                self.wfile.write(reply or b"250 ok\r\n")
            if verb == "QUIT":
                return


@pytest.fixture
def smtp():
    with socketserver.ThreadingTCPServer(("127.0.0.1", 0), _Smtp) as srv:
        srv.seen, srv.messages, srv.replies, srv.daemon_threads = [], [], {}, True
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        srv.settings = MailSettings(host="127.0.0.1", port=srv.server_address[1], security="none",
                                    sender="facteur@example.org", public_url=URL)  # fmt: skip
        yield srv
        srv.shutdown()


def test_a_message_really_travels(app, smtp):
    mailer = Mailer(app.state.core, smtp.settings)
    mailer.publish()
    invite(app, name="Sophie Été")
    assert mailer.run() == 1
    (message,) = smtp.messages
    assert "Sophie Été" in message.get_body(("plain",)).get_content()
    assert "QUIT" in smtp.seen  # à quoi ce serveur répond 250 au lieu de 221 : sans conséquence
    assert message.get_body(("html",)) is not None and message["Auto-Submitted"] == "auto-generated"


@pytest.mark.parametrize(
    ("verb", "reply", "error"),
    [
        ("RCPT", b"550 unknown\r\n", Refused),
        ("RCPT", b"451 greylisted\r\n", Later),
        ("MAIL", b"553 not yours\r\n", Unavailable),
        ("DATA", b"554 spam\r\n", Refused),
        ("DATA", b"452 quota\r\n", Later),
    ],
)
def test_each_refusal_has_its_consequence(smtp, verb, reply, error):
    smtp.replies[verb] = reply
    message = Mailer(None, smtp.settings).message("a@example.org", "test", Context("A", "a", URL), ref="1")
    with pytest.raises(error, match=reply.split()[0].decode()):
        smtp_send(smtp.settings, message)


def test_credentials_never_travel_without_encryption(smtp):
    """STARTTLS demandé, serveur qui ne le propose pas : on renonce, sans identifiant ni message."""
    s = MailSettings(**{**smtp.settings.__dict__, "security": "starttls", "user": "u", "password": SMTP_PASSWORD})
    message = Mailer(None, s).message("a@example.org", "test", Context("A", "a", URL), ref="1")
    with pytest.raises(Unavailable):
        smtp_send(s, message)
    assert "AUTH" not in smtp.seen and "MAIL" not in smtp.seen


def test_a_closed_port_is_unavailable(smtp):
    s = MailSettings(**{**smtp.settings.__dict__, "port": 1})
    with pytest.raises(Unavailable):
        smtp_send(s, Mailer(None, s).message("a@example.org", "test", Context("A", "a", URL), ref="1"))
    assert issubclass(smtplib.SMTPException, OSError)  # `smtp_send` compte dessus


# --- console -------------------------------------------------------------------------------------------------------


@pytest.fixture
def console(tmp_path, post):
    app = create_console(Settings(data=tmp_path / "console"), ACCOUNT)
    app.state.mailer.transport = post
    return app


@pytest.fixture
def manager(console) -> TestClient:
    auth = console.state.auth
    row, _ = auth.create("mathieu", "Mathieu")
    with console.state.core.session() as s:
        s.get(Manager, row.id).must_change_password = False
    client = TestClient(console)
    client.cookies.set(CONSOLE_COOKIE, auth.open_session(row, "testclient", "pytest"))
    return client


def test_the_console_shows_the_settings_but_the_password(manager):
    r = manager.get("/api/mails")
    assert r.json()["enabled"] is True and r.json()["settings"]["password_set"] is True
    assert r.json()["settings"]["host"] == "smtp.example.org" and SMTP_PASSWORD not in r.text


def test_the_console_tells_galadriel_whether_it_can_send(console, tmp_path):
    assert mail_enabled(console.state.core) is True
    create_console(Settings(data=tmp_path / "console"), MailSettings())  # redémarrée sans réglage
    assert mail_enabled(console.state.core) is False
    assert len(rows(console, MailState)) == 1


def test_a_test_mail_goes_to_the_manager(manager, console, post):
    assert manager.post("/api/mails/test").json()["detail"] == "no_email"
    for bad in ("pas-une-adresse", "a b@c.fr"):
        assert manager.put("/api/account/email", json={"email": bad}).status_code == 422
    assert manager.put("/api/account/email", json={"email": "Moi@Example.org"}).json()["email"] == "moi@example.org"
    assert manager.post("/api/mails/test").status_code == 200
    assert post.messages[0]["To"] == "moi@example.org" and URL in post.last

    post.error = Unavailable("identifiant ou mot de passe SMTP refusé : 535 non")
    r = manager.post("/api/mails/test")
    assert r.status_code == 502 and "535" in r.json()["detail"]
    data = manager.get("/api/mails").json()
    assert [m["status"] for m in data["mails"]] == ["failed", "sent"] and "535" in data["error"]
    assert manager.put("/api/account/email", json={"email": ""}).json()["email"] is None


def test_the_console_invites_an_owner(manager, console, post, tmp_path):
    body = {"id": "famille", "name": "Famille Martin", "owner": "alice", "email": "alice@example.org"}
    made = manager.post("/api/instances", json=body).json()
    assert made["temporary_password"] is None and made["owner"]["activated"] is False
    console.state.mailer.run()
    assert "Famille Martin" in post.last and "comme propriétaire" in post.last

    galadriel = TestClient(create_app(Settings(data=tmp_path / "console")))
    r = galadriel.post("/api/auth/link/password", json={"token": post.token(), "password": NEW})
    assert r.status_code == 200 and galadriel.get("/api/library/summary").status_code == 200

    url = f"/api/instances/famille/owners/{made['owner']['id']}/send-link"
    assert manager.post(url).json()["activated"] is True
    console.state.mailer.run()
    assert post.subjects()[-1] == "Choisir un nouveau mot de passe"
    journal = manager.get("/api/journal").json()
    assert [e["kind"] for e in journal] == ["link_sent", "instance_created"]
    assert "invité par e-mail" in journal[1]["summary"]
    assert manager.post("/api/instances/autre/owners/1/send-link").status_code == 404


def test_managers_with_an_address_get_the_backup_alerts(manager, console, post):
    core = console.state.core
    with core.session() as s:
        assert enqueue_managers(s, BACKUP_FAILED) == 0
    manager.put("/api/account/email", json={"email": "moi@example.org"})
    with core.session() as s:
        assert enqueue_managers(s, BACKUP_FAILED, {"when": "15/12/2026 à 03:10", "detail": "PBS injoignable"}) == 1
    console.state.mailer.run()
    assert post.messages[0]["To"] == "moi@example.org" and "PBS injoignable" in post.last


def test_sessions_survive_the_migration_of_the_managers(tmp_path):
    """La colonne `manager.email` s'ajoute sans recréer la table, ce qui effacerait les sessions en cascade."""
    from app.db import Database, sqlite_url

    db = Database(sqlite_url(tmp_path / "core.db"), "core")
    db.upgrade("01d11364ad08")
    with db.engine.begin() as c:
        c.exec_driver_sql("INSERT INTO manager (id, username) VALUES (1, 'm')")
        c.exec_driver_sql(
            "INSERT INTO manager_session (id, manager_id, created_at, last_seen_at, expires_at, ends_at)"
            " VALUES ('x', 1, '2026-01-01', '2026-01-01', '2026-01-01', '2026-01-01')"
        )
    db.upgrade()
    with db.engine.connect() as c:
        assert c.exec_driver_sql("SELECT count(*) FROM manager_session").scalar() == 1
    db.dispose()
