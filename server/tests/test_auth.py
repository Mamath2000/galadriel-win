"""Comptes : connexion, mot de passe temporaire, propriétaire créé par la console, comptes limités à leur instance,
garde-fous, sessions, limitation des tentatives."""

import dataclasses
import re
import tomllib
from datetime import timedelta
from pathlib import Path

import pytest
from conftest import INSTANCE, PASSWORD, authed, make_instance, served
from fastapi.testclient import TestClient

from app.auth.api import COOKIE
from app.auth.limits import FailureLimiter, LoginLimits, ip_key
from app.auth.passwords import (
    common_passwords,
    hash_password,
    password_problem,
    temporary_password,
    verify_password,
)
from app.auth.service import AuthService, utcnow
from app.console.__main__ import main as console
from app.db.core import User
from app.main import create_app
from app.registry import Registry, RegistryError, open_core


@pytest.fixture
def app(settings):
    return create_app(settings)


@pytest.fixture
def anon(app):
    return TestClient(app)


def make_admin(app, username="alice"):
    """Crée un compte admin utilisable (mot de passe choisi), renvoie (client anonyme, identifiant)."""
    admin = authed(app, "owner")
    r = admin.post("/api/users", json={"username": username, "profile": "owner"})
    assert r.status_code == 201, r.text
    return admin, r.json()


def login(client, username, password):
    return client.post("/api/auth/login", json={"username": username, "password": password})


# --- mots de passe ----------------------------------------------------------------------------------------------


def test_hash_and_verify():
    stored = hash_password("un mot de passe assez long")
    assert stored.startswith("scrypt$")
    assert verify_password("un mot de passe assez long", stored)
    assert not verify_password("autre chose", stored)
    assert not verify_password("x", None) and not verify_password("x", "") and not verify_password("x", "scrypt$cassé")


def test_hashes_are_salted():
    assert hash_password("même mot de passe") != hash_password("même mot de passe")


def test_password_rules():
    assert password_problem("court", "alice") == "password_too_short"
    assert password_problem("Alice-Alice-Alice", "alice-alice-alice") == "password_same_as_username"
    assert password_problem("zz-un-bon-mot-de-passe", "alice", common=lambda: set()) is None
    assert password_problem("Abcdef123456", "alice", common=lambda: {"abcdef123456"}) == "password_too_common"


def test_the_breached_list_is_loaded():
    words = common_passwords()
    # la liste retient les mots de passe d'au moins 12 octets : quelques entrées non latines ont moins de 12 caractères
    assert len(words) > 50_000 and all(len(w.encode()) >= 12 for w in words)
    leaked = next(w for w in sorted(words) if len(w) >= 12)
    assert password_problem(leaked, "alice") == "password_too_common"


def test_temporary_passwords_are_random():
    assert temporary_password() != temporary_password() and len(temporary_password()) >= 16


# --- limitation des tentatives ------------------------------------------------------------------------------------


def test_failure_limiter_delays_double_then_forget():
    t = [0.0]
    lim = FailureLimiter(free=3, base_delay=2, max_delay=10, window=60, now=lambda: t[0])
    assert lim.fail("k") == 0 and lim.fail("k") == 0  # échecs gratuits
    assert lim.fail("k") == 2 and lim.check("k") == 2
    t[0] += 3
    assert lim.check("k") == 0 and lim.fail("k") == 4
    for _ in range(5):
        lim.fail("k")
    assert lim.check("k") <= 10  # plafonné
    t[0] += 1000
    assert lim.check("k") == 0 and len(lim) == 0  # oublié


def test_failure_limiter_evicts_junk_before_blocked_keys():
    lim = FailureLimiter(free=1, base_delay=100, max_delay=100, window=1000, capacity=3, now=lambda: 0.0)
    lim.fail("bloquée")
    for i in range(10):
        lim.fail(f"bidon{i}")
    assert len(lim) <= 3


def test_ip_keys():
    assert ip_key("203.0.113.9") == "203.0.113.9"
    assert ip_key("::ffff:203.0.113.9") == "203.0.113.9"
    assert ip_key("2001:db8:1:2:aaaa:bbbb:cccc:dddd") == ip_key("2001:db8:1:2::1") == "2001:db8:1:2::/64"
    assert ip_key(None) == "?"


def test_login_limits_per_pair_ip_and_account():
    t = [0.0]
    lim = LoginLimits(now=lambda: t[0])
    for _ in range(5):
        lim.failed("alice", "1.1.1.1")
    assert lim.wait("alice", "1.1.1.1") > 0
    assert lim.wait("alice", "2.2.2.2") == 0  # un autre client n'est pas touché
    lim.succeeded("alice", "1.1.1.1")
    assert lim.wait("alice", "1.1.1.1") == 0


# --- connexion ------------------------------------------------------------------------------------------------


def test_status_is_public_and_tells_about_a_fresh_install(anon):
    r = anon.get("/api/auth/status")
    assert r.status_code == 200
    assert r.json()["authenticated"] is False and r.json()["no_accounts"] is True
    assert r.json()["version"] is None


def test_status_gives_the_installed_version_once_signed_in(settings):
    pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
    expected = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["version"]
    assert authed(create_app(settings)).get("/api/auth/status").json()["version"] == expected


def run_console(settings, monkeypatch, capsys, *args: str) -> str:
    monkeypatch.setenv("GALADRIEL_DATA", str(settings.data))
    assert console(list(args)) == 0
    return capsys.readouterr().out


def test_an_instance_and_its_owner_come_from_the_console(settings, monkeypatch, capsys):
    out = run_console(
        settings, monkeypatch, capsys, "create-instance", "famille", "--name", "Famille", "--owner", "Alice",
        "--email", "Alice@Example.org",
    )  # fmt: skip
    password = re.search(r"Mot de passe :\s+(\S+)", out).group(1)
    assert "instance « Famille » créée" in out
    assert (settings.data / "instances" / "famille" / "state" / "galadriel.db").is_file()
    app = create_app(settings)

    # le propriétaire se connecte avec le mot de passe temporaire, qu'il doit remplacer avant tout
    alice = TestClient(app)
    me = login(alice, "ALICE", password).json()
    assert me["must_change_password"] is True and me["profile"] == "owner" and me["email"] == "alice@example.org"
    blocked = alice.get("/api/library/summary")
    assert blocked.status_code == 403 and blocked.json()["detail"] == "password_change_required"
    assert alice.post("/api/account/password", json={"new_password": "court"}).status_code == 422
    assert alice.post("/api/account/password", json={"new_password": "un-excellent-mot-de-passe-42"}).status_code == 200
    assert alice.get("/api/library/summary").status_code == 200
    assert [u["username"] for u in alice.get("/api/users").json()] == ["alice"]

    # récupération par la console : nouveau mot de passe temporaire, sessions fermées
    out = run_console(settings, monkeypatch, capsys, "reset-password", "alice")
    assert "Instance :       famille" in out
    assert alice.get("/api/auth/me").status_code == 401
    temp = re.search(r"Mot de passe :\s+(\S+)", out).group(1)
    assert login(TestClient(app), "alice", temp).json()["must_change_password"] is True
    assert "famille\tFamille\t1 compte(s)" in run_console(settings, monkeypatch, capsys, "list")


def test_the_console_refuses_bad_or_taken_names(settings, monkeypatch, capsys):
    monkeypatch.setenv("GALADRIEL_DATA", str(settings.data))
    assert console(["create-instance", "Avec Espace", "--owner", "bob"]) == 2
    assert console(["create-instance", "test", "--owner", "bob"]) == 2  # déjà inscrite
    run_console(settings, monkeypatch, capsys, "create-instance", "autre", "--owner", "bob")
    assert console(["create-instance", "encore", "--owner", "BOB"]) == 2  # identifiant de connexion déjà pris
    core = open_core(settings)
    assert Registry(core, settings.roots).get("encore") is None  # rien n'est créé sans propriétaire
    core.dispose()


@pytest.mark.parametrize("bad", ["a", "-x", "x-", "Majuscule", "avec_souligne", "x" * 33, "../evasion", ""])
def test_instance_ids_are_short_fixed_names(settings, bad):
    core = open_core(settings)
    with pytest.raises(RegistryError):
        Registry(core, settings.roots).create(bad)
    core.dispose()


def test_an_existing_folder_is_never_adopted(settings):
    (settings.instances / "orpheline").mkdir(parents=True)
    (settings.instances / "orpheline" / "photo.jpg").write_bytes(b"x")
    core = open_core(settings)
    with pytest.raises(RegistryError, match="pas vide"):
        Registry(core, settings.roots).create("orpheline")
    core.dispose()


def test_accounts_stay_in_their_instance(settings):
    make_instance(settings, "voisins")
    app = create_app(settings)
    here, there = served(app).auth, served(app, "voisins").auth
    admin_here = authed(app, "owner", "chez-moi")
    admin_there = authed(app, "owner", "chez-eux", instance="voisins")
    lucie, temp = there.create_user("lucie", None, "reader")

    # une seule page de connexion pour toutes les instances, mais une session ne vaut que dans la sienne
    assert login(TestClient(app), "lucie", temp).status_code == 200
    token = admin_here.cookies.get(COOKIE)
    assert here.session_user(token) is not None and there.session_user(token) is None
    # un compte d'une autre instance n'existe pas ici
    assert [u["username"] for u in admin_here.get("/api/users").json()] == ["chez-moi"]
    assert [u["username"] for u in admin_there.get("/api/users").json()] == ["chez-eux", "lucie"]
    for method, url in (
        ("PATCH", f"/api/users/{lucie.id}"),
        ("DELETE", f"/api/users/{lucie.id}"),
        ("POST", f"/api/users/{lucie.id}/send-link"),
    ):
        assert admin_here.request(method, url, json={"name": "x"}).status_code == 404, url
    # identifiant et adresse e-mail sont uniques sur tout le serveur
    assert admin_here.post("/api/users", json={"username": "Lucie", "profile": "reader"}).status_code == 409
    there.update_user(lucie.id, email="lucie@example.org", acting=lucie)
    r = admin_here.post("/api/users", json={"username": "lu", "email": "LUCIE@example.org", "profile": "reader"})
    assert r.status_code == 409 and r.json()["detail"] == "email_elsewhere"  # un partage, pas un second compte
    bob = admin_here.post("/api/users", json={"username": "bob", "email": "bob@example.org"}).json()["user"]
    assert bob["profile"] == "reader"  # le rôle qui a le moins de droits, sans précision
    r = admin_here.patch(f"/api/users/{bob['id']}", json={"email": "lucie@example.org"})
    assert r.status_code == 409 and r.json()["detail"] == "email_elsewhere"
    r = admin_here.post("/api/users", json={"username": "bob2", "email": "bob@example.org"})
    assert r.status_code == 409 and r.json()["detail"] == "email_taken"
    # l'identifiant et le rôle changés ensemble, l'identifiant étant pris ailleurs : un refus, pas une erreur
    r = admin_here.patch(f"/api/users/{bob['id']}", json={"username": "lucie", "profile": "operator"})
    assert r.status_code == 409 and r.json()["detail"] == "username_taken"


def test_the_status_names_the_instance_of_the_account(app, anon):
    assert anon.get("/api/auth/status").json()["instance"] is None
    assert authed(app, "reader").get("/api/auth/status").json()["instance"] == "Instance test"


def test_a_deleted_account_number_is_never_given_again(app):
    admin = authed(app, "owner")
    first = admin.post("/api/users", json={"username": "un", "profile": "reader"}).json()["user"]["id"]
    assert admin.delete(f"/api/users/{first}").status_code == 200
    again = admin.post("/api/users", json={"username": "deux", "profile": "reader"}).json()["user"]["id"]
    assert again > first


def test_login_sets_a_strict_http_only_cookie(app, anon):
    make_admin(app)
    admin = authed(app)
    temp = admin.post("/api/users", json={"username": "bob", "profile": "reader"}).json()["temporary_password"]
    r = login(anon, "bob", temp)
    cookie = r.headers["set-cookie"].lower()
    assert f"{COOKIE}=" in cookie and "httponly" in cookie and "samesite=strict" in cookie
    assert "secure" not in cookie.replace("samesite", "")  # http : pas d'attribut Secure
    assert "expires=" in cookie


def test_cookie_is_secure_when_forced_or_behind_https(settings):
    forced = create_app(dataclasses.replace(settings, cookie_secure=True))
    admin = authed(forced)
    temp = admin.post("/api/users", json={"username": "bob", "profile": "reader"}).json()["temporary_password"]
    r = login(TestClient(forced), "bob", temp)
    assert "secure" in r.headers["set-cookie"].lower().replace("samesite", "")


def test_bad_credentials_look_the_same_for_unknown_and_known_accounts(app, anon):
    make_admin(app, "alice")
    a = login(anon, "alice", "mauvais mot de passe")
    b = login(anon, "inconnu", "mauvais mot de passe")
    assert a.status_code == b.status_code == 401
    assert a.json() == b.json() == {"detail": "invalid_credentials"}
    assert COOKIE not in a.headers.get("set-cookie", "")


def test_too_many_failures_block_even_the_right_password(app, anon):
    _, created = make_admin(app, "alice")
    for _ in range(5):
        assert login(anon, "alice", "mauvais").status_code == 401
    r = login(anon, "alice", created["temporary_password"])
    assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1
    assert r.json()["detail"] == "too_many_attempts"


def test_logout_closes_the_session(app):
    c = authed(app, "reader")
    assert c.get("/api/auth/me").status_code == 200
    assert c.post("/api/auth/logout").status_code == 200
    c.cookies.clear()
    assert c.get("/api/auth/me").status_code == 401


def test_a_forged_or_unknown_cookie_is_refused(app, anon):
    anon.cookies.set(COOKIE, "pas-un-vrai-jeton")
    assert anon.get("/api/library/summary").status_code == 401


def test_cross_site_writes_are_refused(app):
    c = authed(app, "owner")
    r = c.put("/api/library/photos/abc/favorite", headers={"sec-fetch-site": "cross-site"})
    assert r.status_code == 403 and r.json()["detail"] == "cross_site"
    same = c.put("/api/library/photos/abc/favorite", headers={"sec-fetch-site": "same-origin"})
    assert same.status_code != 403


def test_the_client_address_is_only_trusted_from_the_declared_proxy(settings):
    # TestClient se présente avec l'adresse « testclient » : on la déclare proxy de confiance
    trusted = create_app(dataclasses.replace(settings, trust_proxy="testclient"))
    TestClient(trusted).post(
        "/api/auth/login", json={"username": "x", "password": "y"}, headers={"x-forwarded-for": "198.51.100.7"}
    )
    assert "198.51.100.7" in trusted.state.auth.limits.ip._entries
    # sans proxy déclaré, l'en-tête est ignoré : un client ne peut pas choisir l'adresse sur laquelle on le compte
    plain = create_app(settings)
    TestClient(plain).post(
        "/api/auth/login", json={"username": "x", "password": "y"}, headers={"x-forwarded-for": "198.51.100.7"}
    )
    assert "198.51.100.7" not in plain.state.auth.limits.ip._entries


# --- sessions -------------------------------------------------------------------------------------------------


def regular_user(app):
    """Un compte ordinaire (viewer) déjà en base, pour ouvrir des sessions à date choisie."""
    authed(app, "reader")
    with app.state.core.session() as s:
        return s.query(User).filter(User.username == "test-reader").one()


def test_session_idle_timeout_and_background_refresh(app):
    t = [utcnow()]
    timed = AuthService(app.state.core, INSTANCE, idle_hours=12, max_days=7, now=lambda: t[0])
    user = regular_user(app)

    tok = timed.open_session(user, "1.1.1.1", None)
    assert timed.session_user(tok) is not None
    t[0] += timedelta(hours=11)
    assert timed.session_user(tok) is not None  # une utilisation repousse l'inactivité
    t[0] += timedelta(hours=11)
    assert timed.session_user(tok) is not None  # 22 h après l'ouverture, mais 11 h après la dernière utilisation
    t[0] += timedelta(hours=13)
    assert timed.session_user(tok) is None  # 13 h sans utilisation : fermée

    # un rafraîchissement de fond ne repousse rien
    tok = timed.open_session(user, "1.1.1.1", None)
    t[0] += timedelta(hours=6)
    assert timed.session_user(tok, background=True) is not None
    t[0] += timedelta(hours=7)
    assert timed.session_user(tok) is None

    # fin absolue : même utilisée sans cesse, une session s'arrête 7 jours après l'ouverture
    tok = timed.open_session(user, "1.1.1.1", None)
    for _ in range(8):
        t[0] += timedelta(hours=23)
        timed.session_user(tok)
    assert timed.session_user(tok) is None


def test_list_and_close_own_sessions(app):
    admin, created = make_admin(app, "alice")
    other = TestClient(app)
    login(other, "alice", created["temporary_password"])
    other.post("/api/account/password", json={"new_password": "un-excellent-mot-de-passe-42"})
    second = TestClient(app)
    login(second, "alice", "un-excellent-mot-de-passe-42")
    sessions = second.get("/api/account/sessions").json()
    assert len(sessions) == 2 and sum(s["current"] for s in sessions) == 1
    mine = next(s for s in sessions if s["current"])
    assert "id" in mine and "ip" in mine and "user_agent" in mine
    theirs = next(s for s in sessions if not s["current"])
    assert second.delete(f"/api/account/sessions/{theirs['id']}").status_code == 200
    assert len(second.get("/api/account/sessions").json()) == 1
    assert second.delete(f"/api/account/sessions/{theirs['id']}").status_code == 404


def test_one_cannot_close_the_session_of_someone_else(app):
    a = authed(app, "reader", "viewer-a")
    b = authed(app, "reader", "viewer-b")
    victim = b.get("/api/account/sessions").json()[0]["id"]
    assert a.delete(f"/api/account/sessions/{victim}").status_code == 404
    assert b.get("/api/auth/me").status_code == 200


# --- comptes -------------------------------------------------------------------------------------------------


def test_only_admins_manage_accounts(app):
    viewer = authed(app, "reader")
    assert viewer.get("/api/users").status_code == 403
    assert viewer.post("/api/users", json={"username": "x1", "profile": "reader"}).status_code == 403
    admin = authed(app, "owner")
    assert admin.post("/api/users", json={"username": "x1", "profile": "reader"}).status_code == 201


@pytest.mark.parametrize("bad", ["a", "avec espace", "", "x" * 70, "é-accent"])
def test_invalid_usernames(app, bad):
    r = authed(app, "owner").post("/api/users", json={"username": bad, "profile": "reader"})
    assert r.status_code == 422, bad


def test_unknown_profiles_and_bad_emails_are_refused(app):
    admin = authed(app, "owner")
    assert admin.post("/api/users", json={"username": "bob", "profile": "superadmin"}).status_code == 422
    assert admin.post("/api/users", json={"username": "bob", "profile": "nimporte"}).status_code == 422
    assert admin.post("/api/users", json={"username": "bob", "email": "pas-une-adresse"}).status_code == 422
    uid = admin.post("/api/users", json={"username": "bob", "profile": "reader"}).json()["user"]["id"]
    assert admin.patch(f"/api/users/{uid}", json={"profile": "superadmin"}).status_code == 422
    assert admin.patch(f"/api/users/{uid}", json={"email": "bob@example.org"}).json()["email"] == "bob@example.org"
    assert admin.patch(f"/api/users/{uid}", json={"email": ""}).json()["email"] is None


def test_usernames_are_unique_ignoring_case(app):
    admin = authed(app, "owner")
    assert admin.post("/api/users", json={"username": "Bob", "profile": "reader"}).status_code == 201
    assert admin.post("/api/users", json={"username": "bOb", "profile": "reader"}).status_code == 409


def test_cannot_delete_oneself_nor_the_last_owner(app):
    admin = authed(app, "owner")
    me = admin.get("/api/auth/me").json()
    assert admin.delete(f"/api/users/{me['id']}").json()["detail"] == "cannot_delete_self"
    # le seul admin ne peut pas être rétrogradé
    assert admin.patch(f"/api/users/{me['id']}", json={"profile": "reader"}).json()["detail"] == "last_owner"
    # avec un deuxième admin, on peut supprimer l'autre
    second = admin.post("/api/users", json={"username": "second", "profile": "owner"}).json()["user"]
    assert admin.delete(f"/api/users/{second['id']}").status_code == 200
    # un viewer se supprime sans condition ; le dernier admin reste protégé même par un autre admin
    viewer = admin.post("/api/users", json={"username": "lecteur", "profile": "reader"}).json()["user"]
    assert admin.delete(f"/api/users/{viewer['id']}").status_code == 200
    assert admin.delete("/api/users/99999").status_code == 404


def test_changing_a_profile_logs_the_user_out(app):
    admin = authed(app, "owner")
    target = authed(app, "reader", "cible")
    uid = target.get("/api/auth/me").json()["id"]
    assert admin.patch(f"/api/users/{uid}", json={"profile": "owner"}).status_code == 200
    assert target.get("/api/auth/me").status_code == 401


def test_users_list_never_exposes_secrets(app):
    admin = authed(app, "owner")
    text = admin.get("/api/users").text
    assert "password_hash" not in text and "scrypt" not in text


def test_change_password_needs_the_current_one_and_closes_other_sessions(app):
    admin, created = make_admin(app, "alice")
    first = TestClient(app)
    login(first, "alice", created["temporary_password"])
    first.post("/api/account/password", json={"new_password": "premier-mot-de-passe-solide"})
    second = TestClient(app)
    login(second, "alice", "premier-mot-de-passe-solide")
    wrong = second.post(
        "/api/account/password", json={"current_password": "faux", "new_password": "deuxieme-mot-de-passe-solide"}
    )
    assert wrong.status_code == 403 and wrong.json()["detail"] == "invalid_credentials"
    ok = second.post(
        "/api/account/password",
        json={"current_password": "premier-mot-de-passe-solide", "new_password": "deuxieme-mot-de-passe-solide"},
    )
    assert ok.status_code == 200
    assert second.get("/api/auth/me").status_code == 200  # la session qui change reste ouverte
    assert first.get("/api/auth/me").status_code == 401  # les autres sont fermées
    assert login(TestClient(app), "alice", "premier-mot-de-passe-solide").status_code == 401
    assert login(TestClient(app), "alice", "deuxieme-mot-de-passe-solide").status_code == 200


def test_a_new_password_cannot_be_the_username_or_a_leaked_one(app):
    admin, created = make_admin(app, "alice-martin")
    c = TestClient(app)
    login(c, "alice-martin", created["temporary_password"])
    same = c.post("/api/account/password", json={"new_password": "Alice-Martin"})
    assert same.status_code == 422 and same.json()["detail"] == "password_same_as_username"
    short = c.post("/api/account/password", json={"new_password": "court"})
    assert short.status_code == 422 and short.json()["detail"] == "password_too_short"
    leaked = next(w for w in sorted(common_passwords()) if len(w) == 12)
    r = c.post("/api/account/password", json={"new_password": leaked})
    assert r.status_code == 422 and r.json()["detail"] == "password_too_common"
    assert c.post("/api/account/password", json={"new_password": "x" * 20 + "-ok-ok"}).status_code == 200


def test_password_hash_never_leaves_the_server(app):
    admin, created = make_admin(app, "alice")
    assert "hash" not in str(created)
    c = TestClient(app)
    r = login(c, "alice", created["temporary_password"])
    assert "hash" not in r.text
    assert PASSWORD not in r.text
