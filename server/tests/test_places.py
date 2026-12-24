"""Emplacements du serveur : données de la console, instances, boîtes d'arrivée et archives, chacun sur son disque ; et
les réglages de la console qui remplacent des variables d'environnement."""

import json
import os
import threading

import pytest
from conftest import INSTANCE, PASSWORD, make_instance
from fastapi.testclient import TestClient

from app import server_settings
from app.config import Settings
from app.console.__main__ import main as console
from app.console.app import create_app as create_console
from app.library.job import ScanSlots
from app.mail.config import MailSettings
from app.mail.queue import mail_enabled
from app.main import create_app
from app.registry import Registry, RegistryError, open_core
from app.server_settings import Values

PLACES = ("CONSOLE_DATA", "INSTANCES", "INBOX", "ARCHIVES", "CONSOLE_SECRETS")


@pytest.fixture
def server(tmp_path, monkeypatch) -> Settings:
    """Un serveur réglé comme dans le compose : une variable par emplacement, pas de racine unique."""
    monkeypatch.delenv("GALADRIEL_DATA", raising=False)
    for name in PLACES:
        monkeypatch.setenv(f"GALADRIEL_{name}", str(tmp_path / name.lower()))
    return Settings.from_env()


@pytest.fixture
def web(server):
    app = create_console(
        server, mail=MailSettings(host="smtp", sender="a@example.org", public_url="https://env.example")
    )
    client = TestClient(app)
    body = {"username": "gestion", "password": PASSWORD}
    assert client.post("/api/auth/setup", json=body).status_code == 201
    return client


def create(web, instance_id="famille", owner="alice"):
    return web.post("/api/instances", json={"id": instance_id, "name": "Famille", "owner": owner})


def test_each_place_has_its_own_variable(server, tmp_path):
    assert server.core_db == tmp_path / "console_data" / "core.db"
    assert server.geonames == tmp_path / "console_data" / "geonames"
    paths = make_instance(server)
    assert paths.library == tmp_path / "instances" / INSTANCE / "library"
    assert paths.state == tmp_path / "instances" / INSTANCE / "state"
    assert paths.inbox == tmp_path / "inbox" / INSTANCE and paths.atelier == paths.inbox / ".atelier"
    assert paths.archive == tmp_path / "archives" / INSTANCE and paths.archive.is_dir()
    assert not (paths.root / "archive").exists()


def test_without_any_variable_the_places_are_side_by_side(tmp_path, monkeypatch):
    for name in ("DATA", *PLACES):
        monkeypatch.delenv(f"GALADRIEL_{name}", raising=False)
    monkeypatch.chdir(tmp_path)
    s = Settings.from_env()
    here = tmp_path.resolve()
    assert (s.console_data, s.instances, s.inbox, s.archives, s.console_secrets) == tuple(
        here / n for n in ("data", "instances", "inbox", "archives", "secrets")
    )


def test_the_single_root_of_galwin_keeps_its_layout(tmp_path):
    s = Settings(data=tmp_path)
    assert s.core_db == tmp_path / "console" / "core.db" and s.geonames == tmp_path / "shared" / "geonames"
    assert make_instance(s).archive == tmp_path / "instances" / INSTANCE / "archive"


@pytest.mark.skipif(not hasattr(os, "getuid") or os.getuid() == 0, reason="droits POSIX, hors root")
def test_a_place_that_cannot_be_written_stops_the_start_and_is_named(server):
    server.archives.mkdir()
    server.archives.chmod(0o500)
    try:
        for start in (create_console, create_app):
            with pytest.raises(SystemExit, match="GALADRIEL_ARCHIVES : .*archives"):
                start(server)
    finally:
        server.archives.chmod(0o700)


def test_an_archive_already_there_is_never_adopted(server):
    (server.archives / "famille").mkdir(parents=True)
    (server.archives / "famille" / "a.dng").write_bytes(b"x")
    core = open_core(server)
    try:
        with pytest.raises(RegistryError, match="n'est pas vide"):
            Registry(core, server.roots).create("famille")
    finally:
        core.dispose()


def test_folders_chosen_by_path_may_already_hold_photos(server, tmp_path, monkeypatch):
    """Installation de GalWin : boîte d'arrivée et archive choisies par l'utilisateur, souvent déjà remplies."""
    kept = []
    for name in ("INBOX", "ARCHIVE"):
        folder = tmp_path / f"choisi-{name.lower()}"
        folder.mkdir()
        kept.append(folder / "a.dng")
        kept[-1].write_bytes(b"x")
        monkeypatch.setenv(f"GALADRIEL_{name}_FAMILLE", str(folder))
    core = open_core(server)
    try:
        registry = Registry(core, server.roots)
        registry.create("famille")
        assert registry.get("famille") is not None
        assert all(f.read_bytes() == b"x" for f in kept)
        # le dossier de l'instance, lui, n'est jamais adopté
        (server.instances / "autre" / "state").mkdir(parents=True)
        with pytest.raises(RegistryError, match="n'est pas vide"):
            registry.create("autre")
    finally:
        core.dispose()


def test_an_instance_whose_archive_disk_is_missing_is_not_served(server):
    make_instance(server).archive.rmdir()
    app = create_app(server)
    assert app.state.hub.get(INSTANCE) is None
    assert not (server.archives / INSTANCE).exists()  # rien n'est recréé à côté du disque


def test_deletion_stays_on_each_disk(web, server):
    assert create(web).status_code == 201
    for root, name in ((server.instances, "library/a.jpg"), (server.inbox, "b.dng"), (server.archives, "c.dng")):
        (root / "famille" / name).write_bytes(b"x")
    assert web.get("/api/instances/famille/content").json() == {"files": 3}
    web.patch("/api/instances/famille", json={"disabled": True})
    r = web.request("DELETE", "/api/instances/famille", json={"confirm": "famille"})
    aside = r.json()["moved_to"]
    assert (server.instances / aside / "library" / "a.jpg").is_file()
    assert (server.inbox / aside / "b.dng").is_file() and (server.archives / aside / "c.dng").is_file()
    assert not any((root / "famille").exists() for root in server.roots.all())
    assert create(web).status_code == 201


def test_a_failed_deletion_puts_everything_back(web, server, monkeypatch):
    create(web)
    web.patch("/api/instances/famille", json={"disabled": True})
    rename = os.rename

    def refuse(src, dst):
        if "archives" in str(src):
            raise OSError("disque en lecture seule")
        rename(src, dst)

    monkeypatch.setattr("app.console.hosting.os.rename", refuse)
    with pytest.raises(OSError):
        web.request("DELETE", "/api/instances/famille", json={"confirm": ""})
    assert all((root / "famille").is_dir() for root in server.roots.all())
    assert [i["id"] for i in web.get("/api/instances").json()["instances"]] == ["famille"]


def test_a_shared_disk_is_counted_once(web):
    (disk,) = web.get("/api/instances").json()["disks"]
    assert disk["holds"] == ["instances", "inbox", "archives"] and disk["total"] > 0


def test_the_backup_sends_the_archive_from_its_own_root(server, capsys):
    make_instance(server)
    assert console(["instances", "--json"]) == 0
    (item,) = json.loads(capsys.readouterr().out)
    assert item["root"] == f"instances/{INSTANCE}" and item["include"] == ["library", "state"]
    assert [e["path"] for e in item["extra"]] == [f"inbox/{INSTANCE}", f"archives/{INSTANCE}"]


# --- réglages de la console ------------------------------------------------------------------------------------------


def test_the_public_url_of_the_screen_replaces_the_one_of_the_environment(web, server):
    before = web.get("/api/settings").json()
    assert (before["public_url"], before["default_public_url"]) == ("", "https://env.example")
    r = web.put("/api/settings", json={"public_url": " https://photos.example/ ", "max_scans": 2})
    assert r.status_code == 200 and r.json()["public_url"] == "https://photos.example"
    assert web.get("/api/mails").json()["settings"]["public_url"] == "https://photos.example"
    assert "https://photos.example" in web.get("/api/journal").json()[0]["summary"]
    # gardée au redémarrage de la console
    again = create_console(server, mail=MailSettings(public_url="https://env.example"))
    assert again.state.mailer.settings.public_url == "https://photos.example"
    # effacée : celle de l'environnement revient
    web.put("/api/settings", json={"public_url": "", "max_scans": 2})
    assert web.get("/api/mails").json()["settings"]["public_url"] == "https://env.example"


@pytest.mark.parametrize(
    "url", ["photos.example", "ftp://x.example", "https://", "https://x.example/?a=1", "https://x/#a"]
)
def test_a_wrong_public_url_is_refused(web, url):
    r = web.put("/api/settings", json={"public_url": url, "max_scans": 1})
    assert r.status_code == 422 and r.json()["detail"] == "invalid_public_url"


@pytest.mark.parametrize("scans", [0, server_settings.MAX_SCANS + 1])
def test_the_number_of_scans_is_bounded(web, scans):
    assert web.put("/api/settings", json={"public_url": "", "max_scans": scans}).status_code == 422


def test_galadriel_follows_the_number_of_scans_without_restart(server):
    make_instance(server)
    app = create_app(server)
    slots = app.state.hub.scan_slots
    assert slots._limit() == 1
    server_settings.write(app.state.core, Values(max_scans=3))
    assert slots._limit() == 3


def test_raising_the_limit_lets_a_waiting_scan_start():
    limit = [1]
    slots, started = ScanSlots(lambda: limit[0]), threading.Event()

    def second():
        with slots.hold(threading.Lock()):
            started.set()

    with slots.hold(threading.Lock()):
        thread = threading.Thread(target=second, daemon=True)
        thread.start()
        assert not started.wait(0.2)
        limit[0] = 2
        assert started.wait(5)
    thread.join(5)


# --- secrets de la console -------------------------------------------------------------------------------------------

SMTP = {
    "host": "smtp.example.org",
    "port": None,
    "security": "starttls",
    "user": "facteur",
    "password": "mot-de-passe-smtp",
    "sender": "facteur@example.org",
    "sender_name": "",
}
SYNC = {"url": "http://galadriel-syncthing:8384/", "api_key": " cle-de-syncthing\n"}


@pytest.fixture
def bare(server, monkeypatch):
    """La console telle qu'elle démarre sur le serveur, sans réglage donné par le test."""
    monkeypatch.setenv("GALADRIEL_PUBLIC_URL", "https://photos.example")
    client = TestClient(create_console(server))
    client.post("/api/auth/setup", json={"username": "gestion", "password": PASSWORD})
    return client


def stored(server) -> dict:
    return json.loads((server.console_secrets / "console.json").read_text(encoding="utf-8"))


def test_the_mail_account_is_typed_in_the_console(bare, server):
    assert bare.get("/api/mails").json()["enabled"] is False
    r = bare.put("/api/mails/settings", json=SMTP)
    assert r.status_code == 200 and r.json()["enabled"] is True and SMTP["password"] not in r.text
    got = r.json()["settings"]
    assert (got["port"], got["sender_name"], got["password_set"]) == (587, "Galadriel", True)
    assert bare.app.state.mailer.settings.password == SMTP["password"]  # sans redémarrage
    assert mail_enabled(bare.app.state.core)
    entry = bare.get("/api/journal").json()[0]["summary"]
    assert "smtp.example.org" in entry and SMTP["password"] not in entry
    # gardé au redémarrage
    assert create_console(server).state.mailer.settings == bare.app.state.mailer.settings


def test_secrets_stay_out_of_the_common_database_and_of_other_eyes(bare, server):
    bare.put("/api/mails/settings", json=SMTP)
    bare.put("/api/syncthing/settings", json=SYNC)
    path = server.console_secrets / "console.json"
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600
    assert [p.name for p in server.console_secrets.iterdir()] == ["console.json"]
    for file in server.console_data.rglob("*"):
        if file.is_file():
            data = file.read_bytes()
            assert SMTP["password"].encode() not in data and b"cle-de-syncthing" not in data, file


def test_the_password_is_kept_but_never_sent_to_another_server(bare):
    bare.put("/api/mails/settings", json=SMTP)
    kept = bare.put("/api/mails/settings", json={**SMTP, "password": "", "sender_name": "Photos"})
    assert kept.status_code == 200 and bare.app.state.mailer.settings.password == SMTP["password"]
    r = bare.put("/api/mails/settings", json={**SMTP, "password": "", "host": "smtp.voleur.example"})
    assert r.status_code == 422 and r.json()["detail"] == "smtp_password_required"
    assert bare.app.state.mailer.settings.host == SMTP["host"]


@pytest.mark.parametrize(
    "change", [{"sender": ""}, {"sender": "facteur"}, {"password": ""}, {"security": "none"}, {"port": 0}]
)
def test_an_incomplete_mail_account_is_refused(bare, server, change):
    r = bare.put("/api/mails/settings", json={**SMTP, **change})
    assert r.status_code == 422 and not (server.console_secrets / "console.json").exists()


def test_the_syncthing_key_follows_the_same_rules(bare, server):
    r = bare.put("/api/syncthing/settings", json=SYNC)
    assert r.status_code == 200 and r.json()["configured"] is True and "cle-de-syncthing" not in r.text
    sync = bare.app.state.sync
    assert (sync.client.settings.url, sync.client.settings.api_key) == (SYNC["url"].rstrip("/"), "cle-de-syncthing")
    assert create_console(server).state.sync.settings == sync.settings
    for body, detail in (
        ({"url": "http://ailleurs:8384", "api_key": ""}, "syncthing_key_required"),
        ({"url": "galadriel-syncthing", "api_key": "k"}, "invalid_syncthing_url"),
    ):
        assert bare.put("/api/syncthing/settings", json=body).json()["detail"] == detail
    assert bare.put("/api/syncthing/settings", json={**SYNC, "api_key": "clé"}).status_code == 422


def test_an_empty_server_erases_the_secret(bare, server):
    bare.put("/api/mails/settings", json=SMTP)
    bare.put("/api/syncthing/settings", json=SYNC)
    assert bare.put("/api/mails/settings", json={**SMTP, "host": ""}).json()["enabled"] is False
    assert not mail_enabled(bare.app.state.core) and set(stored(server)) == {"syncthing"}
    assert bare.put("/api/syncthing/settings", json={"url": "", "api_key": ""}).json()["configured"] is False
    assert stored(server) == {}


def test_an_unreadable_secret_file_stops_the_console_and_is_kept(server):
    create_console(server)
    path = server.console_secrets / "console.json"
    path.write_text("{", encoding="utf-8")
    with pytest.raises(SystemExit, match="console.json est illisible"):
        create_console(server)
    assert path.read_text(encoding="utf-8") == "{"


def test_galadriel_neither_needs_nor_creates_the_secret_folder(server):
    create_app(server)
    assert not server.console_secrets.exists()
