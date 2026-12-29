"""Console web « Gestion des instances » (homelab#457) : garde, gestionnaires, instances, occupation, journal."""

import json
import re
import threading

import pytest
from conftest import PASSWORD, make_scan
from fastapi.testclient import TestClient

from app.auth.api import COOKIE as INSTANCE_COOKIE
from app.auth.passwords import hash_password
from app.config import Settings
from app.console.__main__ import main as console
from app.console.app import PUBLIC, create_app
from app.console.managers import COOKIE
from app.db.core import Manager, User
from app.main import create_app as create_galadriel
from app.registry import open_core
from app.usage import tree_size


@pytest.fixture
def blank(tmp_path) -> Settings:
    """Un serveur neuf : aucune instance, aucun gestionnaire."""
    return Settings(data=tmp_path / "data")


@pytest.fixture
def app(blank):
    return create_app(blank)


@pytest.fixture
def manager(app) -> TestClient:
    """Gestionnaire connecté, mot de passe déjà choisi."""
    auth = app.state.auth
    row, _ = auth.create("mathieu", "Mathieu")
    with app.state.core.session() as s:
        row = s.get(Manager, row.id)
        row.password_hash, row.must_change_password = hash_password(PASSWORD), False
    client = TestClient(app)
    client.cookies.set(COOKIE, auth.open_session(row, "testclient", "pytest"))
    return client


def create(client: TestClient, instance_id="famille", owner="alice", **extra):
    body = {"id": instance_id, "name": "Famille Martin", "owner": owner, **extra}
    return client.post("/api/instances", json=body)


def login(client: TestClient, username: str, secret: str):
    return client.post("/api/auth/login", json={"username": username, "password": secret})


def run(blank, monkeypatch, capsys, *args: str) -> str:
    monkeypatch.setenv("GALADRIEL_DATA", str(blank.data))
    assert console(list(args)) == 0
    return capsys.readouterr().out


# --- garde ---------------------------------------------------------------------------------------------------------


def test_every_route_but_the_public_ones_needs_a_session(app):
    anonymous = TestClient(app)
    checked = 0
    for path, item in app.openapi()["paths"].items():
        for method in item:
            url = path.replace("{user_id}", "1").replace("{instance_id}", "x").replace("{session_id}", "y")
            r = anonymous.request(method.upper(), url)
            if (method.upper(), path) in PUBLIC:
                assert r.status_code != 401, (method, path)
            else:
                assert r.status_code == 401, (method, path, r.status_code)
                checked += 1
    assert checked >= 9


def test_the_console_starts_without_any_instance_and_says_it_has_no_manager(app):
    status = TestClient(app).get("/api/auth/status").json()
    assert status["authenticated"] is False and status["no_accounts"] is True


def test_the_api_description_is_not_published(app):
    anonymous = TestClient(app)
    assert [anonymous.get(p).status_code for p in ("/docs", "/redoc", "/openapi.json")] == [404, 404, 404]


def test_a_write_from_another_site_is_refused(manager):
    r = manager.post("/api/instances", json={}, headers={"sec-fetch-site": "cross-site"})
    assert r.status_code == 403 and r.json()["detail"] == "cross_site"


# --- gestionnaires -------------------------------------------------------------------------------------------------


def test_a_manager_comes_from_the_command_line_and_replaces_the_temporary_password(app, blank, monkeypatch, capsys):
    out = run(blank, monkeypatch, capsys, "create-manager", "Mathieu")
    temporary = re.search(r"Mot de passe :\s+(\S+)", out).group(1)
    client = TestClient(app)
    r = login(client, "mathieu", temporary)
    assert r.status_code == 200 and r.json()["must_change_password"] is True
    assert r.json()["profile"] == "manager"
    blocked = client.get("/api/instances")
    assert blocked.status_code == 403 and blocked.json()["detail"] == "password_change_required"
    assert client.post("/api/account/password", json={"new_password": PASSWORD}).status_code == 200
    assert client.get("/api/instances").status_code == 200

    # récupération : nouveau mot de passe, session fermée
    out = run(blank, monkeypatch, capsys, "reset-manager", "mathieu")
    assert client.get("/api/instances").status_code == 401
    assert login(client, "mathieu", PASSWORD).status_code == 401
    assert login(client, "mathieu", re.search(r"Mot de passe :\s+(\S+)", out).group(1)).status_code == 200


def test_the_first_manager_is_created_on_screen_and_only_once(app):
    client = TestClient(app)
    body = {"username": "Mathieu", "name": "Mathieu", "password": PASSWORD}
    r = client.post("/api/auth/setup", json=body)
    assert r.status_code == 201 and r.json()["username"] == "mathieu"
    assert r.json()["must_change_password"] is False
    assert client.get("/api/instances").status_code == 200  # connecté d'emblée

    other = TestClient(app)
    again = other.post("/api/auth/setup", json={**body, "username": "intrus"})
    assert again.status_code == 409 and again.json()["detail"] == "setup_done"
    assert other.get("/api/instances").status_code == 401


def test_the_setup_refuses_a_weak_password_and_another_site(app):
    client = TestClient(app)
    weak = client.post("/api/auth/setup", json={"username": "mathieu", "password": "court"})
    assert weak.status_code == 422 and weak.json()["detail"] == "password_too_short"
    body = {"username": "mathieu", "password": PASSWORD}
    cross = client.post("/api/auth/setup", json=body, headers={"sec-fetch-site": "cross-site"})
    form = client.post("/api/auth/setup", content=json.dumps(body), headers={"content-type": "text/plain"})
    assert cross.status_code == 403 and form.status_code in (403, 422)
    assert app.state.auth.count_accounts() == 0


def test_two_managers_cannot_share_a_username(app, blank, monkeypatch, capsys):
    run(blank, monkeypatch, capsys, "create-manager", "mathieu")
    assert console(["create-manager", "MATHIEU"]) == 2
    assert "username_taken" in capsys.readouterr().err


def test_manager_and_instance_accounts_do_not_open_each_other(app, blank, manager):
    """Même identifiant des deux côtés : ni mot de passe, ni cookie, ni session ne passent de l'un à l'autre."""
    assert COOKIE != INSTANCE_COOKIE  # un cookie ne dépend pas du port : même nom = déconnexion mutuelle
    temporary = create(manager, owner="mathieu").json()["temporary_password"]
    assert login(TestClient(app), "mathieu", temporary).status_code == 401

    galadriel = create_galadriel(Settings(data=blank.data))
    assert login(TestClient(galadriel), "mathieu", PASSWORD).status_code == 401
    owner = TestClient(galadriel)
    assert login(owner, "mathieu", temporary).status_code == 200

    crossed = TestClient(app)
    crossed.cookies.set(COOKIE, owner.cookies.get(INSTANCE_COOKIE))
    assert crossed.get("/api/instances").status_code == 401
    crossed = TestClient(galadriel)
    crossed.cookies.set(INSTANCE_COOKIE, manager.cookies.get(COOKIE))
    assert crossed.get("/api/library/summary").status_code == 401


# --- instances -----------------------------------------------------------------------------------------------------


def test_create_an_instance_and_its_owner(manager, blank):
    r = create(manager, owner="Alice", owner_name="Alice Martin", email="Alice@Example.org")
    assert r.status_code == 201, r.text
    made = r.json()
    assert made["id"] == "famille" and made["owner"]["username"] == "alice"
    base = blank.instances / "famille"
    assert {d.name for d in base.iterdir()} == {"library", "archive", "state"}
    assert (blank.data / "inbox" / "famille").is_dir()  # hors du dossier de l'instance (homelab#471)
    assert (blank.data / "inbox" / "famille" / ".atelier").is_dir()  # l'atelier y est (homelab#507)
    assert (base / "state" / "galadriel.db").is_file()

    (row,) = manager.get("/api/instances").json()["instances"]
    assert (row["name"], row["accounts"], row["photos"]) == ("Famille Martin", 1, 0)
    (owner,) = row["owners"]
    assert owner["email"] == "alice@example.org" and owner["last_login_at"] is None
    assert "password" not in str(row).replace("must_change_password", "")

    # le propriétaire se connecte à Galadriel, pas à la console
    galadriel = TestClient(create_galadriel(Settings(data=blank.data)))
    assert login(galadriel, "alice", made["temporary_password"]).status_code == 200


@pytest.mark.parametrize(
    ("body", "status", "detail"),
    [
        ({"instance_id": "Famille"}, 422, "identifiant invalide"),
        ({"instance_id": "../x"}, 422, "identifiant invalide"),
        ({"instance_id": "famille"}, 409, "existe déjà"),
        ({"instance_id": "autre", "owner": "alice"}, 409, "username_taken"),
        ({"instance_id": "autre", "owner": "bob", "email": "alice@example.org"}, 409, "email_taken"),
        ({"instance_id": "autre", "owner": "bob", "email": "pas-une-adresse"}, 422, "invalid_email"),
        ({"instance_id": "autre", "owner": "!"}, 422, "invalid_username"),
    ],
)
def test_a_refused_creation_leaves_nothing_behind(manager, blank, body, status, detail):
    assert create(manager, email="alice@example.org").status_code == 201
    r = create(manager, **{"owner": "bob", **body})
    assert r.status_code == status and detail in r.json()["detail"], r.text
    assert [i["id"] for i in manager.get("/api/instances").json()["instances"]] == ["famille"]
    assert [d.name for d in blank.instances.iterdir()] == ["famille"]


def test_rename_changes_the_name_never_the_identifier(manager, blank):
    create(manager)
    assert manager.patch("/api/instances/famille", json={"name": " Les Martin "}).json() == {
        "id": "famille",
        "name": "Les Martin",
        "disabled": False,
    }
    assert (blank.instances / "famille").is_dir()
    assert manager.patch("/api/instances/famille", json={"name": " "}).status_code == 422
    assert manager.patch("/api/instances/inconnue", json={"name": "x"}).status_code == 404


def test_an_owner_gets_no_temporary_password_from_the_console(manager):
    made = create(manager).json()
    url = f"/api/instances/famille/owners/{made['owner']['id']}/reset-password"
    assert manager.post(url).status_code == 404


def test_owner_name_and_email_change_never_the_username(manager, blank):
    made = create(manager, email="alice@example.org").json()
    create(manager, "autre", owner="bob", email="bob@example.org")
    url = f"/api/instances/famille/owners/{made['owner']['id']}"
    r = manager.patch(url, json={"name": "Alice M.", "email": "New@example.org", "username": "mallory"})
    assert r.status_code == 200, r.text
    assert (r.json()["username"], r.json()["name"], r.json()["email"]) == ("alice", "Alice M.", "new@example.org")
    assert manager.patch(url, json={"email": "bob@example.org"}).json()["detail"] == "email_taken"
    assert manager.patch(url.replace("famille", "autre"), json={"name": "x"}).status_code == 404


def test_a_disabled_instance_is_closed_and_comes_back(manager, app, blank):
    made = create(manager).json()
    server = create_galadriel(Settings(data=blank.data))
    alice = TestClient(server)
    login(alice, "alice", made["temporary_password"])
    assert alice.get("/api/auth/me").status_code == 200

    assert manager.patch("/api/instances/famille", json={"disabled": True}).json()["disabled"] is True
    assert manager.get("/api/instances").json()["instances"][0]["disabled"] is True
    assert alice.get("/api/auth/me").status_code == 401
    r = login(TestClient(server), "alice", made["temporary_password"])
    assert r.status_code == 403 and r.json()["detail"] == "instance_disabled"
    assert login(TestClient(server), "alice", "mauvais mot de passe").status_code == 401

    manager.patch("/api/instances/famille", json={"disabled": False})
    assert login(TestClient(server), "alice", made["temporary_password"]).status_code == 200


def delete(client, instance_id="famille", confirm=""):
    return client.request("DELETE", f"/api/instances/{instance_id}", json={"confirm": confirm})


def test_delete_needs_a_disabled_instance_and_moves_the_files_aside(manager, app, blank):
    create(manager)
    (blank.instances / "famille" / "library" / "a.jpg").write_bytes(b"x")
    (blank.data / "inbox" / "famille" / "b.dng").write_bytes(b"y")
    assert manager.get("/api/instances/famille/content").json() == {"files": 2}
    assert delete(manager, confirm="famille").json()["detail"] == "instance_not_disabled"

    manager.patch("/api/instances/famille", json={"disabled": True})
    assert delete(manager).json()["detail"] == "confirmation_required"
    r = delete(manager, confirm="famille")
    assert r.status_code == 200, r.text
    aside = r.json()["moved_to"]  # mis de côté dans chaque racine : elles peuvent être sur des disques différents
    assert (blank.instances / aside / "library" / "a.jpg").read_bytes() == b"x"
    assert (blank.inbox / aside / "b.dng").read_bytes() == b"y"
    assert not (blank.instances / "famille").exists()
    assert manager.get("/api/instances").json()["instances"] == []
    with app.state.core.session() as s:
        assert s.query(User).count() == 0
    # l'identifiant, le compte et le dossier sont libres à nouveau
    assert create(manager).status_code == 201


def test_a_disabled_instance_is_still_backed_up(manager, blank, monkeypatch, capsys):
    create(manager)
    manager.patch("/api/instances/famille", json={"disabled": True})
    out = run(blank, monkeypatch, capsys, "backup-prepare", "--instance", "famille", "--wait", "1")
    assert '"frozen": true' in out
    assert delete(manager).json()["detail"] == "backup_in_progress"
    run(blank, monkeypatch, capsys, "backup-release", "--instance", "famille")
    assert delete(manager).status_code == 200


def test_an_empty_instance_is_deleted_without_typing_its_name(manager):
    create(manager)
    manager.patch("/api/instances/famille", json={"disabled": True})
    assert delete(manager).status_code == 200


# --- occupation ----------------------------------------------------------------------------------------------------


def test_usage_is_measured_in_the_background(manager, app, blank):
    create(manager)
    first = manager.get("/api/instances").json()
    assert first["disks"][0]["total"] > 0
    # même si la mesure se termine avant la réponse : une taille absente est toujours annoncée comme à venir
    assert first["instances"][0]["size"] is None and first["measuring"] is True
    app.state.hosting.usage.wait()
    library = blank.instances / "famille" / "library"
    make_scan(library / "a.jpg")
    try:
        (library / "lien").symlink_to(blank.data)  # jamais suivi
    except OSError:
        pytest.skip("lien symbolique refusé (Windows sans mode développeur) : vérifié sur dev-hub")
    app.state.hosting.usage._measures.clear()
    manager.get("/api/instances")
    app.state.hosting.usage.wait()
    last = manager.get("/api/instances").json()
    (row,) = last["instances"]
    assert last["measuring"] is False
    assert row["size"] >= (library / "a.jpg").stat().st_size and row["measured_at"]
    assert tree_size(blank.data / "absent") == 0


def test_an_unreadable_instance_does_not_break_the_list(manager, blank):
    create(manager)
    (blank.instances / "famille" / "state" / "galadriel.db").write_bytes(b"pas une base" * 100)
    for side in ("-wal", "-shm"):
        (blank.instances / "famille" / "state" / f"galadriel.db{side}").unlink(missing_ok=True)
    r = manager.get("/api/instances")
    assert r.status_code == 200 and r.json()["instances"][0]["photos"] is None


# --- journal -------------------------------------------------------------------------------------------------------


def test_the_journal_names_who_did_what_without_any_secret(manager, blank, monkeypatch, capsys):
    made = create(manager).json()
    manager.patch("/api/instances/famille", json={"name": "Martin"})
    manager.patch("/api/instances/famille", json={"name": "Martin"})  # sans changement : rien au journal
    run(blank, monkeypatch, capsys, "reset-password", "alice")
    events = manager.get("/api/journal").json()
    assert [(e["kind"], e["manager"]) for e in events] == [
        ("password_reset", None),
        ("instance_renamed", "mathieu"),
        ("instance_created", "mathieu"),
    ]
    assert made["temporary_password"] not in str(events)


# --- démarrage -----------------------------------------------------------------------------------------------------


def test_both_applications_can_open_a_new_core_base_at_the_same_time(blank):
    errors = []

    def start():
        try:
            open_core(blank).dispose()
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=start) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    core = open_core(blank)
    with core.session() as s:
        assert s.query(User).count() == 0
    core.dispose()


def test_the_page_is_served_at_the_root(blank, tmp_path, monkeypatch):
    static = tmp_path / "static"
    (static / "assets").mkdir(parents=True)
    (static / "console.html").write_text("<title>Console</title>")
    (static / "assets" / "a.js").write_text("1")
    monkeypatch.setenv("GALADRIEL_CONSOLE_STATIC", str(static))
    anonymous = TestClient(create_app(blank))
    page = anonymous.get("/")
    assert "Console" in page.text and page.headers["cache-control"] == "no-cache"
    assert anonymous.get("/assets/a.js").status_code == 200
    assert anonymous.get("/api/instances").status_code == 401
