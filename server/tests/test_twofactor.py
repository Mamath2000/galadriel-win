"""Double authentification (homelab#419) : étapes de connexion, codes, codes de secours, appareils de confiance,
réinitialisation, clé du serveur, appairage d'un PC GalWin. Aucun code ni secret d'ici n'existe ailleurs."""

import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from conftest import INSTANCE, PASSWORD, authed, make_instance, operations, served
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app.auth import devices, totp
from app.auth.api import COOKIE
from app.auth.passwords import hash_password
from app.auth.policy import ROUTES
from app.auth.sessions import _sha256, utcnow
from app.auth.vault import Vault, VaultError
from app.config import Settings
from app.console.__main__ import main as console
from app.console.app import create_app as create_console
from app.console.managers import COOKIE as CONSOLE_COOKIE
from app.db import Database
from app.db.core import (
    AuthSession,
    InstanceRecord,
    Mail,
    Manager,
    RecoveryCode,
    SyncState,
    TrustedDevice,
    User,
    UserProfile,
)
from app.db.models import AuditEvent
from app.mail import links
from app.mail.queue import set_enabled
from app.main import create_app
from app.registry import open_core
from app.sync.device_id import from_bytes

KEY = "0f" * 32
NEW = "un nouveau mot de passe assez long"
OTHER = "voisins"


class Clock:
    """L'heure de l'application, que le test avance."""

    def __init__(self):
        self.at = utcnow()

    def __call__(self):
        return self.at

    def forward(self, **delta):
        self.at += timedelta(**delta)


@pytest.fixture
def config(tmp_path) -> Settings:
    s = Settings(data=tmp_path / "data", totp_key=KEY)
    make_instance(s)
    return s


@pytest.fixture
def clock() -> Clock:
    return Clock()


def start(config: Settings, clock: Clock):
    app = create_app(config)
    app.state.auth.now = clock
    served(app).auth.now = clock
    return app


@pytest.fixture
def app(config, clock):
    return start(config, clock)


def account(app, username="alice", profile="owner", instance=INSTANCE, **fields) -> int:
    with app.state.core.session() as s:
        user = User(
            username=username,
            email=f"{username}@example.org",
            instance_id=instance,
            profile=UserProfile(profile),
            password_hash=hash_password(PASSWORD),
            must_change_password=False,
        )
        for name, value in fields.items():
            setattr(user, name, value)
        s.add(user)
        s.flush()
        return user.id


def login(app_or_client, username="alice", password=PASSWORD):
    client = app_or_client if isinstance(app_or_client, TestClient) else TestClient(app_or_client)
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    return client, r


class Phone:
    """L'application d'authentification : un secret et l'heure."""

    def __init__(self, clock: Clock, secret: str, codes: list[str]):
        self.clock, self.secret, self.codes = clock, secret, codes

    def code(self, shift: int = 0) -> str:
        from datetime import UTC

        step = int(self.clock().replace(tzinfo=UTC).timestamp()) // totp.PERIOD
        return totp.code_at(self.secret, step + shift)

    def fresh(self) -> str:
        """Un code jamais utilisé : celui de la minute suivante."""
        self.clock.forward(minutes=1)
        return self.code()


def activate(client: TestClient, clock: Clock, password=PASSWORD) -> Phone:
    r = client.post("/api/account/totp/setup", json={"password": password})
    assert r.status_code == 200, r.text
    phone = Phone(clock, r.json()["secret"], [])
    r = client.post("/api/account/totp/enable", json={"code": phone.code()})
    assert r.status_code == 200, r.text
    phone.codes = r.json()["recovery_codes"]
    return phone


@pytest.fixture
def alice(app, clock):
    """Une propriétaire avec la double authentification, et son téléphone."""
    uid = account(app)
    client, r = login(app)
    assert r.json()["step"] == "full"
    phone = activate(client, clock)
    phone.id = uid
    return phone


def complete(app, phone, code=None, username="alice", client=None) -> TestClient:
    client, r = login(client or app, username)
    assert r.json() == {"step": "totp"}, r.text
    r = client.post("/api/auth/totp", json={"code": code or phone.fresh()})
    assert r.status_code == 200 and r.json()["step"] == "full", r.text
    return client


def journal(app, instance=INSTANCE) -> list[str]:
    app.state.hub._journal_later.submit(lambda: None).result()  # ce qui attendait est écrit
    with served(app, instance).instance.db.session() as s:
        return [e.summary for e in s.scalars(select(AuditEvent).order_by(AuditEvent.id))]


def patience(app) -> None:
    """Oublie les essais ratés, comme après une longue attente."""
    app.state.auth.attempts._limiter._entries.clear()


# --- codes : le calcul -----------------------------------------------------------------------------------------------


def test_codes_follow_rfc_6238():
    """Vecteurs de la RFC (annexe B, SHA-1), réduits à six chiffres."""
    import base64

    secret = base64.b32encode(b"12345678901234567890").decode()
    for at, expected in ((59, "287082"), (1111111109, "081804"), (1234567890, "005924"), (20000000000, "353130")):
        assert totp.code_at(secret, at // 30) == expected
        assert totp.matching_step(secret, expected, at) == at // 30
        assert totp.matching_step(secret, expected, at + 30) == at // 30  # une période de décalage, de chaque côté
        assert totp.matching_step(secret, expected, at - 30) == at // 30
        assert totp.matching_step(secret, expected, at + 60) is None
    assert totp.matching_step(secret, "28708", 59) is None


def test_a_secret_belongs_to_its_account_and_its_key():
    vault = Vault(KEY)
    sealed = vault.encrypt("SECRET", 1)
    assert "SECRET" not in sealed and vault.decrypt(sealed, 1) == "SECRET"
    assert vault.encrypt("SECRET", 1) != sealed
    middle = len(sealed) // 2
    altered = sealed[:middle] + ("A" if sealed[middle] != "A" else "B") + sealed[middle + 1 :]
    for value, user, key in (
        (sealed, 2, KEY),
        (altered, 1, KEY),
        (sealed, 1, "1e" * 32),
        ("", 1, KEY),
        ("v1.é", 1, KEY),
    ):
        with pytest.raises(VaultError):
            Vault(key).decrypt(value, user)
    assert vault.digest("CODE", 1) != vault.digest("CODE", 2)
    assert KEY not in repr(Settings(totp_key=KEY))


# --- activation ------------------------------------------------------------------------------------------------------


def test_without_two_factor_the_password_is_enough(app):
    account(app)
    client, r = login(app)
    assert r.json()["step"] == "full" and r.json()["username"] == "alice" and r.json()["two_factor"] is False
    assert client.get("/api/library/summary").status_code == 200
    assert client.get("/api/auth/status").json()["step"] == "full"
    assert client.get("/api/account/security").json()["enabled"] is False


def test_activation_asks_the_password_checks_a_code_and_closes_the_other_sessions(app, clock):
    uid = account(app)
    set_enabled(app.state.core, True)
    (client, _), (other, _) = login(app), login(app)
    assert client.post("/api/account/totp/setup", json={"password": "mauvais"}).json() == {
        "detail": "invalid_credentials"
    }
    assert client.post("/api/account/totp/enable", json={"code": "123456"}).status_code == 409  # rien de commencé
    setup = client.post("/api/account/totp/setup", json={"password": PASSWORD}).json()
    assert setup["uri"].startswith("otpauth://totp/Galadriel%3Aalice?secret=" + setup["secret"])
    phone = Phone(clock, setup["secret"], [])
    # commencée, pas encore activée : la connexion ne change pas
    assert login(app)[1].json()["step"] == "full"
    wrong = "000000" if phone.code() != "000000" else "000001"
    assert client.post("/api/account/totp/enable", json={"code": wrong}).status_code == 403
    r = client.post("/api/account/totp/enable", json={"code": phone.code()})
    codes = r.json()["recovery_codes"]
    assert len(set(codes)) == 10 and all(re.fullmatch(r"[A-Z2-9]{5}-[A-Z2-9]{5}", c) for c in codes)
    assert client.get("/api/auth/me").json()["two_factor"] is True
    assert other.get("/api/auth/me").status_code == 401
    assert client.post("/api/account/totp/setup", json={"password": PASSWORD}).status_code == 409  # déjà active
    with app.state.core.session() as s:
        user = s.get(User, uid)
        stored = " ".join(s.scalars(select(RecoveryCode.digest)))
        assert setup["secret"] not in user.totp_secret and not any(c.replace("-", "") in stored for c in codes)
        assert "two_factor_on" in s.scalars(select(Mail.kind)).all()
    # le code de l'activation a servi : il n'ouvre pas une session
    client, _ = login(app)
    assert client.post("/api/auth/totp", json={"code": phone.code()}).status_code == 403


def test_a_password_change_forgets_an_activation_in_progress(app, clock):
    account(app)
    client, _ = login(app)
    secret = client.post("/api/account/totp/setup", json={"password": PASSWORD}).json()["secret"]
    body = {"current_password": PASSWORD, "new_password": NEW}
    assert client.post("/api/account/password", json=body).status_code == 200
    r = client.post("/api/account/totp/enable", json={"code": Phone(clock, secret, []).code()})
    assert r.json()["detail"] == "two_factor_not_started"


def test_disabling_asks_the_password(app, alice):
    client = complete(app, alice)
    client.post("/api/auth/trust")
    assert client.post("/api/account/totp/disable", json={"password": "mauvais"}).status_code == 403
    assert client.post("/api/account/totp/disable", json={"password": PASSWORD}).status_code == 200
    assert client.post("/api/account/totp/disable", json={"password": PASSWORD}).status_code == 409
    assert login(app)[1].json()["step"] == "full"
    with app.state.core.session() as s:
        assert s.get(User, alice.id).totp_secret is None
        assert not s.scalars(select(RecoveryCode)).all() and not s.scalars(select(TrustedDevice)).all()


def test_disabling_is_refused_when_mandatory(app, alice):
    client = complete(app, alice)
    require(app)
    r = client.post("/api/account/totp/disable", json={"password": PASSWORD})
    assert (r.status_code, r.json()["detail"]) == (409, "two_factor_required")


def require(app, value=True, instance=INSTANCE):
    with app.state.core.session() as s:
        s.get(InstanceRecord, instance).require_2fa = value


# --- connexion en deux étapes ----------------------------------------------------------------------------------------


def test_nothing_is_open_before_the_code(app, alice, clock):
    with app.state.core.session() as s:
        before = s.get(User, alice.id).last_login_at
    clock.forward(minutes=5)
    client, r = login(app)
    assert r.json() == {"step": "totp"}  # rien d'autre sur le compte
    pending = client.cookies[COOKIE]
    status = client.get("/api/auth/status").json()
    assert (status["step"], status["authenticated"], status["user"], status["instance"]) == ("totp", False, None, None)
    with app.state.core.session() as s:
        assert s.get(User, alice.id).last_login_at == before
    r = client.post("/api/auth/totp", json={"code": alice.code()})
    assert r.json()["step"] == "full" and r.json()["username"] == "alice"
    assert client.cookies[COOKIE] != pending
    assert client.get("/api/auth/me").status_code == 200
    # l'ancien jeton est mort, et l'étape est passée
    old = TestClient(app, cookies={COOKIE: pending})
    assert old.get("/api/auth/me").status_code == 401
    assert old.post("/api/auth/totp", json={"code": alice.fresh()}).status_code == 401
    assert client.post("/api/auth/totp", json={"code": alice.fresh()}).status_code == 403
    with app.state.core.session() as s:
        assert s.get(User, alice.id).last_login_at > before


def share(app, owner: TestClient, user_id: int) -> str:
    library = served(app).instance.paths.library
    from conftest import make_scan

    (library / "2001").mkdir(parents=True, exist_ok=True)
    make_scan(library / "2001" / "a.jpg")
    served(app).instance.scanner().scan()
    folder = next(f for f in owner.get("/api/library/folders").json() if f["rel_path"] == "2001")
    r = owner.post("/api/shares", json={"name": "Vacances", "folders": [folder["id"]], "users": [user_id]})
    assert r.status_code < 300, r.text
    return r.json()["id"]


@pytest.mark.parametrize("stage", ["totp", "enroll"])
def test_no_protected_route_accepts_a_pending_session(app, alice, stage):
    """Toutes les routes, partages compris : une session en attente n'ouvre que celles de son étape."""
    owner = complete(app, alice)
    try:
        share_id = share(app, owner, account(app, "bob", "reader"))
    except FileNotFoundError:
        pytest.skip("exiftool absent")
    user = app.state.auth.get_user(alice.id)
    client = TestClient(app, cookies={COOKIE: app.state.auth.open_session(user, "::1", "x", stage=stage)})
    names = {"{share_id}": share_id, "{size}": "320", "{year}": "2001"}
    seen = 0
    for method, pattern in sorted(operations(app)):
        level = ROUTES[(method, pattern)]
        if level in ("public", "leaving"):
            continue
        url = re.sub(r"\{(\w+)\}", lambda m: names.get(m.group(0), "1"), pattern)
        r = client.request(method, url)
        if level == stage:
            assert r.status_code != 401, (method, pattern)
        elif level == "shared":
            assert r.status_code in (401, 404), (method, pattern, r.status_code)
        else:
            assert r.status_code == 401, (method, pattern, r.status_code)
        seen += 1
    assert seen > 60
    assert owner.get(f"/api/shared/{share_id}/info").status_code == 200  # la même route, session complète


def test_a_pending_session_ends_soon_and_does_not_slide(app, alice, clock):
    user = app.state.auth.get_user(alice.id)
    for stage, minutes in (("totp", 10), ("enroll", 15)):
        token = app.state.auth.open_session(user, "::1", None, stage=stage)
        clock.forward(minutes=minutes - 1)
        assert app.state.auth.stage_of(token) == stage
        app.state.auth.session_user(token, stages=(stage,))  # une utilisation ne la prolonge pas
        clock.forward(minutes=1)
        assert app.state.auth.stage_of(token) is None


def test_logout_closes_a_pending_session(app, alice):
    client, _ = login(app)
    token = client.cookies[COOKIE]
    assert client.post("/api/auth/logout").status_code == 200
    with app.state.core.session() as s:
        assert s.get(AuthSession, _sha256(token)) is None


def test_pending_sessions_are_not_listed(app, alice):
    client = complete(app, alice)
    before = len(client.get("/api/account/sessions").json())
    login(app)
    assert len(client.get("/api/account/sessions").json()) == before


def test_a_code_from_another_site_is_refused(app, alice):
    client, _ = login(app)
    r = client.post("/api/auth/totp", json={"code": alice.fresh()}, headers={"sec-fetch-site": "cross-site"})
    assert r.status_code == 403 and r.json()["detail"] == "cross_site"


def test_a_code_works_once(app, alice, clock):
    clock.forward(minutes=5)
    code = alice.code()
    complete(app, alice, code)
    client, _ = login(app)
    assert client.post("/api/auth/totp", json={"code": code}).status_code == 403
    assert client.post("/api/auth/totp", json={"code": alice.code(-1)}).status_code == 403  # plus ancien
    assert client.post("/api/auth/totp", json={"code": alice.code(1)}).status_code == 200  # une période d'avance


def test_two_periods_away_is_too_far(app, alice, clock):
    clock.forward(minutes=5)
    client, _ = login(app)
    assert client.post("/api/auth/totp", json={"code": alice.code(2)}).status_code == 403
    assert client.post("/api/auth/totp", json={"code": alice.code(-2)}).status_code == 403


@pytest.mark.parametrize("kind", ["totp", "recovery"])
def test_the_same_code_in_parallel_wins_once(app, alice, kind):
    code = alice.fresh() if kind == "totp" else alice.codes[0]
    clients = [login(app)[0] for _ in range(4)]
    with ThreadPoolExecutor(4) as pool:
        answers = list(pool.map(lambda c: c.post("/api/auth/totp", json={"code": code}).status_code, clients))
    assert sorted(answers) == [200, 403, 403, 403]


def test_recovery_codes_work_once_and_can_be_renewed(app, alice):
    first = alice.codes[0].lower().replace("-", " ")  # recopié à la main
    client = complete(app, alice, first)
    assert client.get("/api/account/security").json()["recovery_codes"] == 9
    again, _ = login(app)
    assert again.post("/api/auth/totp", json={"code": alice.codes[0]}).status_code == 403
    assert client.post("/api/account/recovery-codes", json={"password": "mauvais"}).status_code == 403
    codes = client.post("/api/account/recovery-codes", json={"password": PASSWORD}).json()["recovery_codes"]
    assert len(codes) == 10
    assert again.post("/api/auth/totp", json={"code": alice.codes[1]}).status_code == 403  # les anciens ne valent plus
    assert again.post("/api/auth/totp", json={"code": codes[0]}).status_code == 200


# --- le second facteur ne se contourne pas ---------------------------------------------------------------------------


def test_a_link_received_by_mail_still_asks_the_code(app, alice):
    set_enabled(app.state.core, True)
    with app.state.core.session() as s:
        token = links.create(s, s.get(User, alice.id), utcnow())
    client = TestClient(app)
    r = client.post("/api/auth/link/password", json={"token": token, "password": NEW})
    assert r.json() == {"step": "totp"}
    assert client.get("/api/auth/me").status_code == 401
    assert client.post("/api/auth/totp", json={"code": alice.fresh()}).json()["step"] == "full"


def test_a_reset_password_still_asks_the_code_first(app, alice, config, monkeypatch, capsys):
    monkeypatch.setenv("GALADRIEL_DATA", str(config.data))
    assert console(["reset-password", "alice"]) == 0
    temporary = re.search(r"Mot de passe :\s+(\S+)", capsys.readouterr().out).group(1)
    client, r = login(app, password=temporary)
    assert r.json() == {"step": "totp"}
    # le code d'abord, le mot de passe ensuite : rien ne se remplace avant
    assert client.post("/api/account/password", json={"new_password": NEW}).status_code == 401
    r = client.post("/api/auth/totp", json={"code": alice.fresh()})
    assert r.json()["must_change_password"] is True
    assert client.get("/api/library/summary").json()["detail"] == "password_change_required"
    assert client.post("/api/account/password", json={"new_password": NEW}).status_code == 200
    # la question de l'appareil de confiance vient après : elle vaut encore
    assert client.post("/api/auth/trust").status_code == 200


# --- limites d'essais ------------------------------------------------------------------------------------------------


def test_codes_are_limited_even_across_sessions(app, alice):
    wrong = "ZZZZZ-ZZZZZ"
    for i in range(5):
        client, _ = login(app)  # une session de plus ne redonne pas d'essais
        r = client.post("/api/auth/totp", json={"code": wrong if i % 2 else "000000"})
        assert r.status_code == 403
    r = client.post("/api/auth/totp", json={"code": alice.fresh()})
    assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1
    lines = journal(app)
    assert sum("Code refusé pour alice" in x for x in lines) == 5
    assert sum("blocage temporaire" in x for x in lines) == 1
    patience(app)
    assert client.post("/api/auth/totp", json={"code": alice.fresh()}).status_code == 200


def test_parallel_guesses_do_not_pass_the_limit(app, alice):
    client, _ = login(app)
    with ThreadPoolExecutor(8) as pool:
        answers = list(
            pool.map(lambda i: client.post("/api/auth/totp", json={"code": f"{i:06}"}).status_code, range(16))
        )
    assert answers.count(403) <= 5 and 200 not in answers


def test_the_password_asked_again_is_limited_everywhere_together(app, clock):
    account(app)
    account(app, "bob", "reader")
    client, _ = login(app)
    bob = served(app).auth.list_users()[1].id
    tries = [
        ("/api/account/totp/setup", {"password": "faux"}),
        ("/api/account/password", {"current_password": "faux", "new_password": NEW}),
        (f"/api/users/{bob}/reset-2fa", {"password": "faux"}),
        ("/api/account/totp/setup", {"password": "faux"}),
        ("/api/account/password", {"current_password": "faux", "new_password": NEW}),
    ]
    for url, body in tries:
        assert client.post(url, json=body).status_code == 403, url
    good = {"current_password": PASSWORD, "new_password": NEW}
    r = client.post("/api/account/password", json=good)
    assert r.status_code == 429 and "retry-after" in r.headers
    patience(app)
    assert client.post("/api/account/password", json=good).status_code == 200


def test_activation_codes_are_limited(app, clock):
    account(app)
    client, _ = login(app)
    client.post("/api/account/totp/setup", json={"password": PASSWORD})
    answers = [client.post("/api/account/totp/enable", json={"code": "ABC"}).status_code for _ in range(6)]
    assert answers == [403] * 5 + [429]


# --- appareils de confiance ------------------------------------------------------------------------------------------


def trusting(app, alice) -> TestClient:
    client = complete(app, alice)
    r = client.post("/api/auth/trust")
    assert r.status_code == 200, r.text
    header = r.headers["set-cookie"].lower()
    assert "httponly" in header and "samesite=strict" in header and "path=/api/auth" in header
    client.post("/api/auth/logout")
    return client


def test_a_trusted_device_skips_the_code_never_the_password(app, alice, clock):
    client = trusting(app, alice)
    token = client.cookies[devices.cookie_name(alice.id)]
    with app.state.core.session() as s:
        assert s.scalars(select(TrustedDevice)).one().id == _sha256(token) != token
    assert client.get("/api/auth/me").status_code == 401
    assert login(client, password="mauvais")[1].status_code == 401
    assert login(client)[1].json()["step"] == "full"
    # sans code récent : pas de nouvelle confiance, donc pas de prolongation sans fin
    assert client.post("/api/auth/trust").json()["detail"] == "second_factor_required"
    assert login(app)[1].json() == {"step": "totp"}  # un autre navigateur


def test_trust_needs_a_recent_code(app, alice, clock):
    client = complete(app, alice)
    clock.forward(minutes=11)
    assert client.post("/api/auth/trust").status_code == 403


def test_trust_lasts_what_the_instance_says_even_for_existing_devices(app, alice, clock):
    client = trusting(app, alice)
    clock.forward(days=29)
    assert login(client)[1].json()["step"] == "full"
    with app.state.core.session() as s:
        s.get(InstanceRecord, INSTANCE).trusted_days = 10
    assert login(client)[1].json() == {"step": "totp"}
    with app.state.core.session() as s:
        s.get(InstanceRecord, INSTANCE).trusted_days = 90
    assert login(client)[1].json()["step"] == "full"
    clock.forward(days=1)
    assert login(client)[1].json() == {"step": "totp"}  # allonger ne vaut que pour les suivants


def test_a_trusted_device_belongs_to_one_account(app, alice, clock):
    client = trusting(app, alice)
    bob = account(app, "bob", "reader")
    activate(login(app, "bob")[0], clock)
    client.cookies.set(devices.cookie_name(bob), client.cookies[devices.cookie_name(alice.id)], path="/api/auth")
    assert login(client, "bob")[1].json() == {"step": "totp"}


def test_trusted_devices_are_listed_and_revoked(app, alice):
    client = trusting(app, alice)
    login(client)
    (device,) = client.get("/api/account/security").json()["devices"]
    account(app, "bob", "reader")
    assert login(app, "bob")[0].delete(f"/api/account/devices/{device['id']}").status_code == 404
    assert client.delete(f"/api/account/devices/{device['id']}").status_code == 200
    assert login(client)[1].json() == {"step": "totp"}
    assert [x for x in journal(app) if "ppareil de confiance" in x and "alice" in x][-1].startswith("Appareil de conf")


@pytest.mark.parametrize("path", ["account", "link", "reset", "reset-2fa"])
def test_every_password_change_revokes_the_trusted_devices(app, alice, path):
    client = trusting(app, alice)
    if path == "account":
        login(client)
        body = {"current_password": PASSWORD, "new_password": NEW}
        assert client.post("/api/account/password", json=body).status_code == 200
    elif path == "link":
        with app.state.core.session() as s:
            token = links.create(s, s.get(User, alice.id), utcnow())
        r = client.post("/api/auth/link/password", json={"token": token, "password": NEW})
        assert r.json() == {"step": "totp"}
    elif path == "reset":
        app.state.auth.reset_password(alice.id)
    else:
        account(app, "chef")
        r = login(app, "chef")[0].post(f"/api/users/{alice.id}/reset-2fa", json={"password": PASSWORD})
        assert r.status_code == 200, r.text
    with app.state.core.session() as s:
        assert not s.scalars(select(TrustedDevice)).all()


# --- réinitialisation ------------------------------------------------------------------------------------------------


def test_an_owner_resets_the_other_accounts_of_the_instance_only(app, alice, config, clock):
    set_enabled(app.state.core, True)
    make_instance(config, OTHER)
    bob = account(app, "bob", "reader")
    stranger = account(app, "carole", instance=OTHER)
    bobs, _ = login(app, "bob")
    activate(bobs, clock)
    activate(login(app, "carole")[0], clock)
    owner = complete(app, alice)
    good = {"password": PASSWORD}
    assert owner.post(f"/api/users/{bob}/reset-2fa", json={"password": "faux"}).status_code == 403
    assert owner.post(f"/api/users/{alice.id}/reset-2fa", json=good).status_code == 409  # pas soi-même
    assert owner.post(f"/api/users/{stranger}/reset-2fa", json=good).status_code == 404
    assert bobs.post(f"/api/users/{alice.id}/reset-2fa", json=good).status_code == 403  # un lecteur
    assert login(app, "carole")[1].json() == {"step": "totp"}
    r = owner.post(f"/api/users/{bob}/reset-2fa", json=good)
    assert r.json()["two_factor"] is False
    assert bobs.get("/api/auth/me").status_code == 401
    assert login(app, "bob")[1].json()["step"] == "full"
    with app.state.core.session() as s:
        assert "two_factor_reset" in s.scalars(select(Mail.kind).where(Mail.user_id == bob)).all()
    assert "Double authentification de bob réinitialisée" in journal(app)


def test_a_stolen_owner_session_does_not_get_around_the_second_factor(app, alice):
    """Sans le mot de passe : ni second propriétaire (qui la réinitialiserait), ni autre adresse pour « Mot de passe
    oublié »."""
    owner = complete(app, alice)
    bob = account(app, "bob", "reader")
    new = {"username": "mallory", "profile": "owner"}
    for method, url, body in (
        ("POST", "/api/users", new),
        ("PATCH", f"/api/users/{bob}", {"profile": "owner"}),
        ("PATCH", f"/api/users/{alice.id}", {"email": "mallory@example.org"}),
    ):
        r = owner.request(method, url, json=body)
        assert (r.status_code, r.json()["detail"]) == (403, "password_required"), url
        assert owner.request(method, url, json={**body, "password": "faux"}).json()["detail"] == "invalid_credentials"
    # le reste ne demande rien de plus, l'adresse inchangée non plus
    body = {"name": "Alice", "email": "Alice@example.org", "profile": "owner"}
    assert owner.patch(f"/api/users/{alice.id}", json=body).status_code == 200
    assert owner.patch(f"/api/users/{bob}", json={"profile": "operator"}).status_code == 200
    assert owner.post("/api/users", json={"username": "lea", "profile": "reader"}).status_code == 201
    patience(app)
    assert owner.post("/api/users", json={**new, "password": PASSWORD}).status_code == 201


# --- réglages de l'instance ------------------------------------------------------------------------------------------


def settings_of(client, **body):
    return client.put("/api/settings/security", json={"require_2fa": False, "trusted_days": 30, **body})


def test_two_factor_becomes_mandatory_once_everyone_has_it(app, alice, config, clock):
    make_instance(config, OTHER)
    bob = account(app, "bob", "reader")
    account(app, "invitee", "reader", password_hash=None)  # pas encore activée : ne bloque pas
    account(app, "carole", instance=OTHER)
    owner = complete(app, alice)
    assert owner.get("/api/settings/security").json() == {
        "available": True,
        "require_2fa": False,
        "trusted_days": 30,
        "missing": [{"id": bob, "username": "bob", "name": None}],
    }
    r = settings_of(owner, require_2fa=True, trusted_days=7)
    assert r.status_code == 409 and r.json()["detail"] == "two_factor_missing"
    assert [u["username"] for u in r.json()["missing"]] == ["bob"]
    assert owner.get("/api/settings/security").json()["trusted_days"] == 30  # rien d'écrit à moitié
    bobs, _ = login(app, "bob")
    assert bobs.get("/api/settings/security").status_code == 403
    assert settings_of(bobs).status_code == 403
    activate(bobs, clock)
    r = settings_of(owner, require_2fa=True, trusted_days=7)
    assert r.status_code == 200 and r.json()["require_2fa"] is True and r.json()["trusted_days"] == 7
    lines = journal(app)
    assert "Double authentification rendue obligatoire" in lines
    assert "Appareils de confiance : 7 jours au lieu de 30" in lines
    r = bobs.post("/api/account/totp/disable", json={"password": PASSWORD})
    assert (r.status_code, r.json()["detail"]) == (409, "two_factor_required")
    # un nouveau compte, ou un compte réinitialisé, l'active en entrant ; l'autre instance n'est pas concernée
    password = owner.post("/api/users", json={"username": "lea", "profile": "reader"}).json()["temporary_password"]
    assert login(app, "lea", password)[1].json() == {"step": "enroll"}
    assert owner.post(f"/api/users/{bob}/reset-2fa", json={"password": PASSWORD}).status_code == 200
    assert login(app, "bob")[1].json() == {"step": "enroll"}
    assert login(app, "carole")[1].json()["step"] == "full"
    # les autres réglages restent modifiables, et l'obligation peut être levée
    assert settings_of(owner, require_2fa=True, trusted_days=10).status_code == 200
    assert settings_of(owner).status_code == 200
    assert login(app, "bob")[1].json()["step"] == "full"


def test_trusted_days_stay_between_1_and_90(app, alice):
    owner = complete(app, alice)
    assert [settings_of(owner, trusted_days=d).status_code for d in (0, 1, 90, 91)] == [422, 200, 200, 422]


def test_no_mandatory_two_factor_without_the_key_nor_in_galwin(tmp_path, settings):
    config = Settings(data=tmp_path / "sans-cle")
    make_instance(config)
    app = create_app(config)
    account(app)
    for owner in (login(app)[0], authed(create_app(settings))):
        assert owner.get("/api/settings/security").json()["available"] is False
        assert settings_of(owner, require_2fa=True).status_code == 409


def test_the_console_resets_owners_and_the_command_any_account(app, alice, config, monkeypatch, capsys):
    client = complete(app, alice)
    web = create_console(Settings(data=config.data))  # sans la clé
    managers = web.state.auth
    row, _ = managers.create("gestion")
    with web.state.core.session() as s:
        s.get(Manager, row.id).must_change_password = False
    manager = TestClient(web, cookies={CONSOLE_COOKIE: managers.open_session(row, "x", "y")})
    assert manager.get("/api/instances").json()["instances"][0]["owners"][0]["two_factor"] is True
    bob = account(app, "bob", "reader")
    assert manager.post(f"/api/instances/{INSTANCE}/owners/{bob}/reset-2fa").status_code == 404
    r = manager.post(f"/api/instances/{INSTANCE}/owners/{alice.id}/reset-2fa")
    assert r.status_code == 200 and r.json()["two_factor"] is False
    assert client.get("/api/auth/me").status_code == 401
    assert manager.get("/api/journal").json()[0]["summary"] == "Double authentification de alice réinitialisée"
    client, r = login(app)
    assert r.json()["step"] == "full"
    activate(client, alice.clock)
    monkeypatch.setenv("GALADRIEL_DATA", str(config.data))
    assert console(["reset-2fa", "alice"]) == 0
    assert "alice" in capsys.readouterr().out
    assert login(app)[1].json()["step"] == "full"
    assert console(["reset-2fa", "personne"]) == 2


def test_the_console_has_no_two_factor(config):
    web = create_console(config)
    paths = {p for p in web.openapi()["paths"] if "2fa" not in p}
    assert not [p for p in paths if re.search("totp|enroll|trust|security|recovery", p)]
    row, password = web.state.auth.create("gestion")
    client = TestClient(web)
    answer = client.post("/api/auth/login", json={"username": "gestion", "password": password}).json()
    assert "step" not in answer and answer["username"] == "gestion"
    assert "step" not in client.get("/api/auth/status").json()


# --- journal ---------------------------------------------------------------------------------------------------------


def test_the_journal_tells_what_happened_without_any_secret(app, alice):
    login(app, password="mauvais")
    login(app, "inconnue-tapee-par-erreur")
    code = alice.fresh()
    client = complete(app, alice, code)
    client.post("/api/auth/trust")
    client.post("/api/account/totp/disable", json={"password": PASSWORD})
    lines = journal(app)
    text_ = "\n".join(lines)
    for expected in (
        "Double authentification activée par alice",
        "Connexion refusée pour alice",
        "Connexion de alice depuis",
        "Appareil de confiance ajouté par alice",
        "Double authentification désactivée par alice",
    ):
        assert expected in text_, expected
    for secret in ("inconnue", code, alice.secret, PASSWORD, "mauvais", client.cookies[COOKIE], *alice.codes):
        assert secret not in text_


def test_a_refused_login_is_as_fast_for_an_unknown_account(app, alice, monkeypatch):
    """L'écriture au journal n'attend pas : sa durée dirait que le compte existe."""
    from app import hub

    monkeypatch.setattr(hub, "record", lambda *a: time.sleep(1.5))
    began = time.monotonic()
    assert login(app, password="mauvais")[1].status_code == 401
    assert time.monotonic() - began < 1.4


# --- la clé du serveur -----------------------------------------------------------------------------------------------


def restart(config, key):
    return create_app(Settings(data=config.data, totp_key=key))


def test_the_server_refuses_to_start_without_the_right_key(app, alice, config):
    app.state.hub.dispose()
    for key, message in (("", "manque"), ("1e" * 32, "ne correspond pas"), ("court", "invalide")):
        with pytest.raises(SystemExit, match=message) as e:
            restart(config, key)
        assert key == "" or key not in str(e.value)
    again = restart(config, KEY)
    assert login(again)[1].json() == {"step": "totp"}


def test_one_damaged_secret_does_not_stop_the_server(app, alice, config, clock):
    account(app, "bob", "reader")
    activate(login(app, "bob")[0], clock)
    with app.state.core.session() as s:  # le secret de bob recopié sur alice : illisible pour elle
        s.get(User, alice.id).totp_secret = s.scalar(select(User.totp_secret).where(User.username == "bob"))
    app.state.hub.dispose()
    again = start(config, clock)
    client, r = login(again)
    assert r.json() == {"step": "totp"}  # jamais ouvert sans code
    assert client.post("/api/auth/totp", json={"code": alice.fresh()}).json()["detail"] == "two_factor_unreadable"
    assert client.post("/api/auth/totp", json={"code": alice.codes[0]}).status_code == 200


def test_without_a_key_two_factor_is_not_offered(config):
    app = restart(config, "")
    account(app)
    client, r = login(app)
    assert r.json()["step"] == "full"
    assert client.get("/api/account/security").json()["available"] is False
    assert client.post("/api/account/totp/setup", json={"password": PASSWORD}).status_code == 409


# --- moteur local de GalWin ------------------------------------------------------------------------------------------


def test_the_local_engine_never_asks_a_code(settings):
    app = create_app(Settings(data=settings.data, role="editor", totp_key=KEY))
    account(app, totp_enabled_at=utcnow(), totp_secret="v1.x")  # même une base venue du serveur
    require(app)
    client, r = login(app)
    assert r.json()["step"] == "full" and client.get("/api/auth/me").status_code == 200
    assert client.get("/api/account/security").json()["available"] is False
    assert client.post("/api/account/totp/setup", json={"password": PASSWORD}).status_code == 409
    assert not journal(app)


def test_the_local_engine_starts_without_the_server_libraries(settings):
    code = f"""
import sys
class Absent:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in ("cryptography", "webauthn", "OpenSSL", "cbor2"):
            raise ModuleNotFoundError(name)
sys.meta_path.insert(0, Absent())
from pathlib import Path
from app.config import Settings
from app.main import create_app
app = create_app(Settings(data=Path({str(settings.data)!r}), role="editor"))
app.state.hub.dispose()
print("ok")
"""
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert r.stdout.strip() == "ok", r.stderr


# --- migration -------------------------------------------------------------------------------------------------------


def test_open_sessions_and_accounts_survive_the_migration(config):
    core = open_core(config)
    core.downgrade("4d7a9c1e6b52")
    token, now = "jeton-ouvert-avant", utcnow()
    dates = {"now": now, "end": now + timedelta(days=1)}
    with core.engine.begin() as c:
        c.execute(
            text(
                'INSERT INTO "user" (id, username, instance_id, profile, password_hash, must_change_password,'
                " created_at, notify_inbox) VALUES (7, 'alice', :i, 'owner', :h, 0, :now, 1)"
            ).bindparams(i=INSTANCE, h=hash_password(PASSWORD), now=now)
        )
        c.execute(
            text(
                "INSERT INTO auth_session (id, user_id, created_at, last_seen_at, expires_at, ends_at)"
                " VALUES (:id, 7, :now, :now, :end, :end)"
            ).bindparams(id=_sha256(token), **dates)
        )
    core.dispose()
    app = create_app(config)
    client = TestClient(app, cookies={COOKIE: token})
    assert client.get("/api/auth/me").json()["username"] == "alice"
    assert client.get("/api/auth/status").json()["step"] == "full"
    assert login(app)[1].json()["step"] == "full"


def test_the_core_schema_matches_its_migrations(tmp_path):
    db = Database(f"sqlite:///{tmp_path / 'core.db'}", "core")
    db.upgrade()
    db.check()
    db.downgrade("4d7a9c1e6b52")
    db.upgrade()
    db.check()
    db.dispose()


# --- appairage d'un PC GalWin ----------------------------------------------------------------------------------------


def pc(n: int) -> str:
    return from_bytes(bytes(31) + bytes([n]))


@pytest.fixture
def paired(app, alice):
    """Synchro activée ; renvoie la fonction d'appairage."""
    with app.state.core.session() as s:
        s.merge(SyncState(id=1, configured=True, server_device_id=pc(1)))
    client = complete(app, alice)
    assert client.put("/api/settings/sync", json={"enabled": True}).status_code == 200

    def pair(client, n=2, headers=None, **body):
        return client.post(
            "/api/sync/station/pair", json={"device_id": pc(n), "name": "Bureau", **body}, headers=headers
        )

    return client, pair


def test_pairing_needs_a_recent_code(app, alice, clock, paired):
    client, pair = paired
    clock.forward(minutes=11)
    r = pair(client)
    assert (r.status_code, r.json()["detail"]) == (403, "second_factor_required")
    # appareil de confiance : la connexion passe sans code, pas l'appairage
    client = trusting(app, alice)
    login(client)
    assert pair(client).json()["detail"] == "second_factor_required"
    r = pair(complete(app, alice))
    assert r.status_code == 200 and r.json()["token"]


def test_replacing_a_pc_reuses_the_session_without_another_code(app, alice, clock, paired):
    client, pair = paired
    assert pair(client).status_code == 200
    assert pair(client, 3).json()["detail"] == "station_exists"
    assert pair(client, 3, replace=True, password="faux").json()["detail"] == "invalid_password"
    clock.forward(minutes=5)
    assert pair(client, 3, replace=True, password=PASSWORD).status_code == 200
    clock.forward(minutes=6)
    r = pair(client, 4, replace=True, password=PASSWORD)
    assert r.json()["detail"] == "second_factor_required"


def test_replacing_a_pc_limits_the_password(app, alice, paired):
    client, pair = paired
    pair(client)
    answers = [pair(client, 3, replace=True, password="faux").status_code for _ in range(6)]
    assert answers == [403] * 5 + [429]


def test_a_station_token_goes_on_without_any_code(app, alice, clock, paired):
    client, pair = paired
    bearer = {"Authorization": f"Bearer {pair(client).json()['token']}"}
    clock.forward(days=40)
    assert pair(TestClient(app), headers=bearer).status_code == 200
    assert TestClient(app).get("/api/sync/station", headers=bearer).status_code == 200


def test_an_owner_without_two_factor_pairs_as_before(app, clock):
    account(app, "chef")
    with app.state.core.session() as s:
        s.merge(SyncState(id=1, configured=True, server_device_id=pc(1)))
    client, _ = login(app, "chef")
    client.put("/api/settings/sync", json={"enabled": True})
    assert client.post("/api/sync/station/pair", json={"device_id": pc(2), "name": "Bureau"}).status_code == 200


# --- étape d'activation ----------------------------------------------------------------------------------------------


def test_a_mandatory_second_factor_is_set_up_right_after_the_password(app, clock):
    account(app, "bob", "reader")
    require(app)
    client, r = login(app, "bob")
    assert r.json() == {"step": "enroll"}
    assert client.get("/api/auth/status").json()["step"] == "enroll"
    assert client.get("/api/library/summary").status_code == 401
    assert client.post("/api/auth/totp", json={"code": "123456"}).status_code == 401
    setup = client.post("/api/auth/enroll/setup").json()
    phone = Phone(clock, setup["secret"], [])
    pending = client.cookies[COOKIE]
    r = client.post("/api/auth/enroll/enable", json={"code": phone.code()})
    assert r.json()["step"] == "full" and len(r.json()["recovery_codes"]) == 10 and r.json()["two_factor"] is True
    assert client.cookies[COOKIE] != pending and client.get("/api/library/summary").status_code == 200
    assert TestClient(app, cookies={COOKIE: pending}).get("/api/auth/status").json()["step"] is None
    assert login(app, "bob")[1].json() == {"step": "totp"}


def test_authed_helper_still_opens_a_full_session(app):
    assert authed(app).get("/api/auth/me").status_code == 200
