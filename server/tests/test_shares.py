"""Partages (homelab#426, #427) : gestion, accès par comptes nommés et par lien secret, contrôle côté serveur."""

import json
import logging
import re
import subprocess
import time
from datetime import date, datetime, timedelta
from pathlib import PurePosixPath

import pytest
from conftest import authed, inst
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from test_scope import SUB, A, B, world  # noqa: F401

from app import server_settings
from app.db.models import AuditEvent, Folder, Photo, Share, ShareGrant, ShareUser, Tag, TagCategory
from app.library.scanner import photo_search_text
from app.shares import _end_of_day, _on, _sha256, share_of

HASHED = "never"


@pytest.fixture
def env(paths, world):  # noqa: F811
    app, ids, uids, settings = world
    # Un vrai fichier JPEG, avec GPS, pour une photo d'Alpha.
    src = paths.library / A / "a1.jpg"
    src.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 48), (120, 90, 60)).save(src, "JPEG")
    subprocess.run(
        [
            "exiftool",
            "-overwrite_original",
            "-GPSLatitude=47.48",
            "-GPSLatitudeRef=N",
            "-GPSLongitude=3.1",
            "-GPSLongitudeRef=W",
            "-Make=Samsung",
            str(src),
        ],
        check=True,
        capture_output=True,
    )
    admin = authed(app)
    claire, paul = authed(app, "reader", "claire"), authed(app, "reader", "paul")
    users = {u["username"]: u["id"] for u in admin.get("/api/users").json()}
    return {
        "app": app,
        "ids": ids,
        "uids": uids,
        "settings": settings,
        "paths": paths,
        "admin": admin,
        "claire": claire,
        "paul": paul,
        "users": users,
        "anon": TestClient(app),
        "a1": uids[f"{A}/a1.jpg"],
        "b2": uids[f"{B}/b2.jpg"],
    }


def make(env, **kw):
    ids = env["ids"]
    body = {
        "name": "Vacances",
        "folders": [ids[f"folder:{A}"]],
        "tags": [],
        "users": [env["users"]["claire"]],
        **kw,
    }
    r = env["admin"].post("/api/shares", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def names(client, sid, **params):
    out, cursor = [], None
    while True:
        r = client.get(f"/api/shared/{sid}/photos", params={**params, **({"cursor": cursor} if cursor else {})})
        assert r.status_code == 200, r.text
        out += [i["name"] for i in r.json()["items"]]
        cursor = r.json()["next"]
        if not cursor:
            return sorted(out)


# --- gérer les partages (#426) --------------------------------------------------------------------------------------


def test_admin_creates_lists_updates_and_revokes(env):
    admin = env["admin"]
    share = make(env, description="Pour la famille", tags=[env["ids"]["tag:famille"]])
    assert share["status"] == "active" and share["photos"] == 4  # Alpha (3) + b1 taguée famille
    assert [f["rel_path"] for f in share["folders"]] == [A] and [t["name"] for t in share["tags"]] == ["famille"]
    assert [p["username"] for p in share["people"]] == ["claire"] and share["secret"]["enabled"] is False
    assert admin.get("/api/shares").json()[0]["id"] == share["id"]
    r = admin.patch(f"/api/shares/{share['id']}", json={"name": "Autre nom", "allow_download": True, "tags": []})
    assert r.status_code == 200 and r.json()["name"] == "Autre nom" and r.json()["photos"] == 3
    assert r.json()["allow_download"] is True and r.json()["folders"][0]["rel_path"] == A
    assert admin.delete(f"/api/shares/{share['id']}").status_code == 200
    assert admin.get(f"/api/shares/{share['id']}").status_code == 404
    assert admin.get("/api/shares").json() == []


def test_validation(env):
    admin, ids = env["admin"], env["ids"]
    base = {"name": "x", "folders": [ids[f"folder:{A}"]], "users": []}
    assert admin.post("/api/shares", json={**base, "folders": []}).status_code == 422  # périmètre vide
    assert admin.post("/api/shares", json={**base, "folders": [99999]}).status_code == 422
    assert admin.post("/api/shares", json={**base, "tags": [99999]}).status_code == 422
    assert admin.post("/api/shares", json={**base, "users": [99999]}).status_code == 422
    admin_id = env["users"]["test-owner"]
    assert admin.post("/api/shares", json={**base, "users": [admin_id]}).status_code == 422  # seuls les viewers
    assert admin.post("/api/shares", json={**base, "expires_on": "31/12/2026"}).status_code == 422
    assert admin.post("/api/shares", json={**base, "name": ""}).status_code == 422
    assert admin.post("/api/shares", json={**base, "secret": {"password": "abc"}}).status_code == 422
    assert admin.get("/api/shares").json() == []


def test_only_owners_manage_shares(env):
    share = make(env)
    env["operator"] = authed(env["app"], "operator")
    for who in ("claire", "paul", "operator", "anon"):
        c = env[who]
        assert c.get("/api/shares").status_code in (401, 403)
        assert c.post("/api/shares", json={"name": "x", "folders": [1]}).status_code in (401, 403)
        assert c.patch(f"/api/shares/{share['id']}", json={"active": False}).status_code in (401, 403)
        assert c.delete(f"/api/shares/{share['id']}").status_code in (401, 403)
        assert c.post("/api/shares/preview", json={"folders": [1]}).status_code in (401, 403)
        assert c.get("/api/shares/choices").status_code in (401, 403)
        assert c.post("/api/shares/recipient", json={"email": "a@b.fr"}).status_code in (401, 403)
        for method in ("get", "post", "delete"):
            assert getattr(c, method)(f"/api/shares/{share['id']}/secret").status_code in (401, 403)
    assert env["admin"].get(f"/api/shares/{share['id']}").json()["active"] is True  # rien n'a bougé


def test_status_active_expired_disabled(env):
    admin = env["admin"]
    share = make(env)
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    assert admin.patch(f"/api/shares/{share['id']}", json={"expires_on": yesterday}).json()["status"] == "expired"
    assert admin.patch(f"/api/shares/{share['id']}", json={"expires_on": tomorrow}).json()["status"] == "active"
    out = admin.patch(f"/api/shares/{share['id']}", json={"active": False}).json()
    assert out["status"] == "disabled" and out["expires_on"] == tomorrow


def test_preview_of_a_scope(env):
    r = env["admin"].post("/api/shares/preview", json={"folders": [env["ids"][f"folder:{A}"]], "tags": []})
    assert r.status_code == 200
    body = r.json()
    assert body["photos"] == 3 and body["with_gps"] == 3 and len(body["cover"]) == 3 and body["undated"] == 3


def test_a_share_is_known_by_a_random_public_id(env):
    """Les compteurs `id` se répètent d'une instance à l'autre : ils ne sortent jamais de l'API (homelab#459)."""
    share = make(env)
    assert re.fullmatch(r"[0-9a-f]{16}", share["id"]) and make(env)["id"] != share["id"]
    assert env["admin"].get("/api/shares/1").status_code == 404
    assert env["admin"].get("/api/shared/1/info").status_code == 404


def test_the_link_carries_the_public_address_of_the_server(env):
    """Écran Réglages de la console (homelab#519) : sans elle, `public_url` est vide et l'interface prend la sienne."""
    admin, core = env["admin"], env["app"].state.core
    assert secret_share(env)["public_url"] is None
    server_settings.write(core, server_settings.Values(public_url="https://photos.example.org"))
    share = secret_share(env)
    url = f"/api/shares/{share['id']}/secret"
    for body in (share, admin.get(url).json(), admin.post(url, json={}).json()):
        assert body["public_url"] == "https://photos.example.org" and body["link_token"]
    assert "photos.example.org" not in admin.get("/api/shares").text


def test_choices_say_what_can_be_shared_and_with_whom(env):
    ids = env["ids"]
    with inst(env["app"]).db.session() as s:
        s.get(Folder, ids[f"folder:{A}"]).uid = "a" * 32
        s.add(Tag(category=TagCategory.PLACE, name="jamais posé"))
    body = env["admin"].get("/api/shares/choices").json()
    folders = {f["rel_path"]: f for f in body["folders"]}
    assert folders[A] == {"id": ids[f"folder:{A}"], "uid": "a" * 32, "rel_path": A, "name": "Alpha", "total": 3}
    assert folders[B]["uid"] is None and [t["name"] for t in body["tags"]] == ["famille", "secret"]
    # les comptes que l'on peut nommer : pas le propriétaire, et sans leur adresse e-mail
    assert [p["username"] for p in body["people"]] == ["claire", "paul"]
    assert set(body["people"][0]) == {"id", "username", "name"} and body["mail"] is False
    local = {f["rel_path"]: f for f in env["admin"].get("/api/library/folders").json()}
    assert local[A]["uid"] == "a" * 32
    share = make(env)
    assert "uid" not in env["claire"].get(f"/api/shared/{share['id']}/folders").json()[0]


# --- accès par comptes nommés (#427) --------------------------------------------------------------------------------


def test_a_named_viewer_sees_only_the_share_and_only_if_named(env):
    share = make(env)
    sid = env["claire"]
    assert names(env["claire"], share["id"]) == ["a1.jpg", "a2.jpg", "s1.jpg"]
    assert env["claire"].get(f"/api/shared/{share['id']}/info").json()["name"] == "Vacances"
    assert env["paul"].get(f"/api/shared/{share['id']}/photos").status_code == 404  # compte non nommé
    assert env["anon"].get(f"/api/shared/{share['id']}/photos").status_code == 401
    assert names(env["admin"], share["id"]) == ["a1.jpg", "a2.jpg", "s1.jpg"]  # le propriétaire a un aperçu
    assert env["admin"].get(f"/api/shared/{share['id']}/info").json()["owner_preview"] is True
    assert sid is not None


def test_a_share_shows_only_its_photos_to_someone_who_sees_them_all(env):
    share = make(env)
    assert env["claire"].get("/api/library/summary").json()["total"] == 6  # un lecteur voit toute la bibliothèque
    assert len(names(env["claire"], share["id"])) == 3  # sa galerie, elle, s'arrête au partage
    mine = env["claire"].get("/api/shares/mine").json()
    assert mine[0]["id"] == share["id"] and mine[0]["photos"] == 3
    assert mine[0]["cover"] in env["uids"].values()


def test_outside_the_share_nothing_is_reachable(env):
    share = make(env)
    c, sid = env["claire"], share["id"]
    for rel in (f"{B}/b1.jpg", f"{B}/b2.jpg", f"{B}/b3.jpg"):
        uid = env["uids"][rel]
        for tail in ("", "/thumb/320", "/image"):
            assert c.get(f"/api/shared/{sid}/photos/{uid}{tail}").status_code == 404, (rel, tail)
        # le téléchargement est refusé d'emblée quand le partage ne l'autorise pas, quelle que soit la photo
        assert c.get(f"/api/shared/{sid}/photos/{uid}/download").status_code == 403
    folders = {f["rel_path"] for f in c.get(f"/api/shared/{sid}/folders").json()}
    assert folders == {"", "2001", A, SUB}
    assert c.get(f"/api/shared/{sid}/folders/{env['ids']['folder:' + B]}").status_code == 404
    assert c.get(f"/api/shared/{sid}/tags").json()[0]["count"] == 1  # famille : a1 seulement dans ce périmètre
    assert c.get(f"/api/shared/{sid}/search", params={"q": "b2"}).json()["items"] == []
    assert c.get(f"/api/shared/{sid}/summary").json()["albums"] == []


def test_a_share_is_read_only_and_has_no_albums_or_originals(env):
    share = make(env)
    c, sid, a1 = env["claire"], share["id"], env["a1"]
    for method, url in (
        ("patch", f"/api/shared/{sid}/photos/{a1}"),
        ("put", f"/api/shared/{sid}/photos/{a1}/favorite"),
        ("post", f"/api/shared/{sid}/edit"),
        ("post", f"/api/shared/{sid}/tags/apply"),
        ("post", f"/api/shared/{sid}/scan"),
        ("get", f"/api/shared/{sid}/albums"),
        ("get", f"/api/shared/{sid}/places"),
        ("get", f"/api/shared/{sid}/undated"),
        ("get", f"/api/shared/{sid}/map?zoom=2&bbox=-85,-180,85,180"),
        ("get", f"/api/shared/{sid}/map/folders?bbox=-85,-180,85,180"),
        ("get", f"/api/shared/{sid}/photos/{a1}/original"),
    ):
        assert getattr(c, method)(url).status_code in (403, 404, 405), (method, url)
    # chercher par zone, de plus en plus petite, donnerait le lieu exact même masqué
    assert c.get(f"/api/shared/{sid}/photos?bbox=-85,-180,85,180").status_code == 422
    detail = c.get(f"/api/shared/{sid}/photos/{a1}").json()
    assert detail["albums"] == [] and detail["favorite"] is False


def test_mine_lists_only_open_shares_of_the_account(env):
    admin = env["admin"]
    open_share = make(env, name="Ouvert")
    off = make(env, name="Coupé")
    admin.patch(f"/api/shares/{off['id']}", json={"active": False})
    make(env, name="Pour paul", users=[env["users"]["paul"]])
    got = env["claire"].get("/api/shares/mine").json()
    assert [(s["name"], s["photos"]) for s in got] == [("Ouvert", 3)]
    assert got[0]["id"] == open_share["id"] and "created_by" not in got[0] and "folders" not in got[0]


def test_disable_expire_and_revoke_cut_access_at_once(env):
    admin = env["admin"]
    share = make(env)
    sid, c = share["id"], env["claire"]
    assert c.get(f"/api/shared/{sid}/photos").status_code == 200
    admin.patch(f"/api/shares/{sid}", json={"active": False})
    assert c.get(f"/api/shared/{sid}/photos").status_code == 404
    admin.patch(f"/api/shares/{sid}", json={"active": True})
    assert c.get(f"/api/shared/{sid}/photos").status_code == 200
    admin.patch(f"/api/shares/{sid}", json={"expires_on": (date.today() - timedelta(days=1)).isoformat()})
    assert c.get(f"/api/shared/{sid}/photos").status_code == 404
    assert env["admin"].get(f"/api/shared/{sid}/photos").status_code == 200  # l'administrateur voit toujours
    admin.patch(f"/api/shares/{sid}", json={"expires_on": None})
    assert c.get(f"/api/shared/{sid}/photos").status_code == 200
    admin.delete(f"/api/shares/{sid}")
    assert c.get(f"/api/shared/{sid}/photos").status_code == 404


def test_removing_a_person_or_the_scope_applies_at_once(env):
    admin = env["admin"]
    share = make(env, users=[env["users"]["claire"], env["users"]["paul"]])
    sid = share["id"]
    assert names(env["paul"], sid)
    admin.patch(f"/api/shares/{sid}", json={"users": [env["users"]["claire"]]})
    assert env["paul"].get(f"/api/shared/{sid}/photos").status_code == 404
    admin.patch(f"/api/shares/{sid}", json={"folders": [env["ids"]["folder:" + SUB]]})
    assert names(env["claire"], sid) == ["s1.jpg"]


def test_deleting_an_account_removes_it_from_its_shares(env):
    share = make(env)
    uid = env["users"]["claire"]
    # le compte est dans la base commune, le partage dans celle de l'instance : la suppression nettoie les deux
    assert env["admin"].delete(f"/api/users/{uid}").status_code == 200
    with inst(env["app"]).db.session() as s:
        assert share_of(s, share["id"]) is not None
        assert s.scalar(select(ShareUser)) is None


# --- lien secret (#427) ---------------------------------------------------------------------------------------------


def secret_share(env, **secret):
    return make(env, users=[], secret=secret or {})


def open_link(c, token, password=None):
    return c.post("/api/shared/open", json={"token": token, **({"password": password} if password else {})})


def test_a_secret_link_opens_the_share_for_anyone_who_knows_it(env):
    share = secret_share(env)
    token, sid = share["link_token"], share["id"]
    assert token and len(token) >= 40
    anon = env["anon"]
    assert anon.get(f"/api/shared/{sid}/photos").status_code == 401
    r = open_link(anon, token)
    assert r.status_code == 200 and r.json()["name"] == "Vacances" and "folders" not in r.json()
    assert names(anon, sid) == ["a1.jpg", "a2.jpg", "s1.jpg"]
    assert anon.get(f"/api/shared/{sid}/info").json()["name"] == "Vacances"
    # un autre navigateur, sans le cookie, n'a rien
    assert TestClient(env["app"]).get(f"/api/shared/{sid}/photos").status_code == 401
    # le cookie ne vaut que pour ce partage
    other = secret_share(env)
    assert anon.get(f"/api/shared/{other['id']}/photos").status_code == 401


def stored(env) -> list[tuple]:
    """Ce que la base garde du lien de chaque partage."""
    with inst(env["app"]).db.session() as s:
        return list(s.execute(select(Share.secret_hash, Share.secret_token, Share.secret_password_hash)).all())


def test_only_the_dedicated_route_shows_the_link_again(env):
    """« Afficher le lien » (homelab#520) : le même lien, autant de fois qu'on veut, et par cette route seulement."""
    admin, share = env["admin"], secret_share(env, password="un secret")
    token, sid = share["link_token"], share["id"]
    for _ in range(2):
        r = admin.get(f"/api/shares/{sid}/secret")
        assert r.status_code == 200 and r.json() == {
            "link_token": token,
            "public_url": None,
        }  # ni mot de passe, ni empreinte
        assert r.headers["cache-control"] == "no-store"
    assert open_link(env["anon"], token, "un secret").status_code == 200  # le relire ne l'a pas changé
    ways = [
        admin.get("/api/shares"),
        admin.get(f"/api/shares/{sid}"),
        admin.patch(f"/api/shares/{sid}", json={"name": "Renommé"}),
        admin.get(f"/api/shared/{sid}/info"),
        admin.get("/api/settings/status"),
        admin.get("/api/settings/log"),
    ]
    for r in ways:
        assert r.status_code == 200 and token not in r.text, r.url
        assert _sha256(token) not in r.text and "un secret" not in r.text, r.url
    assert ways[1].json()["secret"] == {"enabled": True, "readable": True, "password": True, "expires_on": None}
    for who in ("claire", "paul", "anon"):
        assert env[who].get(f"/api/shares/{sid}/secret").status_code in (401, 403), who
    assert authed(env["app"], "operator").get(f"/api/shares/{sid}/secret").status_code == 403


def test_a_link_made_before_can_not_be_shown_but_still_opens(env):
    """Avant homelab#520, seule l'empreinte était gardée : le lien marche, mais ne se retrouve pas."""
    admin, share = env["admin"], secret_share(env)
    url = f"/api/shares/{share['id']}/secret"
    with inst(env["app"]).db.session() as s:
        share_of(s, share["id"]).secret_token = None
    assert admin.get(f"/api/shares/{share['id']}").json()["secret"]["readable"] is False
    r = admin.get(url)
    assert r.status_code == 410 and r.json()["detail"] == "link_not_kept"
    assert open_link(env["anon"], share["link_token"]).status_code == 200
    new = admin.post(url, json={}).json()  # « Nouveau lien »
    assert new["secret"]["readable"] is True and admin.get(url).json()["link_token"] == new["link_token"]


def test_the_kept_link_goes_with_the_link_and_the_share(env):
    admin, share = env["admin"], secret_share(env)
    old, url = share["link_token"], f"/api/shares/{share['id']}/secret"
    assert stored(env) == [(_sha256(old), old, None)]
    new = admin.post(url, json={}).json()["link_token"]  # renouvelé : plus trace de l'ancien
    assert stored(env) == [(_sha256(new), new, None)] and admin.get(url).json()["link_token"] == new
    assert admin.delete(url).status_code == 200  # supprimé
    assert stored(env) == [(None, None, None)]
    r = admin.get(url)
    assert r.status_code == 404 and r.json()["detail"] == "no_link"
    last = admin.post(url, json={}).json()["link_token"]
    assert admin.delete(f"/api/shares/{share['id']}").status_code == 200  # partage révoqué
    assert stored(env) == [] and admin.get(url).status_code == 404
    with inst(env["app"]).db.session() as s:
        dump = "\n".join(s.connection().connection.driver_connection.iterdump())
    assert not [t for t in (old, new, last) if t in dump]  # nulle part ailleurs dans la base


def test_an_sql_error_does_not_show_the_link(env):
    """Une erreur SQL journalisée ne montre pas les valeurs de la requête, donc pas le jeton (`hide_parameters`)."""
    token = secret_share(env)["link_token"]
    with pytest.raises(IntegrityError) as e, inst(env["app"]).db.session() as s:
        s.add(Share(name=None, created_at=datetime(2026, 1, 1), secret_token=token))
        s.flush()
    assert token not in str(e.value)


def test_the_token_never_reaches_logs_or_audit(env, caplog):
    share = secret_share(env, password="un secret")
    token = share["link_token"]
    caplog.set_level(logging.DEBUG)
    anon = env["anon"]
    open_link(anon, token, "un secret")
    open_link(anon, token, "mauvais")
    open_link(anon, "x" + token)
    assert env["admin"].get(f"/api/shares/{share['id']}/secret").json()["link_token"] == token
    renewed = env["admin"].post(f"/api/shares/{share['id']}/secret", json={}).json()["link_token"]
    env["admin"].delete(f"/api/shares/{share['id']}/secret")
    anon.get(f"/api/shared/{share['id']}/photos")
    assert token not in caplog.text and renewed not in caplog.text and "un secret" not in caplog.text
    with inst(env["app"]).db.session() as s:
        text = " ".join(e.summary for e in s.scalars(select(AuditEvent)))
    assert token not in text and renewed not in text and "un secret" not in text


def test_wrong_links_and_passwords_are_refused_and_limited(env):
    share = secret_share(env, password="le bon mot de passe")
    token, anon = share["link_token"], env["anon"]
    assert open_link(anon, "inconnu").status_code == 403
    assert open_link(anon, token).status_code == 401 and open_link(anon, token).json()["detail"] == "password_required"
    assert open_link(anon, token, "faux").status_code == 403
    assert env["anon"].get(f"/api/shared/{share['id']}/photos").status_code == 401  # rien d'ouvert par erreur
    assert open_link(anon, token, "le bon mot de passe").status_code == 200
    assert names(anon, share["id"])


def test_failed_attempts_are_rate_limited(env):
    share = secret_share(env)
    anon = env["anon"]
    codes = [open_link(anon, f"faux-{i}").status_code for i in range(8)]
    assert 429 in codes and codes[0] == 403
    assert open_link(anon, share["link_token"]).status_code == 429  # même le bon jeton attend


@pytest.fixture
def paris(monkeypatch):
    if not hasattr(time, "tzset"):
        pytest.skip("time.tzset absent sous Windows : vérifié sur dev-hub")
    monkeypatch.setenv("TZ", "Europe/Paris")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.mark.parametrize(
    ("day", "end"),
    [
        (date(2026, 1, 15), datetime(2026, 1, 15, 23)),  # heure d'hiver
        (date(2026, 7, 15), datetime(2026, 7, 15, 22)),  # heure d'été
        (date(2026, 3, 29), datetime(2026, 3, 29, 22)),  # jour du passage à l'heure d'été
    ],
)
def test_expiry_ends_at_local_midnight(paris, day, end):
    assert _end_of_day(day) == end
    assert _on(end) == day.isoformat()
    # Valeur enregistrée avant homelab#437 (minuit UTC) : la date affichée ne change pas.
    assert _on(datetime(day.year, day.month, day.day) + timedelta(days=1)) == day.isoformat()


def test_a_secret_link_expires_and_follows_the_share(env):
    admin = env["admin"]
    share = secret_share(env)
    token, sid = share["link_token"], share["id"]
    assert open_link(env["anon"], token).status_code == 200
    admin.patch(f"/api/shares/{sid}", json={"active": False})
    assert env["anon"].get(f"/api/shared/{sid}/photos").status_code == 404  # le cookie ne survit pas au partage
    assert open_link(TestClient(env["app"]), token).status_code == 403
    admin.patch(f"/api/shares/{sid}", json={"active": True})
    assert env["anon"].get(f"/api/shared/{sid}/photos").status_code == 200
    r = admin.post(f"/api/shares/{sid}/secret", json={"expires_on": (date.today() - timedelta(days=1)).isoformat()})
    assert open_link(TestClient(env["app"]), r.json()["link_token"]).status_code == 403  # lien expiré


def test_rotating_or_dropping_the_link_closes_open_sessions(env):
    admin = env["admin"]
    share = secret_share(env)
    old, sid = share["link_token"], share["id"]
    opened = TestClient(env["app"])
    open_link(opened, old)
    assert opened.get(f"/api/shared/{sid}/photos").status_code == 200
    new = admin.post(f"/api/shares/{sid}/secret", json={}).json()["link_token"]
    assert new != old and opened.get(f"/api/shared/{sid}/photos").status_code == 401
    assert open_link(TestClient(env["app"]), old).status_code == 403
    c2 = TestClient(env["app"])
    assert open_link(c2, new).status_code == 200
    assert admin.delete(f"/api/shares/{sid}/secret").status_code == 200
    assert c2.get(f"/api/shared/{sid}/photos").status_code == 401
    assert open_link(TestClient(env["app"]), new).status_code == 403
    with inst(env["app"]).db.session() as s:
        assert s.scalars(select(ShareGrant)).all() == []


def test_a_share_without_a_link_cannot_be_opened_by_link(env):
    make(env)
    assert open_link(env["anon"], "n'importe quoi").status_code == 403


# --- coordonnées GPS et téléchargement (#427, #428) ------------------------------------------------------------------


def exif(data: bytes, tmp_path) -> dict:
    f = tmp_path / "x.jpg"
    f.write_bytes(data)
    out = subprocess.run(["exiftool", "-json", "-n", "-GPSLatitude", "-Make", str(f)], capture_output=True, text=True)
    return json.loads(out.stdout)[0]


def test_hiding_the_exact_place_removes_gps_everywhere(env, tmp_path):
    visible, hidden = make(env, name="visible"), make(env, name="masqué", hide_gps=True)
    a1, c = env["a1"], env["claire"]
    assert c.get(f"/api/shared/{visible['id']}/photos/{a1}").json()["lat"] == 47.5
    d = c.get(f"/api/shared/{hidden['id']}/photos/{a1}").json()
    assert d["lat"] is None and d["lon"] is None and d["place"] is None  # le nom du lieu reste affiché s'il existe
    assert "rel_path" not in d and "raw_path" not in d and "indexed_at" not in d
    assert "rel_path" not in d["folder"]
    listed = c.get(f"/api/shared/{hidden['id']}/photos").json()["items"][0]
    assert "place" in listed and "lat" not in listed
    got = exif(c.get(f"/api/shared/{visible['id']}/photos/{a1}/image").content, tmp_path)
    assert got["GPSLatitude"] == pytest.approx(47.48, abs=1e-3) and got["Make"] == "Samsung"
    clean = exif(c.get(f"/api/shared/{hidden['id']}/photos/{a1}/image").content, tmp_path)
    assert "GPSLatitude" not in clean and clean["Make"] == "Samsung"  # seules les coordonnées partent
    # la photo de la bibliothèque, elle, garde son GPS
    assert exif((env["paths"].library / A / "a1.jpg").read_bytes(), tmp_path)["GPSLatitude"] > 47


@pytest.mark.parametrize("suffix", ["png", "webp"])
def test_hiding_gps_cleans_browser_image_formats(env, tmp_path, suffix):
    share = make(env, hide_gps=True)
    src = env["paths"].library / A / f"a1.{suffix}"
    Image.new("RGB", (64, 48), (120, 90, 60)).save(src)
    subprocess.run(
        [
            "exiftool",
            "-overwrite_original",
            "-GPSLatitude=47.48",
            "-GPSLatitudeRef=N",
            "-GPSLongitude=3.1",
            "-GPSLongitudeRef=W",
            str(src),
        ],
        check=True,
        capture_output=True,
    )
    with inst(env["app"]).db.session() as s:
        photo = s.scalar(select(Photo).where(Photo.uid == env["a1"]))
        photo.rel_path = f"{A}/a1.{suffix}"
    r = env["claire"].get(f"/api/shared/{share['id']}/photos/{env['a1']}/image")
    assert r.status_code == 200
    clean = exif(r.content, tmp_path)
    assert "GPSLatitude" not in clean


@pytest.fixture
def named(env):
    """a1 porte famille (thème), Bretagne (lieu), Paul et Zoé ; a2 porte Paul, aussi nommé dans sa description.
    Dans le fichier de a1, les noms sont dans tous les champs où d'autres logiciels les mettent."""
    src = env["paths"].library / A / "a1.jpg"
    fields = [
        "-XMP-dc:Subject=famille",
        "-XMP-dc:Subject=Paul",
        "-XMP-dc:Subject=Zoé",
        "-XMP-lr:HierarchicalSubject=famille",
        "-XMP-lr:HierarchicalSubject=Personnes|Paul",
        "-XMP-lr:HierarchicalSubject=People|Zoé",
        "-IPTC:Keywords=Paul",
        "-XMP-digiKam:TagsList=Personnes/Paul",
        "-XMP-microsoft:LastKeywordXMP=Personnes/Paul",
        "-XMP-iptcExt:PersonInImage=Paul",
        "-EXIF:XPKeywords=Paul;Zoé",
        "-RegionInfo={AppliedToDimensions={W=64,H=48,Unit=pixel},RegionList=[{Name=Paul,Type=Face,"
        "Area={X=0.5,Y=0.5,W=0.1,H=0.1,Unit=normalized}}]}",
        "-RegionInfoMP={Regions=[{PersonDisplayName=Paul,Rectangle=0.1|,0.1|,0.2|,0.2}]}",
        "-XMP-dc:Description=Au bord de la mer",
    ]
    # Par l'entrée standard, en UTF-8 : sous Windows, la ligne de commande est lue dans la page de codes ANSI (« Zoé »).
    args = "\n".join(["-overwrite_original", *fields, str(src)])
    done = subprocess.run(
        ["exiftool", "-charset", "filename=utf8", "-@", "-"], input=args, capture_output=True, encoding="utf-8"
    )
    assert done.returncode == 0 and "Warning" not in done.stderr, done.stderr
    with inst(env["app"]).db.session() as s:
        tags = {
            n: Tag(category=c, name=n)
            for n, c in (("Paul", TagCategory.PERSON), ("Zoé", TagCategory.PERSON), ("Bretagne", TagCategory.PLACE))
        }
        s.add_all(tags.values())
        photos = {p.rel_path.rsplit("/", 1)[-1]: p for p in s.scalars(select(Photo))}
        photos["a1.jpg"].tags += tags.values()
        photos["a2.jpg"].tags.append(tags["Paul"])
        photos["a2.jpg"].description = "Le bateau de Paul"
        for p in photos.values():
            p.search_text = photo_search_text(p, PurePosixPath(p.rel_path))
        s.flush()
        env["tag"] = {n: t.id for n, t in tags.items()}
    return env


def test_names_of_people_are_hidden_unless_the_share_shows_them(named):
    env, c = named, named["claire"]
    hidden, shown = make(env, name="masqué"), make(env, name="montré", show_people=True)
    assert hidden["show_people"] is False and shown["show_people"] is True

    def seen(share):
        base = f"/api/shared/{share['id']}"
        listed = c.get(f"{base}/tags").json()
        folder = c.get(f"{base}/folders/{env['ids'][f'folder:{A}']}").json()["tags"]
        detail = c.get(f"{base}/photos/{env['a1']}").json()["tags"]
        return [sorted(t["name"] for t in ts) for ts in (listed, folder, detail)]

    assert seen(hidden) == [["Bretagne", "famille"]] * 3
    assert seen(shown) == [["Bretagne", "Paul", "Zoé", "famille"]] * 3
    assert c.get(f"/api/shared/{hidden['id']}/tags", params={"category": "person"}).json() == []

    def found(share, q):
        r = c.get(f"/api/shared/{share['id']}/search", params={"q": q}).json()
        tags = [t["name"] for t in r["suggestions"]["tags"]]
        return sorted(i["name"] for i in r["items"]), tags

    assert found(shown, "paul") == (["a1.jpg", "a2.jpg"], ["Paul"])
    assert found(hidden, "paul") == (["a2.jpg"], [])  # « paul » est dans sa description
    assert found(hidden, "zoe") == ([], []) and found(hidden, "zoe famille") == ([], [])
    assert found(hidden, "famille") == (["a1.jpg"], ["famille"])
    # deviner l'identifiant d'une personne ne dit pas sur quelles photos elle est
    assert names(c, shown["id"], tag=env["tag"]["Paul"]) == ["a1.jpg", "a2.jpg"]
    assert names(c, hidden["id"], tag=env["tag"]["Paul"]) == []
    assert names(c, hidden["id"], tag=env["tag"]["Bretagne"]) == ["a1.jpg"]
    # la bibliothèque, elle, montre tout, et l'option se change après coup
    assert len(env["admin"].get(f"/api/library/photos/{env['a1']}").json()["tags"]) == 4
    env["admin"].patch(f"/api/shares/{hidden['id']}", json={"show_people": True})
    assert seen(hidden) == seen(shown)


def test_an_album_does_not_tell_who_is_on_a_photo(named):
    env, c = named, named["claire"]
    body = {"name": "Paul", "tags": [env["tag"]["Paul"]]}
    album = env["admin"].post("/api/library/albums", json=body).json()["id"]
    hidden = make(env)
    assert c.get(f"/api/shared/{hidden['id']}/photos", params={"album": album}).status_code == 404


@pytest.mark.parametrize("gps", [False, True])
def test_hidden_names_are_in_no_field_of_the_served_files(named, tmp_path, gps):
    env, c = named, named["claire"]
    src = env["paths"].library / A / "a1.jpg"
    before = src.read_bytes()
    assert before.count(b"Paul") > 5
    hidden = make(env, name="masqué", allow_download=True, hide_gps=gps)
    shown = make(env, name="montré", allow_download=True, show_people=True)
    for what in ("image", "download"):
        data = c.get(f"/api/shared/{hidden['id']}/photos/{env['a1']}/{what}").content
        for name in ("Paul", "Zoé"):
            assert not any(name.encode(enc) in data for enc in ("utf-8", "latin-1", "utf-16-le"))
        f = tmp_path / f"{what}.jpg"
        f.write_bytes(data)
        out = subprocess.run(
            ["exiftool", "-json", "-n", "-XMP:all", "-Keywords", "-Make", "-EXIF:GPSLatitude", str(f)],
            capture_output=True,
            check=True,
        )
        meta = json.loads(out.stdout)[0]
        assert sorted(meta["Subject"]) == ["Bretagne", "famille"]  # les autres tags restent
        assert sorted(meta["HierarchicalSubject"]) == ["Lieux|Bretagne", "famille"]
        assert meta["Make"] == "Samsung" and meta["Description"] == "Au bord de la mer"
        assert ("GPSLatitude" in meta) is not gps
        assert c.get(f"/api/shared/{shown['id']}/photos/{env['a1']}/{what}").content == before
    assert src.read_bytes() == before  # l'original n'est pas touché


@pytest.mark.parametrize("options", [{"show_people": True}, {}, {"show_people": True, "hide_gps": True}])
def test_the_reference_to_the_original_is_never_shared(env, options):
    src = env["paths"].library / A / "a1.jpg"
    ref = "-XMP-xmpMM:DerivedFrom={DocumentID=sha256:abc,FilePath=lot-secret/2026-12-27 10h00m00/IMG_1.jpg}"
    subprocess.run(["exiftool", "-overwrite_original", ref, str(src)], check=True, capture_output=True)
    assert b"lot-secret" in src.read_bytes()
    share = make(env, allow_download=True, **options)
    for what in ("image", "download"):
        data = env["claire"].get(f"/api/shared/{share['id']}/photos/{env['a1']}/{what}").content
        assert data[:2] == b"\xff\xd8" and b"lot-secret" not in data and b"DerivedFrom" not in data
    assert b"lot-secret" in env["admin"].get(f"/api/library/photos/{env['a1']}/image").content


def test_download_only_when_the_share_allows_it(env, tmp_path):
    no, yes = make(env, name="non"), make(env, name="oui", allow_download=True, hide_gps=True)
    a1, c = env["a1"], env["claire"]
    assert c.get(f"/api/shared/{no['id']}/photos/{a1}/download").status_code == 403
    r = c.get(f"/api/shared/{yes['id']}/photos/{a1}/download")
    assert r.status_code == 200 and 'filename="a1.jpg"' in r.headers["content-disposition"]
    assert "GPSLatitude" not in exif(r.content, tmp_path)  # le fichier téléchargé n'a pas de coordonnées
    assert c.get(f"/api/shared/{yes['id']}/photos/{env['b2']}/download").status_code == 404  # hors partage
    assert env["paul"].get(f"/api/shared/{yes['id']}/photos/{a1}/download").status_code == 404


def test_shared_files_are_cached_privately(env):
    share = make(env)
    r = env["claire"].get(f"/api/shared/{share['id']}/photos/{env['a1']}/thumb/320")
    assert r.status_code == 200 and r.headers["cache-control"].startswith("private")
    # deux instances peuvent avoir la même adresse pour deux photos : le cache du navigateur suit la session
    assert r.headers["vary"] == "Cookie"


# --- audit ----------------------------------------------------------------------------------------------------------


def test_everything_is_audited_without_secrets(env):
    share = secret_share(env, password="mot de passe")
    sid = share["id"]
    open_link(env["anon"], share["link_token"], "mot de passe")
    env["admin"].patch(f"/api/shares/{sid}", json={"name": "Renommé"})
    env["admin"].delete(f"/api/shares/{sid}")
    with inst(env["app"]).db.session() as s:
        events = [(e.kind, e.username, e.summary) for e in s.scalars(select(AuditEvent).order_by(AuditEvent.id))]
    kinds = [k for k, _, _ in events]
    assert kinds.count("share") == 3 and "access" in kinds
    assert any("créé" in t and u == "test-owner" for _, u, t in events)
    assert any("révoqué" in t for _, _, t in events)
    assert any(k == "access" and u == "(lien secret)" for k, u, _ in events)


def test_named_access_is_audited_once_an_hour(env):
    share = make(env)
    for _ in range(3):
        env["claire"].get(f"/api/shared/{share['id']}/photos")
    with inst(env["app"]).db.session() as s:
        accesses = [e for e in s.scalars(select(AuditEvent)) if e.kind == "access"]
        assert len(accesses) == 1 and accesses[0].username == "claire"
        assert share_of(s, share["id"]).access_count == 1
    assert env["admin"].get(f"/api/shares/{share['id']}").json()["last_access_at"]
