"""Synchro du téléphone activable par instance (homelab#471) : état voulu et demandes côté instance, application par
la console sur un faux Syncthing qui reproduit les comportements vérifiés dans le code de Syncthing 2.x."""

from __future__ import annotations

import copy
import os
import time
from pathlib import Path

import pytest
from conftest import PASSWORD, authed, inst, make_instance
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.console.managers import COOKIE as MANAGER_COOKIE
from app.db.core import (
    Mail,
    Manager,
    SyncDevice,
    SyncFolder,
    SyncPairing,
    SyncRequest,
    SyncRequestStatus,
    SyncStation,
    User,
    UserProfile,
)
from app.db.models import Folder
from app.mail.queue import set_enabled
from app.mail.templates import SYNC_DEVICE, SYNC_STATION
from app.main import create_app
from app.sync.device_id import canonical, from_bytes
from app.sync.syncthing import KeyRefused, Rejected, SyncthingSettings, Unavailable
from app.sync.worker import Reconciler

SERVER = "P56IOI7-MZJNU2Y-IQGDREY-DM2MGTI-MGL3BXN-PQ6W5BM-TBBZ4TJ-XZWICQ2"
PHONE = "AIR6LPZ-7K4PTTV-UXQSMUU-CPQ5YWH-OEDFIIQ-JUG777G-2YQXXR5-YD6AWQR"
OTHER = "MFZWI3D-BONSGYC-YLTMRWG-C43ENR5-QXGZDMM-FZWI3DP-BONSGYY-LTMRWAD"


def test_device_ids_are_canonical():
    for d in (SERVER, PHONE, OTHER):
        assert canonical(d) == d


class FakeSyncthing:
    """L'API REST, en mémoire. Comme Syncthing : un POST part des valeurs par défaut puis applique le corps ; à la
    préparation, un appareil d'un dossier qui n'est pas déclaré disparaît sans erreur, et le serveur s'y ajoute."""

    def __init__(self, data: Path, mounted: bool = True):
        self.data, self.mounted = data, mounted
        self.instances_mounted = True  # volume GALADRIEL_DATA/instances (bibliothèques publiées, homelab#508)
        self.folders: dict[str, dict] = {}
        self.devices: dict[str, dict] = {SERVER: {"deviceID": SERVER, "name": "serveur"}}
        self.options = {"natEnabled": True}
        self.seen: dict[str, dict] = {}  # appareils inconnus qui se sont présentés
        self.offers: dict[str, dict[str, dict]] = {}  # téléphone -> partages qu'il propose
        self.calls: list[tuple[str, str]] = []
        self.connected: set[str] = set()
        self.last_seen: dict[str, str] = {}
        self.status: dict[str, dict] = {}  # dossier -> `GET /rest/db/status`
        self.errors: dict[str, list[dict]] = {}  # dossier -> erreurs du dernier essai de réception
        self.down = self.bad_key = self.slow_status = False

    def request(self, method, path, body=None, **params):
        if self.down:
            raise Unavailable("injoignable")
        if self.bad_key:
            raise KeyRefused("clé refusée")
        if method != "GET":
            self.calls.append((method, path))
        if path == "/rest/system/status":
            return {"myID": SERVER}
        if path == "/rest/system/connections":
            return {"connections": {d: {"connected": d in self.connected} for d in self.devices}}
        if path == "/rest/stats/device":
            return {d: {"lastSeen": self.last_seen.get(d, "1970-01-01T00:00:00Z")} for d in self.devices}
        if path == "/rest/db/status":
            if self.slow_status:
                raise Unavailable("timed out")
            if params["folder"] not in self.folders:
                raise Rejected("404 no such folder")
            errors = len(self.errors.get(params["folder"], []))
            return {"state": "idle", "error": "", "pullErrors": errors, **self.status.get(params["folder"], {})}
        if path == "/rest/folder/errors":
            return {"folder": params["folder"], "errors": self.errors.get(params["folder"]) or None}
        if path == "/rest/system/version":
            return {"version": "v2.2.0"}
        if path == "/rest/system/browse":
            current = params["current"]
            root = "inbox" if current.startswith("/var/syncthing/inbox") else "instances"
            host = self.data / root / Path(current).relative_to(f"/var/syncthing/{root}")
            mounted = self.mounted and (root == "inbox" or self.instances_mounted)
            return [current + "/"] if mounted and host.is_dir() else []
        if path == "/rest/cluster/pending/devices":
            return {d: i for d, i in self.seen.items() if d not in self.devices}
        if path == "/rest/cluster/pending/folders":
            out: dict[str, dict] = {}
            for phone, offers in self.offers.items():
                if phone not in self.devices:
                    continue  # Syncthing n'écoute que les appareils déclarés
                for fid, offer in offers.items():
                    shared = {d["deviceID"] for d in self.folders.get(fid, {}).get("devices", [])}
                    if phone not in shared:
                        out.setdefault(fid, {"offeredBy": {}})["offeredBy"][phone] = offer
            return out
        if path == "/rest/config/options":
            self.options.update(body)
            return None
        if path == "/rest/config/devices":
            if method == "GET":
                return copy.deepcopy(list(self.devices.values()))
            self.devices[body["deviceID"]] = {"addresses": ["dynamic"], **body}
            self._prepare()
            return None
        if path == "/rest/config/folders":
            if method == "GET":
                return copy.deepcopy(list(self.folders.values()))
            folder = {"type": "sendreceive", "rescanIntervalS": 3600, **copy.deepcopy(body)}
            self.folders[folder["id"]] = folder  # l'ID du corps fait foi
            self._prepare()
            return None
        if path.startswith("/rest/config/folders/") and method == "DELETE":
            self.folders.pop(path.rsplit("/", 1)[1], None)
            return None
        if path.startswith("/rest/config/devices/") and method == "DELETE":
            self.devices.pop(path.rsplit("/", 1)[1], None)
            self._prepare()
            return None
        raise AssertionError(f"appel inattendu {method} {path}")

    def _prepare(self):
        for f in self.folders.values():
            devs = [d for d in f.get("devices", []) if d["deviceID"] in self.devices]
            if SERVER not in {d["deviceID"] for d in devs}:
                devs.append({"deviceID": SERVER})
            f["devices"] = devs

    get = lambda self, path, **p: self.request("GET", path, **p)  # noqa: E731
    post = lambda self, path, body: self.request("POST", path, body)  # noqa: E731
    patch = lambda self, path, body: self.request("PATCH", path, body)  # noqa: E731
    delete = lambda self, path: self.request("DELETE", path)  # noqa: E731
    delete_folder = lambda self, fid: self.request("DELETE", f"/rest/config/folders/{fid}")  # noqa: E731


@pytest.fixture
def world(settings):
    app = create_app(settings)
    set_enabled(app.state.core, True)
    st = FakeSyncthing(settings.data)
    sync = Reconciler(app.state.core, settings.roots, SyncthingSettings("http://syncthing:8384", "clé"), client=st)
    owner, operator, reader = authed(app), authed(app, "operator"), authed(app, "reader")
    with app.state.core.session() as s:
        for u in s.scalars(select(User)):
            u.email = f"{u.username}@example.org"
    return app, st, sync, owner, operator, reader


def requests(app) -> list[SyncRequest]:
    with app.state.core.session() as s:
        return list(s.scalars(select(SyncRequest).order_by(SyncRequest.id)))


def offer(label: str, **more) -> dict:
    return {"time": "2026-12-17T20:00:00Z", "label": label, "receiveEncrypted": False, "remoteEncrypted": False, **more}


def enable(sync, owner) -> None:
    sync.check()
    assert owner.put("/api/settings/sync", json={"enabled": True}).status_code == 200


def pair(st, sync, client, phone=PHONE, name="Pixel") -> None:
    """Le parcours : le téléphone a ajouté le serveur et se présente, l'utilisateur donne 4 caractères."""
    st.seen[phone] = {"time": "2026-12-17T20:00:00Z", "name": name, "address": "192.168.1.2:22000"}
    r = client.post("/api/sync/pairing", json={"code": phone[:4]})
    assert r.status_code == 201, r.text
    sync.run_once()


def ours(st) -> list[str]:
    return [f for f, x in st.folders.items() if (x.get("label") or "").startswith("Galadriel · ")]


def test_nothing_can_be_enabled_until_the_console_reached_syncthing(world):
    app, st, sync, owner, operator, _ = world
    assert owner.get("/api/sync").json()["available"] is False
    assert owner.put("/api/settings/sync", json={"enabled": True}).status_code == 409
    sync.check()
    body = owner.get("/api/sync").json()
    assert body["available"] is True and body["server_device_id"] == SERVER
    assert st.options["natEnabled"] is False
    r = operator.post("/api/sync/pairing", json={"code": PHONE[:4]})  # le propriétaire n'a pas encore activé
    assert r.status_code == 409 and r.json()["detail"] == "sync_disabled"


def test_pairing_then_shares_made_on_the_phone(world):
    app, st, sync, owner, operator, reader = world
    sync.check()
    assert operator.put("/api/settings/sync", json={"enabled": True}).status_code == 403
    assert (
        reader.get("/api/sync").status_code
        == reader.post("/api/sync/pairing", json={"code": "ABCD"}).status_code
        == 403
    )
    enable(sync, owner)
    # le code peut être donné avant que le téléphone se présente
    assert operator.post("/api/sync/pairing", json={"code": PHONE[:4].lower()}).json()["pairing"]["error"] is None
    sync.run_once()
    body = operator.get("/api/sync").json()
    assert body["devices"] == [] and body["pairing"]["code"] == PHONE[:4]
    st.seen = {OTHER: {"name": "Un autre"}, PHONE: {"name": "Pixel"}}
    sync.run_once()
    body = operator.get("/api/sync").json()
    (device,) = body["devices"]
    assert device["device_id"] == PHONE and device["name"] == "Pixel" and body["pairing"] is None
    # déclaré dans Syncthing avant tout partage : sans cela, il ne pourrait pas en proposer
    assert st.devices[PHONE]["name"] == "galadriel.test: Pixel" and st.devices[PHONE]["autoAcceptFolders"] is False
    assert OTHER not in st.devices and ours(st) == []
    with app.state.core.session() as s:
        (mail,) = s.scalars(select(Mail).where(Mail.kind == SYNC_DEVICE))
        assert mail.recipient == "test-owner@example.org" and mail.params["short"] == PHONE[:7]

    # deux partages créés sur le téléphone
    st.offers[PHONE] = {"sm-s928b_ab12-photos": offer("Appareil photo"), "raw-1": offer("Photo/RAW : été")}
    sync.run_once()
    got = st.folders["sm-s928b_ab12-photos"]
    assert got["type"] == "receiveonly" and got["path"] == "/var/syncthing/inbox/test/test-operator - Appareil photo"
    assert {d["deviceID"] for d in got["devices"]} == {PHONE, SERVER}
    assert st.folders["raw-1"]["path"].endswith("/test-operator - Photo RAW été")
    assert (inst(app).paths.inbox / "test-operator - Photo RAW été").is_dir()
    (device,) = operator.get("/api/sync").json()["devices"]
    assert [(f["label"], f["removed"]) for f in device["folders"]] == [
        ("Photo RAW été", False),
        ("Appareil photo", False),
    ]
    assert all(q.status is SyncRequestStatus.DONE for q in requests(app))
    # idempotent : ni un tour simple ni un passage complet ne change quoi que ce soit
    st.calls.clear()
    count = len(requests(app))
    sync.run_once()
    sync.run_once(full=True)
    assert st.calls == [] and len(requests(app)) == count
    # chacun voit son téléphone, le propriétaire les voit tous dans les paramètres de l'instance
    assert owner.get("/api/sync").json()["devices"] == []
    assert [d["user"] for d in owner.get("/api/settings/sync").json()["devices"]] == ["test-operator"]
    assert operator.get("/api/settings/sync").status_code == 403


def test_a_removed_share_is_not_taken_back_unless_asked(world):
    app, st, sync, owner, operator, _ = world
    enable(sync, owner)
    pair(st, sync, operator)
    st.offers[PHONE] = {"scans": offer("Scans")}
    sync.run_once()
    lot = inst(app).paths.inbox / "test-operator - Scans"
    (lot / "a.jpg").write_bytes(b"scan")
    fid = operator.get("/api/sync").json()["devices"][0]["folders"][0]["id"]
    assert operator.delete(f"/api/sync/folders/{fid}").status_code == 200
    sync.run_once()
    sync.run_once(full=True)  # le téléphone le propose toujours
    assert ours(st) == [] and (lot / "a.jpg").read_bytes() == b"scan" and PHONE in st.devices
    assert operator.get("/api/sync").json()["devices"][0]["folders"][0]["removed"] is True
    assert operator.post(f"/api/sync/folders/{fid}/accept").status_code == 200
    sync.run_once()
    assert ours(st) == ["scans"]


def test_one_phone_per_account_and_a_phone_serves_one_account(world):
    app, st, sync, owner, operator, _ = world
    enable(sync, owner)
    for bad in ("ABC", "ABCDEFGH", "AB!D", ""):
        assert operator.post("/api/sync/pairing", json={"code": bad}).status_code == 422
    pair(st, sync, operator)
    r = operator.post("/api/sync/pairing", json={"code": OTHER[:4]})
    assert r.status_code == 409 and r.json()["detail"] == "phone_already_linked"
    # son téléphone, coupé de Syncthing, se représente : un autre compte ne peut pas le prendre
    st.devices.pop(PHONE)
    assert owner.post("/api/sync/pairing", json={"code": PHONE[:4]}).status_code == 201
    sync.run_once()
    assert owner.get("/api/sync").json()["pairing"]["error"] == "device_taken"
    assert owner.delete("/api/sync/pairing").json()["pairing"] is None
    # retiré, il peut être associé de nouveau
    assert operator.delete(f"/api/sync/devices/{PHONE}").status_code == 200
    sync.run_once()
    assert PHONE not in st.devices
    pair(st, sync, operator)
    assert PHONE in st.devices


def test_two_phones_with_the_same_beginning_need_more_characters(world):
    app, st, sync, owner, operator, _ = world
    enable(sync, owner)
    twin, other = from_bytes(bytes(31) + b"\x01"), from_bytes(bytes(31) + b"\x02")
    assert other[:4] == twin[:4] == "AAAA"
    st.seen = {twin: {"name": "un"}, other: {"name": "deux"}}
    operator.post("/api/sync/pairing", json={"code": "AAAA"})
    sync.run_once()
    body = operator.get("/api/sync").json()
    assert body["pairing"]["error"] == "pairing_ambiguous" and body["devices"] == []


def test_a_pairing_expires(world):
    app, st, sync, owner, operator, _ = world
    enable(sync, owner)
    operator.post("/api/sync/pairing", json={"code": PHONE[:4]})
    with app.state.core.session() as s:
        p = s.scalars(select(SyncPairing)).one()
        p.expires_at = p.created_at
    st.seen[PHONE] = {"name": "Pixel"}
    assert operator.get("/api/sync").json()["pairing"] is None
    sync.run_once()
    assert PHONE not in st.devices
    with app.state.core.session() as s:
        assert s.scalar(select(SyncPairing.user_id)) is None


def test_shares_that_cannot_be_accepted_are_explained(world):
    """Un identifiant déjà pris donnerait à ce téléphone le dossier d'un autre : refusé, et dit à son utilisateur."""
    app, st, sync, owner, operator, _ = world
    enable(sync, owner)
    st.folders["perso"] = {"id": "perso", "label": "À moi", "path": "/ailleurs", "devices": []}
    pair(st, sync, operator)
    pair(st, sync, owner, OTHER, "Galaxy")
    st.offers[PHONE] = {"dcim": offer("Photos")}
    sync.run_once()
    st.offers[OTHER] = {
        "dcim": offer("Les miennes"),
        "perso": offer("Vol"),
        "enc": offer("Secret", receiveEncrypted=True),
    }
    sync.run_once()
    assert {d["deviceID"] for d in st.folders["dcim"]["devices"]} == {PHONE, SERVER}
    assert st.folders["perso"]["path"] == "/ailleurs" and "enc" not in st.folders
    error = owner.get("/api/sync").json()["devices"][0]["error"]
    assert "Les miennes" in error and "Vol" in error and "chiffré" in error
    st.offers[OTHER] = {"mien": offer("Photos")}  # corrigé sur le téléphone : l'erreur disparaît
    sync.run_once()
    assert owner.get("/api/sync").json()["devices"][0]["error"] is None and "mien" in st.folders


def test_two_shares_of_the_same_name_get_two_lots(world):
    app, st, sync, owner, operator, _ = world
    enable(sync, owner)
    pair(st, sync, operator)
    st.offers[PHONE] = {"a": offer("Scans"), "b": offer("Scans"), "c": offer("../..")}
    sync.run_once()
    names = {Path(st.folders[f]["path"]).name for f in ("a", "b", "c")}
    assert names == {"test-operator - Scans", "test-operator - Scans (2)", "test-operator - Photos"}


def test_disabling_removes_shares_and_phone_but_keeps_the_inbox(world):
    app, st, sync, owner, operator, _ = world
    enable(sync, owner)
    pair(st, sync, operator)
    st.offers[PHONE] = {"scans": offer("Scans")}
    sync.run_once()
    lot = inst(app).paths.inbox / "test-operator - Scans"
    (lot / "a.jpg").write_bytes(b"scan")
    owner.put("/api/settings/sync", json={"enabled": False})
    sync.run_once()
    assert ours(st) == [] and PHONE not in st.devices
    assert (lot / "a.jpg").read_bytes() == b"scan"
    assert SERVER in st.devices
    owner.put("/api/settings/sync", json={"enabled": True})  # réactivée : rien à refaire sur le téléphone
    sync.run_once()
    assert ours(st) == ["scans"] and PHONE in st.devices


def test_the_device_is_declared_before_the_folder(world):
    """Sinon Syncthing retire le téléphone du dossier sans erreur : la console vérifie ce qu'il a gardé."""
    app, st, sync, owner, operator, _ = world
    enable(sync, owner)
    pair(st, sync, operator)
    st.offers[PHONE] = {"scans": offer("Scans")}
    sync.run_once()
    st.devices.pop(PHONE)
    st.folders.clear()
    real = st.request

    def lose_devices(method, path, body=None, **params):
        if method == "POST" and path == "/rest/config/devices":
            return None  # Syncthing aurait « oublié » l'appareil
        return real(method, path, body, **params)

    st.request = lose_devices
    sync.run_once(full=True)
    assert "pas gardé le téléphone" in owner.get("/api/settings/sync").json()["error"]


def test_a_folder_made_before_pairing_still_works(world):
    """Un dossier `galadriel.<instance>.<n>`, créé depuis Galadriel (0.1.11) : il continue, sans rien refaire."""
    app, st, sync, owner, operator, _ = world
    enable(sync, owner)
    pair(st, sync, operator)
    with app.state.core.session() as s:
        d = s.scalars(select(SyncDevice)).one()
        s.add(
            SyncFolder(
                instance_id="test",
                user_id=d.user_id,
                device_id=PHONE,
                label="Photo RAW",
                dirname="test-operator - Photo RAW",
                created_at=d.added_at,
                remote_id="galadriel.test.1",
            )
        )
    sync.run_once(full=True)
    assert st.folders["galadriel.test.1"]["path"].endswith("/test-operator - Photo RAW")
    st.calls.clear()
    sync.run_once(full=True)
    assert st.calls == []


def test_a_phone_of_another_instance_is_out_of_reach(world, settings):
    app, st, sync, owner, operator, _ = world
    enable(sync, owner)
    pair(st, sync, operator)
    st.offers[PHONE] = {"scans": offer("Scans")}
    sync.run_once()
    fid = operator.get("/api/sync").json()["devices"][0]["folders"][0]["id"]
    app.state.hub.registry.create("autre", "Autre")
    other = authed(app, "owner", username="autre-owner", instance="autre")
    assert other.get("/api/settings/sync").json()["devices"] == []
    assert other.delete(f"/api/sync/devices/{PHONE}").status_code == 404
    assert other.delete(f"/api/sync/folders/{fid}").status_code == 404


def test_the_console_does_not_trust_the_table(world):
    """Une ligne forgée (Galadriel compromis) : chemin hors de la boîte, compte lecteur : rien dans Syncthing."""
    app, st, sync, owner, operator, _ = world
    enable(sync, owner)
    pair(st, sync, operator)
    st.offers[PHONE] = {"scans": offer("Scans")}
    sync.run_once()
    with app.state.core.session() as s:
        s.scalars(select(SyncFolder)).one().dirname = "../../instances/test/library"
    sync.run_once(full=True)
    assert ours(st) == []
    assert "nom de dossier refusé" in owner.get("/api/settings/sync").json()["error"]
    with app.state.core.session() as s:
        s.scalars(select(SyncFolder)).one().dirname = "test-operator - Scans"
        s.scalars(select(User).where(User.username == "test-operator")).one().profile = UserProfile.READER
    sync.run_once(full=True)
    assert ours(st) == [] and PHONE not in st.devices


def test_syncthing_down_leaves_requests_pending_and_drift_is_repaired(world):
    app, st, sync, owner, operator, _ = world
    enable(sync, owner)
    st.down = True
    operator.post("/api/sync/pairing", json={"code": PHONE[:4]})
    with pytest.raises(Unavailable):
        sync.run_once()
    assert all(q.status is SyncRequestStatus.PENDING for q in requests(app))
    st.down = False
    pair(st, sync, operator)
    st.offers[PHONE] = {"scans": offer("Scans")}
    sync.run_once()
    st.folders["scans"]["type"] = "sendreceive"  # modifié à la main dans l'interface de Syncthing
    st.folders["perso"] = {"id": "perso", "path": "/ailleurs", "type": "sendreceive", "devices": []}
    sync.run_once(full=True)
    assert st.folders["scans"]["type"] == "receiveonly" and "perso" in st.folders  # le reste n'est pas touché


def test_a_missing_mount_is_reported(world):
    app, st, sync, *_ = world
    st.mounted = False
    with pytest.raises(Exception, match="volume de la boîte d'arrivée"):
        sync.check()


def test_a_deleted_account_takes_its_phone_away(world):
    app, st, sync, owner, operator, _ = world
    enable(sync, owner)
    pair(st, sync, operator)
    st.offers[PHONE] = {"scans": offer("Scans")}
    sync.run_once()
    with app.state.core.session() as s:
        uid = s.scalars(select(User.id).where(User.username == "test-operator")).one()
    assert owner.delete(f"/api/users/{uid}").status_code == 200
    assert sync.run_once() == 1
    assert ours(st) == [] and PHONE not in st.devices


def test_console_screen_shows_numbers_only(world, settings):
    from app.console.app import create_app as console_app  # noqa: PLC0415

    app, st, sync, owner, operator, _ = world
    console = console_app(settings, syncthing=SyncthingSettings("http://syncthing:8384", "clé"), syncthing_client=st)
    row, _ = console.state.auth.create("mathieu", "Mathieu")
    with console.state.core.session() as s:
        s.get(Manager, row.id).must_change_password = False
    client = TestClient(console)
    client.cookies.set(MANAGER_COOKIE, console.state.auth.open_session(row, "testclient", "pytest"))
    r = client.post("/api/syncthing/test")
    assert r.status_code == 200 and r.json()["server_device_id"] == SERVER
    body = client.get("/api/syncthing").json()
    assert body["settings"] == {"url": "http://syncthing:8384", "api_key": True}
    assert "clé" not in str(body)


# --- poste GalWin (homelab#507) --------------------------------------------------------------------------------------

PC = from_bytes(bytes(range(32)))
PC2 = from_bytes(bytes(range(1, 33)))
ATELIER = "galadriel.test.atelier"
LIBRARY = "galadriel.test.library"


def declare(client, device=PC, **more):
    return client.post("/api/sync/station/pair", json={"device_id": device, "name": "Bureau d'été", **more})


def station_client(app, token: str) -> TestClient:
    """Le PC GalWin : aucun cookie, seulement son jeton de poste."""
    return TestClient(app, headers={"Authorization": f"Bearer {token}"})


def shared_with(st, fid: str) -> set[str]:
    return {d["deviceID"] for d in st.folders[fid]["devices"]}


def phone_with_a_share(world, label="Scans") -> None:
    app, st, sync, owner, operator, _ = world
    enable(sync, owner)
    pair(st, sync, operator)
    st.offers[PHONE] = {"abc-123": offer(label)}
    sync.run_once()


def paired(world, device=PC) -> TestClient:
    r = declare(world[3], device)
    assert r.status_code == 200, r.text
    return station_client(world[0], r.json()["token"])


def station_mails(app) -> list[str]:
    with app.state.core.session() as s:
        return [m.params["short"] for m in s.scalars(select(Mail).where(Mail.kind == SYNC_STATION))]


def test_the_station_needs_an_enabled_sync_and_an_owner(world):
    app, st, sync, owner, operator, reader = world
    assert declare(owner).json()["detail"] == "sync_unavailable"
    sync.check()
    assert declare(owner).json()["detail"] == "sync_disabled"
    enable(sync, owner)
    for client in (operator, reader):
        assert declare(client).status_code == 403
        assert client.get("/api/sync/station").status_code == 403
        assert client.post("/api/sync/station/process").status_code == 403
    assert declare(owner, device="pas un identifiant").status_code == 422
    assert declare(owner, device=SERVER).json()["detail"] == "device_taken"
    assert owner.delete("/api/sync/station").status_code == 404
    assert owner.post("/api/sync/station/process").json()["detail"] == "station_not_found"


def test_pairing_answers_the_server_id_the_atelier_folder_and_a_token(world):
    app, st, sync, owner, operator, _ = world
    phone_with_a_share(world)
    r = declare(owner)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["server_device_id"] == SERVER and body["server_addresses"] == ["dynamic"]
    assert body["folder"] == {"id": ATELIER, "label": "Galadriel · atelier"}
    assert body["library"] == {"id": LIBRARY, "label": "Galadriel · bibliothèque"}
    assert body["backup_in_progress"] is False
    assert body["token"].startswith("galwin.test.") and len(body["token"]) > 50
    assert body["station"]["transfer_delay"] == 3600
    with app.state.core.session() as s:  # seule l'empreinte du jeton est gardée
        assert body["token"] not in str([tuple(r) for r in s.execute(select(SyncStation)).all()])
    assert station_mails(app) == [PC[:7]]  # tous les propriétaires prévenus

    sync.run_once()
    folder = st.folders[ATELIER]
    assert folder["type"] == "sendreceive" and folder["path"] == "/var/syncthing/inbox/test/.atelier"
    assert folder["versioning"] == {"type": "trashcan", "params": {"cleanoutDays": "30"}}
    assert shared_with(st, ATELIER) == {SERVER, PC}
    assert shared_with(st, "abc-123") == {SERVER, PHONE}  # la boîte d'arrivée n'est plus partagée avec le PC
    assert st.devices[PC]["name"] == "galadriel.test: Bureau d'été"
    assert st.devices[PC]["introducer"] is False and st.devices[PC]["autoAcceptFolders"] is False
    ignores = (app.state.hub.settings.data / "inbox" / "test" / ".atelier" / ".stignore").read_text(encoding="utf-8")
    assert "(?d).*.tmp" in ignores.splitlines()
    # la bibliothèque, publiée par le PC (homelab#508) : réception seule, versionnage, corbeille du moteur ignorée
    library = st.folders[LIBRARY]
    assert library["type"] == "receiveonly" and library["path"] == "/var/syncthing/instances/test/library"
    assert library["versioning"] == {"type": "trashcan", "params": {"cleanoutDays": "30"}}
    assert shared_with(st, LIBRARY) == {SERVER, PC} and library["paused"] is False
    lines = (inst(app).paths.library / ".stignore").read_text(encoding="utf-8").splitlines()
    assert "/.galadriel" in lines and "(?d).galadriel-*" in lines and not any("json" in line for line in lines)
    with app.state.core.session() as s:  # l'e-mail du téléphone, pas un second pour le PC depuis la console
        assert [m.params["short"] for m in s.scalars(select(Mail).where(Mail.kind == SYNC_DEVICE))] == [PHONE[:7]]

    # le passage complet ne change plus rien
    st.calls.clear()
    sync.run_once(full=True)
    assert [c for c in st.calls if c[1] != "/rest/config/options"] == []
    # une configuration modifiée à la main (versionnage retiré) est remise d'équerre
    st.folders[ATELIER].pop("versioning")
    sync.run_once(full=True)
    assert st.folders[ATELIER]["versioning"]["params"] == {"cleanoutDays": "30"}


def test_the_station_token_opens_its_routes_and_nothing_else(world):
    app, st, sync, owner, *_ = world
    enable(sync, owner)
    pc = paired(world)
    assert pc.get("/api/sync/station").json()["station"]["device_id"] == PC
    archive = {"files": [{"path": "lot/a.jpg", "size": 1, "sha256": "0" * 64}]}
    assert pc.post("/api/archive/check", json=archive).json() == {"missing": ["lot/a.jpg"], "conflict": []}
    assert pc.post("/api/sync/station/process").status_code == 202
    for method, url in (
        ("GET", "/api/library/photos"),
        ("GET", "/api/users"),
        ("GET", "/api/sync"),
        ("GET", "/api/atelier/lots"),
        ("GET", "/api/auth/me"),
        ("GET", "/api/shares/mine"),
        ("PATCH", "/api/sync/station"),
    ):
        assert pc.request(method, url, json={"transfer_delay": 0}).status_code == 401, (method, url)
    for bad in ("galwin.test.faux", "galwin.autre.faux", "pas-un-jeton", ""):
        assert station_client(app, bad).get("/api/sync/station").status_code == 401, bad


def test_the_station_manages_the_shares_until_it_is_removed(world):
    """Partages créés depuis GalWin (homelab#519) : le jeton du poste suffit, et ne vaut plus rien une fois retiré."""
    app, st, sync, owner, operator, reader = world
    enable(sync, owner)
    pc = paired(world)
    with inst(app).db.session() as s:
        folder = Folder(rel_path="2001", name="2001", uid="b" * 32)
        s.add(folder)
        s.flush()
        fid = folder.id
    who = {u["username"]: u["id"] for u in owner.get("/api/users").json()}
    names = {p["username"]: p["id"] for p in pc.get("/api/shares/choices").json()["people"]}
    assert names and names.items() <= who.items()
    body = {"name": "Vacances", "folders": [fid], "users": list(names.values()), "secret": {}}
    share = pc.post("/api/shares", json=body).json()
    url = f"/api/shares/{share['id']}"
    assert share["created_by"] == owner.get("/api/auth/me").json()["username"] and share["link_token"]
    assert owner.get("/api/shares").json()[0]["id"] == share["id"]  # le même partage, vu du site
    assert pc.get(f"{url}/secret").json()["link_token"] == share["link_token"]
    assert pc.patch(url, json={"name": "Autre"}).json()["name"] == "Autre"
    assert pc.post("/api/shares/preview", json={"folders": [fid]}).json()["photos"] == 0
    for method, path, status in (("POST", f"{url}/secret", 200), ("DELETE", f"{url}/secret", 200)):
        assert pc.request(method, path, json={}).status_code == status, path
    # le jeton ouvre la gestion des partages, pas les photos
    assert pc.get(f"/api/shared/{share['id']}/photos").status_code == 401
    assert owner.delete("/api/sync/station").status_code == 200
    assert pc.get("/api/shares").status_code == 401 and pc.delete(url).status_code == 401
    assert owner.get(url).status_code == 200  # le partage, lui, reste ouvert


def test_pairing_again_is_idempotent_and_a_new_token_revokes_the_old(world):
    app, st, sync, owner, *_ = world
    enable(sync, owner)
    pc = paired(world)
    before = len(requests(app))
    r = pc.post("/api/sync/station/pair", json={"device_id": PC, "name": "Bureau d'été"})
    assert r.status_code == 200 and r.json()["token"] is None  # le poste lui-même : pas de nouveau jeton
    assert len(requests(app)) == before
    assert pc.post("/api/sync/station/pair", json={"device_id": PC2}).json()["detail"] == "password_required"
    again = declare(owner)  # le propriétaire, avec son mot de passe : nouveau jeton, l'ancien ne vaut plus rien
    assert again.status_code == 200 and again.json()["token"]
    assert pc.get("/api/sync/station").status_code == 401
    assert station_client(app, again.json()["token"]).get("/api/sync/station").status_code == 200
    assert station_mails(app) == [PC[:7]]  # le même PC : pas d'e-mail de plus


def test_a_reinstalled_pc_replaces_the_station_only_on_demand_with_the_password(world):
    app, st, sync, owner, *_ = world
    phone_with_a_share(world)
    pc = paired(world)
    owner.patch("/api/sync/station", json={"transfer_delay": 120})
    sync.run_once()
    r = declare(owner, device=PC2)
    assert r.status_code == 409 and r.json()["detail"] == "station_exists"
    assert declare(owner, device=PC2, replace=True).json()["detail"] == "invalid_password"
    assert declare(owner, device=PC2, replace=True, password="faux").json()["detail"] == "invalid_password"
    r = declare(owner, device=PC2, replace=True, password=PASSWORD)
    assert r.status_code == 200 and r.json()["station"]["transfer_delay"] == 120
    assert pc.get("/api/sync/station").status_code == 401  # l'ancien PC perd son accès
    assert station_client(app, r.json()["token"]).get("/api/sync/station").status_code == 200
    assert station_mails(app) == [PC[:7], PC2[:7]]
    assert any("remplacé par" in x.summary for x in requests(app))
    sync.run_once()
    assert shared_with(st, ATELIER) == {SERVER, PC2} and PC not in st.devices


def test_removing_the_station_revokes_its_token_and_its_folder(world):
    app, st, sync, owner, *_ = world
    phone_with_a_share(world)
    pc = paired(world)
    sync.run_once()
    assert owner.delete("/api/sync/station").json()["station"] is None
    assert pc.get("/api/sync/station").status_code == 401
    sync.run_once()
    assert ATELIER not in st.folders and LIBRARY not in st.folders and PC not in st.devices
    assert shared_with(st, "abc-123") == {SERVER, PHONE} and PHONE in st.devices


def test_the_station_unlinks_itself(world):
    """« Délier ce PC » (homelab#518) : avec son seul jeton ; il ne vaut plus rien ensuite."""
    app, st, sync, owner, operator, reader = world
    enable(sync, owner)
    pc = paired(world)
    sync.run_once()
    for client in (operator, reader):
        assert client.delete("/api/sync/station").status_code == 403
        assert client.get("/api/sync/station/files").status_code == 403
        assert client.post("/api/sync/station/aside", json={}).status_code == 403
    known = pc.get("/api/sync/station").json()["server_id"]
    assert known and known == owner.get("/api/sync/station").json()["server_id"]
    assert pc.delete("/api/sync/station").json()["station"] is None
    for method, url in (("GET", "/api/sync/station"), ("GET", "/api/shares"), ("DELETE", "/api/sync/station")):
        assert pc.request(method, url).status_code == 401, url
    assert owner.get("/api/sync/station/files").json()["detail"] == "station_not_found"
    assert owner.post("/api/sync/station/aside", json={}).json()["detail"] == "station_not_found"
    sync.run_once()
    assert ATELIER not in st.folders and LIBRARY not in st.folders and PC not in st.devices
    # relié de nouveau : le même serveur se reconnaît
    assert declare(owner).json()["server_id"] == known


def test_what_the_pc_no_longer_has_goes_to_the_trash_and_nothing_else(world):
    app, st, sync, owner, *_ = world
    enable(sync, owner)
    pc = paired(world)
    atelier, library = inst(app).paths.atelier, inst(app).paths.library
    made = {
        atelier / "lot" / "été.jpg": b"a",
        atelier / "lot2" / "b.jpg": b"b",
        atelier / "plan.json": b"{}",
        atelier / ".personnes" / "people.db": b"p",
        atelier / ".stversions" / "lot" / "été.jpg": b"ancienne version",
        atelier / ".plan.json.x.tmp": b"t",
        library / "2001" / "c.jpg": b"c",
    }
    for path, data in made.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    os.utime(atelier / "lot" / "été.jpg", (1, 1))
    listed = pc.get("/api/sync/station/files").json()
    assert set(listed["atelier"]) == {"lot/été.jpg", "lot2/b.jpg", "plan.json", ".personnes/people.db"}
    assert set(listed["library"]["files"]) == {"2001/c.jpg"} and listed["library"]["folders"] == {}

    (atelier / "lot2" / "b.jpg").write_bytes(b"changee depuis la liste")
    wanted = {
        "atelier": {
            "lot/été.jpg": listed["atelier"]["lot/été.jpg"],
            "lot2/b.jpg": listed["atelier"]["lot2/b.jpg"],
            "../../../secret": [1, 1],
            ".stversions/lot/été.jpg": [16, 1],
            "partie.jpg": [1, 1],
        },
        "library": {"2001/c.jpg": listed["library"]["files"]["2001/c.jpg"]},
    }
    assert pc.post("/api/sync/station/aside", json=wanted).json() == {"aside": 2, "changed": ["lot2/b.jpg"]}
    assert (
        not (atelier / "lot").exists() and (atelier / "lot2" / "b.jpg").is_file() and (atelier / "plan.json").is_file()
    )
    kept = sorted((atelier / ".stversions" / "lot").iterdir())
    assert sorted(p.read_bytes() for p in kept) == [b"a", b"ancienne version"], "jamais d'écrasement"
    fresh = next(p for p in kept if p.read_bytes() == b"a")
    assert time.time() - fresh.stat().st_mtime < 60, "les 30 jours partent d'aujourd'hui"
    assert (library / ".stversions" / "2001" / "c.jpg").read_bytes() == b"c" and library.is_dir()


def test_a_phone_cannot_take_the_id_of_the_atelier_folder(world):
    app, st, sync, owner, operator, _ = world
    phone_with_a_share(world)
    st.offers[PHONE][ATELIER] = offer("Piège")
    st.offers[PHONE][LIBRARY] = offer("Piège")
    sync.run_once()
    assert ATELIER not in st.folders and LIBRARY not in st.folders
    assert "identifiant déjà pris ou invalide" in operator.get("/api/sync").json()["devices"][0]["error"]


def test_a_phone_is_not_a_station_and_the_reverse(world, settings):
    app, st, sync, owner, operator, _ = world
    phone_with_a_share(world)
    assert declare(owner, device=PHONE).json()["detail"] == "device_taken"
    assert declare(owner).status_code == 200
    st.seen[PC] = {"name": "PC"}
    assert owner.post("/api/sync/pairing", json={"code": PC[:4]}).status_code == 201
    sync.run_once()
    body = owner.get("/api/sync").json()
    assert body["devices"] == [] and body["pairing"]["error"] == "device_taken"


def test_the_station_of_an_instance_is_out_of_reach_of_another(world, settings):
    make_instance(settings, "other")
    app = create_app(settings)
    sync, owner = world[2], world[3]
    enable(sync, owner)
    token = declare(owner).json()["token"]
    other = authed(app, "owner", "owner-other", instance="other")
    assert other.put("/api/settings/sync", json={"enabled": True}).status_code == 200
    assert other.get("/api/sync/station").json()["station"] is None
    assert declare(other).json()["detail"] == "device_taken"
    assert other.delete("/api/sync/station").status_code == 404
    # le jeton de « test », présenté avec le nom de l'autre instance, n'y vaut rien
    forged = token.replace("galwin.test.", "galwin.other.", 1)
    assert station_client(app, forged).get("/api/sync/station").status_code == 401


def test_the_console_reports_the_connection_of_the_station(world):
    app, st, sync, owner, *_ = world
    enable(sync, owner)
    assert declare(owner).status_code == 200
    sync.run_once()
    station = owner.get("/api/sync/station").json()["station"]
    assert station["connected"] is False and station["last_seen"] is None
    st.connected, st.last_seen = {PC}, {PC: "2026-12-23T10:15:42+01:00"}
    sync.run_once()
    station = owner.get("/api/sync/station").json()["station"]
    assert station["connected"] is True and station["last_seen"].startswith("2026-12-23T09:15:00")


def library_problem(world) -> dict | None:
    world[2].run_once()
    return world[3].get("/api/sync/station").json()["station"]["library_problem"]


def test_a_library_the_server_cannot_write_is_reported_without_file_names(world):
    """Dossier d'un autre propriétaire sur le NAS (homelab#537) : textes relevés sur Syncthing 2.2.0."""
    app, st, sync, owner, *_ = world
    enable(sync, owner)
    paired(world)
    st.connected = {PC}
    assert library_problem(world) is None
    root = "/var/syncthing/instances/test/library/2025"
    chmod = f"syncing: handling dir (setting permissions): chmod {root}: operation not permitted"
    denied = f"syncing: finishing: opening temp file: open {root}/.syncthing.0.jpg.tmp: permission denied"
    st.errors[LIBRARY] = [{"path": "2025", "error": chmod}, {"path": "2025/0.jpg", "error": denied}]
    assert library_problem(world) == {"errors": 2, "cause": "denied", "deleted": 0, "changed": 0}
    with app.state.core.session() as s:  # la base commune ne nomme aucun fichier
        assert "2025" not in str(s.scalars(select(SyncStation)).one().library_problem)

    st.errors[LIBRARY] = [{"path": "a.jpg", "error": "write: no space left on device"}]
    assert library_problem(world)["cause"] == "full"
    st.errors[LIBRARY] = [{"path": "a.jpg", "error": "quelque chose d'autre"}]
    assert library_problem(world)["cause"] == "other"
    st.errors[LIBRARY] = []
    st.status[LIBRARY] = {"error": "folder marker missing"}
    assert library_problem(world)["cause"] == "stopped"
    st.slow_status = True  # relevé trop lent : le précédent reste, et la synchro n'est pas suspendue
    assert library_problem(world)["cause"] == "stopped"
    st.slow_status = False
    st.status.clear()
    assert library_problem(world) is None


def test_what_was_deleted_on_the_server_is_reported_and_never_reverted(world):
    app, st, sync, owner, *_ = world
    enable(sync, owner)
    paired(world)
    st.connected = {PC}
    st.status[LIBRARY] = {"receiveOnlyChangedDeletes": 8, "receiveOnlyChangedFiles": 1, "receiveOnlyTotalItems": 9}
    st.calls.clear()
    assert library_problem(world) == {"errors": 0, "cause": None, "deleted": 8, "changed": 1}
    sync.run_once(full=True)
    assert not [c for c in st.calls if "revert" in c[1] or "override" in c[1]]


def test_the_console_does_not_trust_a_station_declared_by_a_former_owner(world):
    app, st, sync, owner, *_ = world
    phone_with_a_share(world)
    pc = paired(world)
    with app.state.core.session() as s:
        s.query(User).filter(User.username == "test-owner").one().profile = UserProfile.READER
    sync.run_once()
    assert PC not in st.devices and ATELIER not in st.folders
    assert pc.get("/api/sync/station").status_code == 401  # le jeton ne vaut que pour un propriétaire


def test_a_backup_freezes_the_declaration(world):
    app, st, sync, owner, *_ = world
    enable(sync, owner)
    pc = paired(world)
    inst(app).frozen = True
    assert declare(owner).status_code == 503
    assert pc.post("/api/sync/station/process").status_code == 503
    assert owner.get("/api/sync/station").status_code == 200
    # le PC le lit avant de publier la bibliothèque (homelab#508)
    assert pc.get("/api/sync/station").json()["backup_in_progress"] is True


def test_without_the_instances_volume_the_library_is_not_shared(world):
    """Compose sans le volume `GALADRIEL_DATA/instances` : l'atelier marche, la bibliothèque est signalée."""
    app, st, sync, owner, *_ = world
    enable(sync, owner)
    paired(world)
    st.instances_mounted = False
    sync.run_once()
    assert ATELIER in st.folders and LIBRARY not in st.folders
    assert "volume des instances" in owner.get("/api/sync/station").json()["error"]
    st.instances_mounted = True
    sync.run_once(full=True)
    assert st.folders[LIBRARY]["type"] == "receiveonly"
