"""Étanchéité (homelab#459) : deux instances jumelles, toutes les routes de l'API parcourues avec la session de l'une et
les identifiants de l'autre.

Les deux ont les mêmes dossiers, les mêmes noms de fichiers et les mêmes numéros en base : une route qui se tromperait
d'instance trouverait quelque chose à répondre. Seuls les textes (« secret-alpha », « secret-beta ») et les images les
distinguent. Les routes viennent de l'application elle-même : une nouvelle route est parcourue sans rien ajouter ici
(un corps valide dans `BODIES` la fait seulement aller plus loin qu'un 422).
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
import subprocess
from datetime import timedelta
from pathlib import Path

import numpy as np
import pytest
from conftest import (
    PASSWORD,
    authed,
    front_operations,
    instance_operations,
    make_instance,
    open_lot,
    operations,
    served,
)
from fastapi.testclient import TestClient
from PIL import Image
from test_video import clip

from app.auth.policy import EDITOR_ONLY, ROUTES
from app.auth.sessions import utcnow
from app.config import Settings
from app.db.core import Passkey, SyncDevice, SyncFolder, SyncState, TrustedDevice, User
from app.mail.queue import set_enabled
from app.main import create_app
from app.people import engine
from app.people.engine import Found
from app.sync.device_id import from_bytes

A, B = "alpha", "beta"
COLORS = {A: (200, 30, 30), B: (30, 30, 200)}
REL = "2001/Noël/a.jpg"
# Écritures non rejouées : la connexion, et l'ouverture d'un lien secret, seul passage voulu d'une instance à l'autre
# (test_a_secret_link_opens_its_own_instance_whoever_is_connected).
SKIP = {
    ("POST", "/api/auth/logout"),
    ("POST", "/api/auth/login"),
    ("POST", "/api/account/password"),
    ("POST", "/api/auth/forgot"),
    ("POST", "/api/auth/link"),
    ("POST", "/api/auth/link/password"),
    ("POST", "/api/shared/open"),
    # Double authentification (homelab#419) : la connexion et son propre compte, avec un code ; tests/test_twofactor.py.
    ("POST", "/api/auth/totp"),
    ("POST", "/api/auth/enroll/setup"),
    ("POST", "/api/auth/enroll/enable"),
    ("POST", "/api/auth/trust"),
    ("POST", "/api/account/totp/setup"),
    ("POST", "/api/account/totp/enable"),
    ("POST", "/api/account/totp/disable"),
    # Clés d'accès (homelab#419) : une signature est nécessaire ; tests/test_passkeys.py.
    ("POST", "/api/auth/passkey"),
    ("POST", "/api/auth/passkey/options"),
    ("POST", "/api/account/passkeys"),
    ("POST", "/api/account/passkeys/options"),
}


def station_id(name: str) -> str:
    return from_bytes(hashlib.sha256(f"pc-{name}".encode()).digest())


def secret(name: str) -> str:
    return f"secret-{name}"


def jpeg(path: Path, name: str, shade: int = 0) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    r, g, b = COLORS[name]
    Image.new("RGB", (1600, 1200), (r, g + shade, b)).save(path, "JPEG")


def fill(app, name: str) -> dict:
    """Peuple une instance, toujours dans le même ordre, et rend les valeurs des paramètres de ses routes."""
    inst, admin = served(app, name).instance, authed(app, "owner", f"admin-{name}", instance=name)
    viewer = authed(app, "reader", f"viewer-{name}", instance=name)
    paths, mark = inst.paths, secret(name)
    with app.state.core.session() as s:  # une adresse : les écritures qui envoient un e-mail doivent aboutir
        s.query(User).filter(User.username == f"viewer-{name}").one().email = f"viewer@{name}.example"
    for i, rel in enumerate((REL, "2001/Noël/b.jpg", "2002/Été/c.jpg")):
        jpeg(paths.library / rel, name, i)
        subprocess.run(
            ["exiftool", "-q", "-overwrite_original", f"-ImageDescription={mark} {i}", f"-Subject={mark}",
             "-DateTimeOriginal=2001:12:25 10:00:00", str(paths.library / rel)],
            check=True,
        )  # fmt: skip
    clip(paths.library / "2001/Noël/v.mp4", f"-Keys:Title={mark}", blue=40 if name == A else 220)
    assert inst.scanner().scan().complete
    users = {u["username"]: u["id"] for u in admin.get("/api/users").json()}
    folders = {f["rel_path"]: f["id"] for f in admin.get("/api/library/folders").json()}
    tag = next(t["id"] for t in admin.get("/api/library/tags").json() if t["name"] == mark)
    items = admin.get("/api/library/photos").json()["items"]
    uid = next(p["uid"] for p in items if not p["video"])

    def ok(r):
        assert r.status_code < 300, (r.request.url, r.text)
        return r.json() if r.content else None

    album = ok(admin.post("/api/library/albums", json={"name": mark, "tags": [tag]}))
    share = ok(
        admin.post(
            "/api/shares",
            json={"name": mark, "folders": [folders[""]], "users": [users[f"viewer-{name}"]], "allow_download": True,
                  "show_people": True, "secret": {}},
        )
    )  # fmt: skip
    op = ok(
        admin.post("/api/library/ops", json={"kind": "create_folder", "parent": folders["2001"], "name": f"{mark}-op"})
    )
    saved = ok(
        admin.post(
            "/api/library/folder-edit",
            json={"folder": folders["2001"], "new": [{"key": "new-1", "name": f"{mark}-save"}]},
        )
    )
    # atelier : un lot ouvert (mêmes noms des deux côtés), un groupe, et un lot en attente dans la boîte d'arrivée
    inst.inbox.stable_seconds = 0
    clip(paths.inbox / "lot" / "zz.mp4", f"-Keys:Title={mark}", blue=40 if name == A else 220)
    jpeg(paths.inbox / "lot" / "x.jpg", name)
    jpeg(paths.inbox / "lot" / "y.jpg", name, 9)
    jpeg(paths.inbox / "lot" / "z.jpg", name, 18)
    subprocess.run(  # un EXIF propre à l'instance, que seul le bouton (i) montre (homelab#489)
        [
            "exiftool",
            "-q",
            "-overwrite_original",
            f"-UserComment={mark}",
            *map(str, (paths.inbox / "lot").glob("*.jpg")),
        ],
        check=True,
    )
    job = open_lot(admin, admin.get("/api/atelier/inbox").json()[0]["id"])
    assert job["phase"] == "done"
    lid = job["atelier_lot"]  # lot du mois de prise de vue (homelab#480)
    rows = admin.get(f"/api/atelier/lots/{lid}").json()["photos"]
    pids = [p["id"] for p in sorted(rows, key=lambda p: p["video"])]  # la vidéo en dernier
    for pid in pids:
        body = {"description": mark, "place": mark, "geo": {"lat": 47.5, "lon": -3.1}, "state": "checked"}
        ok(admin.patch(f"/api/atelier/photos/{pid}", json=body))
    group = ok(admin.post("/api/atelier/groups", json={"date": "1987", "label": mark, "options": {}}))
    ok(admin.post(f"/api/atelier/groups/{group['id']}/photos", json={"ids": pids[:2]}))
    other = ok(
        admin.post("/api/atelier/groups", json={"date": "1988", "label": mark, "options": {}, "photos": pids[2:]})
    )
    jpeg(paths.inbox / "attente" / "z.jpg", name)
    waiting = admin.get("/api/atelier/inbox").json()[0]["id"]
    # personnes : un visage par photo, un groupe nommé, un visage sans nom, et la copie pour le serveur
    ok(admin.post("/api/people/analyze", json={"folder": folders[""]}))
    inst.people.wait()
    lone = admin.get("/api/people/groups?lone=true").json()
    # doublons : la bibliothèque est analysée, sans quoi une paire ne peut pas être refusée
    inst.duplicates.after_scan()
    inst.duplicates.wait()
    ok(admin.post("/api/people/actions", json={"kind": "attach", "groups": [lone[0]["id"]], "name": f"{mark} P"}))
    inst.people.wait()
    inst.people.backup.flush()
    person = admin.get("/api/people").json()["people"][0]
    # synchro du téléphone (homelab#471) : activée, et le téléphone d'un opérateur avec un partage, tels que la console
    # les inscrit ; le propriétaire, sans téléphone, peut encore en associer un
    ok(admin.put("/api/settings/sync", json={"enabled": True}))
    phone = from_bytes(hashlib.sha256(f"tel-{name}".encode()).digest())
    authed(app, "operator", f"op-{name}", instance=name)
    with app.state.core.session() as s:
        admin_id = s.query(User.id).filter(User.username == f"admin-{name}").scalar()
        dates = {"created_at": utcnow(), "last_used_at": utcnow(), "expires_at": utcnow() + timedelta(days=30)}
        s.add(TrustedDevice(id=f"appareil-{name}", user_id=admin_id, **dates))
        key = {"credential_id": name.encode(), "public_key": b"", "sign_count": 0, "created_at": utcnow()}
        s.add(Passkey(id=f"cle-{name}", user_id=admin_id, name=mark, **key))
        op_id = s.query(User.id).filter(User.username == f"op-{name}").scalar()
        s.add(SyncDevice(device_id=phone, instance_id=name, user_id=op_id, name=mark, added_at=utcnow()))
        s.flush()
        folder = SyncFolder(instance_id=name, user_id=op_id, device_id=phone, label="Scans", remote_id=f"{name}-scans",
                            dirname=f"op-{name} - Scans", created_at=utcnow())  # fmt: skip
        s.add(folder)
        s.flush()
        sync_folder = folder.id
    ok(admin.post("/api/sync/station/pair", json={"device_id": station_id(name), "name": mark}))
    return {
        "name": name,
        "instance": inst,
        "admin": admin,
        "reader": viewer,
        "share": share,
        "pids": pids,
        "uids": [p["uid"] for p in items if not p["video"]][:2],
        "videos": {"library": next(p["uid"] for p in items if p["video"]), "atelier": pids[-1]},
        "other": other["id"],  # second groupe validé
        "users": users,
        "folders": folders,
        "tag": tag,
        "lone": lone[1]["faces"][0]["id"],
        "steps": saved["steps"],
        "params": {
            "share_id": share["id"],
            "uid": uid,
            "size": 320,
            "year": 2001,
            "folder_id": folders["2001"],
            "album_id": album["id"],
            "user_id": users[f"viewer-{name}"],
            "op_id": op["id"],
            "lot_id": waiting,
            "lid": lid,
            "gid": group["id"],
            "session_id": admin.get("/api/account/sessions").json()[0]["id"],
            "device_id": phone,
            "trusted_id": f"appareil-{name}",
            "passkey_id": f"cle-{name}",
            "person_id": person["id"],
            "group_id": lone[0]["id"],
            "face_id": lone[0]["faces"][0]["id"],
            "sync_folder": sync_folder,
        },
    }


class OneFace:
    """Reconnaissance simulée : un visage par photo, jamais deux semblables, et la photo pour vignette."""

    def __init__(self, _models):
        pass

    def faces(self, path, rotate=0):
        vector = np.zeros(128, np.float32)
        vector[sum(path.name.encode()) % 128] = 1
        return [Found((0.1, 0.1, 0.5, 0.5), 0.9, vector, path.read_bytes())]


@pytest.fixture(params=["editor", "viewer"])
def twins(tmp_path, request, monkeypatch):
    """Les jumelles, remplies par le moteur local (`editor`), puis vues aussi comme sur le serveur (`viewer`,
    homelab#509), sans les routes de l'atelier ni des modifications."""
    monkeypatch.setattr(engine, "load", OneFace)
    settings = Settings(data=tmp_path / "data", role="editor")
    make_instance(settings, A)
    make_instance(settings, B)
    app = create_app(settings)
    set_enabled(app.state.core, True)
    with app.state.core.session() as s:  # la console a joint Syncthing : la synchro peut être activée
        s.merge(SyncState(id=1, configured=True, server_device_id=from_bytes(bytes(31) + b"\x01")))
    a, b = fill(app, A), fill(app, B)
    # des jumelles : même photo, même dossier, même album, même lot… d'où l'intérêt du test
    for key in ("uid", "folder_id", "album_id", "lid", "lot_id"):
        assert a["params"][key] == b["params"][key], key
    a["role"] = b["role"] = request.param
    if request.param == "viewer":  # le serveur rouvre les mêmes données : mêmes comptes, mêmes sessions
        app.state.hub.dispose()
        app = create_app(Settings(data=settings.data, role="viewer", totp_key="ab" * 32))
        for world in (a, b):
            world["instance"] = served(app, world["name"]).instance
            for who in ("admin", "reader"):
                client = TestClient(app)
                client.cookies = world[who].cookies
                world[who] = client
    yield app, a, b
    app.state.hub.dispose()


def url_of(pattern: str, world: dict) -> str:
    params = dict(world["params"])
    if pattern.startswith(("/api/atelier/photos/", "/api/people/atelier/")):
        params["uid"] = world["pids"][0]
    if pattern.endswith("/photos/{uid}/video"):
        params["uid"] = world["videos"]["atelier" if pattern.startswith("/api/atelier/") else "library"]
    return re.sub(r"\{(\w+)\}", lambda m: str(params[m.group(1)]), pattern) + (
        f"?q={secret(world['name'])}" if pattern.endswith("/search") else ""
    )


def gets(app) -> list[str]:
    return sorted(p for m, p in operations(app, A) if m == "GET")


def test_nothing_of_an_instance_is_read_from_another(twins):
    """Chaque lecture, avec les identifiants d'alpha : beta n'obtient jamais un texte ni une image d'alpha."""
    app, a, b = twins
    texts, images = [], []
    for pattern in gets(app):
        url = url_of(pattern, a)
        own = a["admin"].get(url)
        for who in ("admin", "reader"):
            other = b[who].get(url)
            assert secret(A) not in other.text.replace(f"?q={secret(A)}", ""), (who, url)
            if own.status_code == 200 and own.headers["content-type"].startswith(("image/", "video/")):
                assert other.content != own.content, (who, url)
        if own.status_code == 200 and own.headers["content-type"].startswith("image/"):
            images.append(pattern)
        elif pattern.endswith("/video"):
            assert own.headers["content-type"] == "video/mp4", (url, own.text)
        elif secret(A) in own.text:
            texts.append(pattern)
        if pattern.startswith("/api/shared/"):  # le partage d'alpha reste le sien, beta (non nommé) n'y entre pas
            assert b["admin"].get(url).status_code == 404, url
            assert own.status_code == 200, (url, own.text)
    # le test mord : alpha, elle, lit bien ses textes et ses images par ces mêmes adresses (sans l'atelier ni les
    # albums sur le serveur)
    least = (20, 8) if a["role"] == "editor" else (12, 5)
    assert len(texts) >= least[0] and len(images) >= least[1], (texts, images)


def test_the_browser_cache_is_not_shared_between_sessions(twins):
    """Même adresse, deux photos : la réponse gardée par le navigateur ne vaut que pour la session qui l'a demandée."""
    app, a, b = twins
    for tail in ("thumb/320", "image"):
        url = f"/api/library/photos/{a['params']['uid']}/{tail}"
        one, two = a["admin"].get(url), b["admin"].get(url)
        assert one.status_code == two.status_code == 200 and one.content != two.content
        assert one.headers["vary"] == two.headers["vary"] == "Cookie"


def bodies(w: dict) -> dict[tuple[str, str], dict]:
    """Des corps valides, avec les identifiants de `w` : les écritures doivent aboutir, pas s'arrêter à un 422."""
    uid, folders, tag, pids = w["params"]["uid"], w["folders"], w["tag"], w["pids"]
    scope = {"folders": [folders[""]], "tags": [tag]}
    op = {"kind": "rename_folder", "folder": folders["2002"], "name": "Renommé"}
    return {
        ("POST", "/api/library/albums"): {"name": "intrus", "tags": [tag]},
        ("POST", "/api/library/albums/preview"): {"tags": [tag]},
        ("PUT", "/api/library/albums/{album_id}"): {"name": "intrus renommé", "tags": [tag]},
        ("POST", "/api/duplicates/refuse"): {"uids": w["uids"]},
        ("POST", "/api/library/tags/apply"): {"uids": [uid], "add": [{"name": "intrus"}]},
        ("POST", "/api/library/edit"): {"uids": [uid], "place": "intrus"},
        ("PATCH", "/api/library/photos/{uid}"): {"description": "intrus", "rotate": 90},
        ("POST", "/api/people/actions"): {"kind": "exclude", "faces": [w["lone"]]},
        ("POST", "/api/people/analyze"): {"folder": folders[""]},
        ("POST", "/api/library/ops"): op,
        ("POST", "/api/library/ops/preview"): op,
        ("POST", "/api/library/folder-edit"): {"folder": folders["2002"], "new": [{"key": "new-1", "name": "intrus"}]},
        ("POST", "/api/library/folder-edit/names/preview"): {"uids": [uid]},
        ("POST", "/api/library/folder-edit/preview"): {
            "folder": folders["2002"],
            "photos": [{"uid": uid, "off": True}],
        },
        ("POST", "/api/library/folder-edit/undo"): {"steps": w["steps"]},
        ("POST", "/api/library/trash/empty"): {"ids": [w["params"]["op_id"]]},
        ("POST", "/api/shares"): {"name": "intrus", **scope},
        ("POST", "/api/shares/preview"): scope,
        ("PATCH", "/api/shares/{share_id}"): {"name": "intrus"},
        ("POST", "/api/shares/{share_id}/secret"): {},
        ("POST", "/api/shares/recipient"): {"email": f"viewer@{w['name']}.example"},
        ("POST", "/api/shared/{share_id}/import"): {"uids": [uid]},
        ("POST", "/api/users"): {"username": "intrus", "profile": "reader"},
        ("PATCH", "/api/users/{user_id}"): {"name": "intrus"},
        ("POST", "/api/users/{user_id}/reset-2fa"): {"password": PASSWORD},
        ("POST", "/api/atelier/execute"): {"groups": None},
        ("POST", "/api/atelier/groups"): {"date": "1990", "label": "intrus"},
        ("PATCH", "/api/atelier/groups/{gid}"): {"label": "intrus"},
        ("POST", "/api/atelier/groups/{gid}/photos"): {"ids": pids[:2]},
        ("POST", "/api/atelier/groups/{gid}/photos/remove"): {"ids": pids[:1]},
        ("PUT", "/api/atelier/groups/{gid}/order"): {"ids": pids[1:2]},  # après le retrait de la première
        ("PUT", "/api/atelier/lots/{lid}/order"): {"ids": pids[::-1]},
        ("POST", "/api/atelier/groups/{gid}/merge"): {"groups": [w["other"]]},
        ("POST", "/api/atelier/groups/{gid}/start"): {"options": {}, "label": "retouche", "date": "1991"},
        ("PATCH", "/api/atelier/photos/{uid}"): {"place": "intrus", "geo": {"lat": 1.0, "lon": 1.0}},
        ("POST", "/api/atelier/photos/discard"): {"ids": pids[:1]},
        ("POST", "/api/atelier/photos/{uid}/duplicate"): {},
        ("POST", "/api/atelier/waiting"): {"ids": pids[2:]},
        ("POST", "/api/atelier/inbox/analyze"): {},
        ("PUT", "/api/account/notifications"): {"inbox": False},
        ("PUT", "/api/settings/security"): {"require_2fa": False, "trusted_days": 7},
        ("PUT", "/api/settings/sync"): {"enabled": True},
        ("POST", "/api/sync/pairing"): {"code": "ABCD"},
        ("POST", "/api/sync/station/pair"): {"device_id": station_id(w["name"]), "name": "intrus"},
        ("PATCH", "/api/sync/station"): {"transfer_delay": 60},
        ("POST", "/api/sync/station/aside"): {"atelier": {"plan.json": [1, 1]}, "library": {"a.jpg": [1, 1]}},
        ("POST", "/api/archive/check"): {"files": [{"path": "lot/a.jpg", "size": 1, "sha256": "0" * 64}]},
    }


def snapshot(app, world: dict) -> dict:
    """Tout ce qui appartient à une instance : ses fichiers, le contenu de sa base, ses comptes et leurs sessions."""
    inst, name = world["instance"], world["name"]
    files = {
        f"{top.name}/{p.relative_to(top)}": hashlib.sha256(p.read_bytes()).hexdigest()
        for top in (inst.paths.root, inst.paths.inbox)  # la boîte d'arrivée est à part (homelab#471)
        for p in sorted(top.rglob("*"))
        if p.is_file() and not p.name.startswith("galadriel.")  # la base est comparée par son contenu
    }
    with sqlite3.connect(inst.paths.database) as c:
        rows = list(c.iterdump())
    with sqlite3.connect(app.state.hub.settings.core_db) as c:
        users = c.execute('SELECT * FROM "user" WHERE instance_id = ? ORDER BY id', (name,)).fetchall()
        sessions = c.execute(
            'SELECT id FROM auth_session WHERE user_id IN (SELECT id FROM "user" WHERE instance_id = ?) ORDER BY id',
            (name,),
        ).fetchall()
        users += c.execute("SELECT * FROM instance WHERE id = ?", (name,)).fetchall()  # et ses réglages
        mails = c.execute("SELECT * FROM mail WHERE instance_id = ? ORDER BY id", (name,)).fetchall()
        sync = [
            c.execute(f"SELECT * FROM {table} WHERE instance_id = ? ORDER BY 1", (name,)).fetchall()
            for table in ("sync_instance", "sync_pairing", "sync_device", "sync_folder", "sync_station")
        ]
        for table in ("trusted_device", "passkey"):
            mine = f'SELECT id FROM {table} WHERE user_id IN (SELECT id FROM "user" WHERE instance_id = ?)'
            sessions += c.execute(mine, (name,)).fetchall()
    return {"files": files, "rows": rows, "users": users, "sessions": sessions, "mails": mails, "sync": sync}


@pytest.mark.parametrize("ids_of", [A, B])
def test_no_write_reaches_another_instance(twins, ids_of):
    """Chaque écriture jouée par beta, avec les identifiants d'alpha puis les siens : rien ne bouge chez alpha."""
    app, a, b = twins
    target = a if ids_of == A else b
    before_a, before_b = snapshot(app, a), snapshot(app, b)
    payloads, done = bodies(target), []
    # à la fin : l'exécution du plan, les suppressions (le lien d'un partage avant le partage), la session
    last = {("DELETE", "/api/account/sessions/{session_id}"): 3, ("POST", "/api/atelier/execute"): 1}
    last[("POST", "/api/atelier/photos/discard")] = 1  # après l'exécution, qui archiverait la photo mise de côté
    last[("POST", "/api/atelier/groups/{gid}/reset")] = -1  # avant de choisir les options
    last[("POST", "/api/atelier/groups/{gid}/check")] = 0.5  # les options choisies
    last[("POST", "/api/atelier/groups/{gid}/merge")] = 0.6  # le groupe validé
    last[("POST", "/api/atelier/waiting")] = 0.7
    last[("POST", "/api/atelier/photos/{uid}/duplicate")] = (
        0.2  # après l'ordre du lot, qui en reprend toutes les photos
    )
    last[("POST", "/api/atelier/lots/{lid}/archive")] = 1.5  # après l'analyse, et les autres écritures du lot
    writes = sorted(
        (op for op in operations(app, B) - SKIP if op[0] != "GET"),
        key=lambda op: (last.get(op, 2 if op[0] == "DELETE" else 0), -len(op[1]) if op[0] == "DELETE" else 0, op),
    )
    for op in writes:
        method, pattern = op
        url = url_of(pattern, target)
        if op == ("PUT", "/api/archive/files"):  # corps brut : le fichier lui-même, et son empreinte
            data = secret(target["name"]).encode()
            headers = {"X-Sha256": hashlib.sha256(data).hexdigest()}
            r = b["admin"].put(f"{url}?path=lot/a.txt", content=data, headers=headers)
        else:
            r = b["admin"].request(method, url, json=payloads.get(op, {}))
        assert secret(A) not in r.text, op
        if r.status_code < 300:
            done.append(op)
        b["instance"].plan_run.wait(60)
        b["instance"].scan_job.wait(60)
        b["instance"].people.wait(60)
        b["instance"].duplicates.wait(60)
    assert snapshot(app, a) == before_a
    # le test mord : avec ses propres identifiants, beta réussit toutes ces écritures (son groupe, exporté, n'existe
    # plus au moment de le supprimer ; ses propres photos sont déjà dans sa bibliothèque, il n'y a rien à importer)
    assert snapshot(app, b) != before_b
    if ids_of == B:
        assert set(writes) - set(done) == {
            ("DELETE", "/api/atelier/groups/{gid}"),
            ("POST", "/api/shared/{share_id}/import"),
            # le moteur local n'a pas de double authentification (homelab#419)
            *(
                [("POST", "/api/users/{user_id}/reset-2fa"), ("PUT", "/api/settings/security")]
                if a["role"] == "editor"
                else []
            ),
        } & set(writes)
    else:
        assert len(done) >= (15 if a["role"] == "editor" else 8), done


def test_accounts_shares_and_sessions_of_another_instance_do_not_exist(twins):
    app, a, b = twins
    admin, share, user = b["admin"], a["params"]["share_id"], a["params"]["user_id"]
    for method, url in (
        ("GET", f"/api/shares/{share}"),
        ("DELETE", f"/api/shares/{share}"),
        ("DELETE", f"/api/users/{user}"),
        ("POST", f"/api/users/{user}/send-link"),
        ("DELETE", f"/api/account/sessions/{a['params']['session_id']}"),
    ):
        assert admin.request(method, url).status_code == 404, url


def test_a_secret_link_opens_its_own_instance_whoever_is_connected(twins):
    """Un compte de beta, connecté, ouvre le lien d'alpha : il voit ce partage-là, et toujours rien d'autre d'alpha."""
    app, a, b = twins
    sid = a["params"]["share_id"]
    for client in (TestClient(app), b["admin"]):
        assert client.get(f"/api/shared/{sid}/photos").status_code in (401, 404)
        r = client.post("/api/shared/open", json={"token": a["share"]["link_token"]})
        assert r.status_code == 200 and r.json()["id"] == sid and r.json()["name"] == secret(A)
        image = client.get(f"/api/shared/{sid}/photos/{a['params']['uid']}/image")
        assert image.content == (a["instance"].paths.library / REL).read_bytes()
        assert client.get(f"/api/shares/{sid}").status_code in (401, 404)
    own = b["admin"].get(f"/api/library/photos/{a['params']['uid']}/image")
    assert own.content == (b["instance"].paths.library / REL).read_bytes()


def test_every_route_is_really_visited(twins):
    """Aucune route d'instance ne manque à l'appel : mêmes routes des deux côtés, toutes classées."""
    app, a, _ = twins
    assert instance_operations(app, A) == instance_operations(app, B)
    assert operations(app, A) == (set(ROUTES) if a["role"] == "editor" else set(ROUTES) - EDITOR_ONLY)
    assert SKIP <= front_operations(app)  # aucune route d'une instance n'est sautée


def test_a_share_opens_to_an_account_of_another_instance(twins):
    """Partage entre instances (homelab#461) : alpha ouvre un partage au propriétaire et à un lecteur de beta. Ils le
    trouvent dans « Partagés avec moi », le consultent ; seul le propriétaire peut copier des photos dans sa boîte
    d'arrivée, et seulement si le partage autorise le téléchargement. Rien ne s'écrit chez alpha que son audit."""
    app, a, b = twins
    owner_b, reader_b = b["admin"], b["reader"]
    # un destinataire se trouve par son adresse exacte, dans n'importe quelle instance ; jamais par un morceau
    with app.state.core.session() as s:
        s.query(User).filter(User.username == "admin-beta").one().email = "admin@beta.example"
    found = a["admin"].post("/api/shares/recipient", json={"email": "Admin@Beta.example "})
    assert found.status_code == 200 and found.json()["instance"] == "Instance beta"
    assert a["admin"].post("/api/shares/recipient", json={"email": "beta.example"}).status_code == 404
    assert a["admin"].post("/api/shares/recipient", json={"email": "viewer@alpha.example"}).json()["instance"] is None
    assert reader_b.post("/api/shares/recipient", json={"email": "admin@beta.example"}).status_code == 403
    ids = [found.json()["id"], b["params"]["user_id"]]
    body = {
        "name": "Pour beta",
        "folders": [a["folders"]["2001"]],
        "users": ids,
        "allow_download": True,
        "show_people": True,
    }
    share = a["admin"].post("/api/shares", json=body).json()
    sid, uid = share["id"], a["params"]["uid"]
    assert {p["instance"] for p in share["people"]} == {"Instance beta"}

    for client in (owner_b, reader_b):
        mine = {x["id"]: x for x in client.get("/api/shares/mine").json()}
        assert mine[sid]["instance"] == "Instance alpha" and mine[sid]["photos"] == 3  # deux photos, une vidéo
        assert a["share"]["id"] not in mine  # le partage d'alpha à son propre lecteur ne les regarde pas
        image = client.get(f"/api/shared/{sid}/photos/{uid}/image")
        assert image.content == (a["instance"].paths.library / REL).read_bytes()
        info = client.get(f"/api/shared/{sid}/info").json()
        assert info["owner_preview"] is False and info["can_copy"] is (client is owner_b)
    # le lecteur d'alpha voit toujours son partage, marqué comme venant de chez lui
    assert {x["id"]: x["instance"] for x in a["reader"].get("/api/shares/mine").json()}[a["share"]["id"]] is None

    before = snapshot(app, a)
    inbox = b["instance"].paths.inbox
    lots = {p.name for p in inbox.iterdir()}
    assert reader_b.post(f"/api/shared/{sid}/import", json={"uids": [uid]}).status_code == 403
    assert a["admin"].post(f"/api/shared/{sid}/import", json={"uids": [uid]}).status_code == 409
    uids = [p["uid"] for p in owner_b.get(f"/api/shared/{sid}/photos").json()["items"]]
    r = owner_b.post(f"/api/shared/{sid}/import", json={"uids": uids})
    assert r.status_code == 200, r.text
    new = {p.name for p in inbox.iterdir()} - lots
    assert new == {r.json()["lot"]} and r.json()["lot"].endswith(" - Pour beta") and r.json()["photos"] == 3
    assert sorted(p.name for p in (inbox / r.json()["lot"]).iterdir()) == ["a.jpg", "b.jpg", "v.mp4"]
    # la photo d'alpha (les jumelles ont les mêmes numéros : c'est bien le fichier d'alpha qui est copié)
    assert (inbox / r.json()["lot"] / "a.jpg").read_bytes() == (a["instance"].paths.library / REL).read_bytes()
    assert not [p for p in inbox.iterdir() if p.name.startswith(".import-")]
    after = snapshot(app, a)
    # seul ajout chez alpha : sa copie gardée de la photo servie, sans la référence à l'original (homelab#521)
    added = after["files"].keys() - before["files"].keys()
    assert all("library-previews" in f and f.endswith("-partage.jpg") for f in added)
    assert {f: h for f, h in after["files"].items() if f not in added} == before["files"] and after["users"] == before[
        "users"
    ]
    assert [r for r in after["rows"] if "audit_event" not in r] == [r for r in before["rows"] if "audit_event" not in r]
    # une photo hors du partage : refusée, rien n'est déposé
    hors = a["admin"].get("/api/library/photos").json()["items"]
    elsewhere = next(p["uid"] for p in hors if p["uid"] not in uids)
    assert owner_b.post(f"/api/shared/{sid}/import", json={"uids": [elsewhere]}).status_code == 404
    # sans téléchargement autorisé, pas de copie
    assert a["admin"].patch(f"/api/shares/{sid}", json={"allow_download": False}).status_code == 200
    assert owner_b.post(f"/api/shared/{sid}/import", json={"uids": uids}).status_code == 403
    assert {p.name for p in inbox.iterdir()} - lots == new


def test_the_owner_of_another_instance_is_only_a_recipient(twins):
    """Le propriétaire de beta n'a pas l'aperçu de propriétaire d'un partage d'alpha : désactivé, il disparaît pour
    lui comme pour les autres destinataires."""
    app, a, b = twins
    with app.state.core.session() as s:
        beta = s.query(User).filter(User.username == "admin-beta").one().id
    body = {"name": "Brouillon", "folders": [a["folders"][""]], "users": [beta], "active": False}
    sid = a["admin"].post("/api/shares", json=body).json()["id"]
    assert a["admin"].get(f"/api/shared/{sid}/info").json()["owner_preview"] is True
    assert b["admin"].get(f"/api/shared/{sid}/info").status_code == 404
    assert b["admin"].get(f"/api/shared/{sid}/photos").status_code == 404
    assert sid not in {x["id"] for x in b["admin"].get("/api/shares/mine").json()}
    # et le propriétaire d'alpha ne peut pas le nommer destinataire de ses propres partages
    with app.state.core.session() as s:
        alpha = s.query(User).filter(User.username == "admin-alpha").one().id
    body = {"name": "x", "folders": [a["folders"][""]], "users": [alpha]}
    assert a["admin"].post("/api/shares", json=body).status_code == 422
