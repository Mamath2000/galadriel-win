"""Clés d'accès (homelab#419), avec un appareil simulé : ajout, connexion, défis, adresse publique, retrait."""

import base64
import hashlib
import json
import secrets
import struct

import cbor2
import pytest
from conftest import INSTANCE, PASSWORD, authed
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from test_twofactor import (  # noqa: F401 - app, clock, config : fixtures
    NEW,
    account,
    activate,
    app,
    clock,
    complete,
    config,
    journal,
    login,
)

from app import server_settings
from app.auth.passkeys import origin_of
from app.db.core import AuthSession, InstanceRecord, Mail, Passkey, User, WebauthnChallenge
from app.mail import links
from app.mail.queue import set_enabled
from app.main import create_app

SITE = "https://photos.example.org"


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class Device:
    """Authentificateur minimal (ES256), sans attestation."""

    def __init__(self, origin: str = SITE):
        self.origin, self.id = origin, secrets.token_bytes(32)
        self.key, self.count, self.handle = ec.generate_private_key(ec.SECP256R1()), 0, None

    def _client(self, kind: str, challenge: str) -> bytes:
        return json.dumps({"type": kind, "challenge": challenge, "origin": self.origin, "crossOrigin": False}).encode()

    def _data(self, domain: str, flags: int, extra: bytes = b"") -> bytes:
        self.count += 1
        return hashlib.sha256(domain.encode()).digest() + bytes([flags]) + struct.pack(">I", self.count) + extra

    def _answer(self, **response) -> dict:
        return {
            "id": b64(self.id),
            "rawId": b64(self.id),
            "type": "public-key",
            "clientExtensionResults": {},
            "response": {name: b64(value) for name, value in response.items()},
        }

    def create(self, options: dict) -> dict:
        self.handle = base64.urlsafe_b64decode(options["user"]["id"] + "==")
        point = self.key.public_key().public_numbers()
        x, y = point.x.to_bytes(32, "big"), point.y.to_bytes(32, "big")
        cose = cbor2.dumps({1: 2, 3: -7, -1: 1, -2: x, -3: y})
        attested = bytes(16) + struct.pack(">H", len(self.id)) + self.id + cose
        data = self._data(options["rp"]["id"], 0x45, attested)  # présence, personne vérifiée, clé jointe
        return self._answer(
            clientDataJSON=self._client("webauthn.create", options["challenge"]),
            attestationObject=cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": data}),
        )

    def get(self, options: dict, flags: int = 0x05) -> dict:
        data = self._data(options["rpId"], flags)
        client = self._client("webauthn.get", options["challenge"])
        signed = self.key.sign(data + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256()))
        return self._answer(
            clientDataJSON=client, authenticatorData=data, signature=signed, userHandle=self.handle or b"?"
        )


@pytest.fixture
def site(app):  # noqa: F811
    server_settings.write(app.state.core, server_settings.Values(public_url=SITE + "/"))
    set_enabled(app.state.core, True)
    return app


def add(client: TestClient, device: Device | None = None, name="Téléphone", password=PASSWORD) -> Device:
    device = device or Device()
    r = client.post("/api/account/passkeys/options", json={"password": password})
    assert r.status_code == 200, r.text
    r = client.post("/api/account/passkeys", json={"name": name, "credential": device.create(r.json())})
    assert r.status_code == 201, r.text
    return device


def ask(client: TestClient) -> dict:
    r = client.post("/api/auth/passkey/options")
    assert r.status_code == 200, r.text
    return r.json()


def enter(app, device: Device, **options):  # noqa: F811
    client = TestClient(app)
    return client, client.post("/api/auth/passkey", json={"credential": device.get(ask(client), **options)})


def count(app, table) -> int:  # noqa: F811
    with app.state.core.session() as s:
        return s.scalar(select(func.count()).select_from(table))


def test_only_a_public_https_address_accepts_passkeys():
    assert origin_of("https://Photos.example.org/galadriel/") == ("https://photos.example.org", "photos.example.org")
    assert origin_of("https://photos.example.org:443") == ("https://photos.example.org", "photos.example.org")
    assert origin_of("https://photos.example.org:8443") == ("https://photos.example.org:8443", "photos.example.org")
    assert origin_of("http://localhost:5173") == ("http://localhost:5173", "localhost")
    for url in ("", "http://photos.example.org", "https://192.0.2.1", "https://[2001:db8::1]", "https://a:port", "x"):
        assert origin_of(url) is None, url


def test_a_passkey_opens_the_account_without_password_nor_code(site, clock):  # noqa: F811
    uid = account(site)
    client, _ = login(site)
    phone = activate(client, clock)
    assert client.get("/api/account/passkeys").json() == {"origin": SITE, "passkeys": []}
    assert client.post("/api/account/passkeys/options", json={"password": "faux"}).status_code == 403
    device = add(client)
    listed = client.get("/api/account/passkeys").json()["passkeys"]
    assert [(k["name"], k["last_used_at"]) for k in listed] == [("Téléphone", None)]
    assert TestClient(site).get("/api/auth/status").json()["passkey_origin"] == SITE

    other, r = enter(site, device)
    assert r.status_code == 200 and r.json()["step"] == "full" and r.json()["username"] == "alice", r.text
    assert other.get("/api/auth/me").json()["last_login_at"]
    # la clé vaut les deux facteurs : l'appareil peut devenir de confiance sans code
    assert other.post("/api/auth/trust").status_code == 200
    assert client.get("/api/account/passkeys").json()["passkeys"][0]["last_used_at"]
    # le mot de passe, lui, demande toujours le code
    complete(site, phone)

    assert other.delete(f"/api/account/passkeys/{listed[0]['id']}").status_code == 200
    assert enter(site, device)[1].status_code == 401
    lines = journal(site)
    assert (
        "Clé d'accès « Téléphone » ajoutée par alice" in lines
        and "Clé d'accès « Téléphone » retirée par alice" in lines
    )
    assert any(line.startswith("Connexion de alice") and "clé d'accès" in line for line in lines)
    with site.state.core.session() as s:
        kinds = s.scalars(select(Mail.kind).where(Mail.user_id == uid)).all()
    assert "passkey_added" in kinds and "passkey_removed" in kinds


def test_a_passkey_does_not_need_the_totp_key(settings_without_key):
    uid = account(settings_without_key)
    client, _ = login(settings_without_key)
    device = add(client)
    assert enter(settings_without_key, device)[1].json()["step"] == "full"
    # et son propriétaire peut la faire retirer
    account(settings_without_key, "carole")
    boss, _ = login(settings_without_key, "carole")
    assert boss.post(f"/api/users/{uid}/reset-2fa", json={"password": PASSWORD}).status_code == 200
    assert enter(settings_without_key, device)[1].status_code == 401


@pytest.fixture
def settings_without_key(tmp_path):
    from conftest import make_instance

    from app.config import Settings

    config = Settings(data=tmp_path / "sans-cle")  # noqa: F811
    make_instance(config)
    application = create_app(config)
    server_settings.write(application.state.core, server_settings.Values(public_url=SITE))
    return application


def test_a_challenge_serves_once_for_its_use_and_its_account(site, clock):  # noqa: F811
    account(site)
    account(site, "bob", "reader")
    alice, _ = login(site)
    bob, _ = login(site, "bob")
    ask_to_add = lambda c: c.post("/api/account/passkeys/options", json={"password": PASSWORD}).json()  # noqa: E731
    send = lambda c, credential: c.post("/api/account/passkeys", json={"name": "x", "credential": credential})  # noqa: E731

    # défi d'un autre compte, ou de connexion : refusé, sans qu'il soit consommé pour le sien
    answer = Device().create(ask_to_add(alice))
    assert send(bob, answer).json()["detail"] == "passkey_expired"
    assert send(alice, answer).status_code == 201
    assert send(alice, answer).status_code == 409  # déjà servi
    options = ask_to_add(alice)
    assert send(alice, Device().create({**options, "challenge": ask(alice)["challenge"]})).status_code == 409
    clock.forward(minutes=5)
    assert send(alice, Device().create(options)).json()["detail"] == "passkey_expired"

    device = add(alice)
    visitor = TestClient(site)
    credential = device.get(ask(visitor))
    assert visitor.post("/api/auth/passkey", json={"credential": credential}).status_code == 200
    assert TestClient(site).post("/api/auth/passkey", json={"credential": credential}).status_code == 401  # rejouée
    credential = device.get(ask(visitor))
    clock.forward(minutes=5)
    assert TestClient(site).post("/api/auth/passkey", json={"credential": credential}).status_code == 401  # expirée
    # un défi d'ajout ne connecte pas
    options = {"rpId": "photos.example.org", "challenge": ask_to_add(alice)["challenge"]}
    r = TestClient(site).post("/api/auth/passkey", json={"credential": device.get(options)})
    assert r.status_code == 401
    # changer son mot de passe annule un ajout commencé
    options = ask_to_add(alice)
    body = {"current_password": PASSWORD, "new_password": NEW}
    assert alice.post("/api/account/password", json=body).status_code == 200
    assert send(alice, Device().create(options)).status_code == 409


def test_wrong_answers_are_refused(site):
    account(site)
    account(site, "bob", "reader")
    alice, _ = login(site)
    bob, _ = login(site, "bob")
    device, his = add(alice), add(bob)
    assert enter(site, device, flags=0x01)[1].status_code == 401  # personne non vérifiée par l'appareil
    assert enter(site, Device())[1].json()["detail"] == "invalid_passkey"  # clé inconnue
    forged = Device()
    forged.id, forged.handle = device.id, device.handle  # bonne clé, mauvaise signature
    assert enter(site, forged)[1].status_code == 401
    device.origin = "https://autre.example.org"  # hameçonnage
    assert enter(site, device)[1].status_code == 401
    device.origin, right = SITE, device.handle
    device.handle = his.handle
    assert enter(site, device)[1].status_code == 401
    device.handle = right
    assert enter(site, device)[1].status_code == 200
    device.count = 0  # copie de la clé : son compteur recule
    assert enter(site, device)[1].status_code == 401
    for credential in ({}, {"response": 3}, {"id": "é", "response": {"clientDataJSON": "e30"}}, {"response": {}}):
        r = TestClient(site).post("/api/auth/passkey", json={"credential": credential})
        assert r.status_code == 401, credential
        r = alice.post("/api/account/passkeys", json={"name": "x", "credential": credential})
        assert r.status_code == 409, credential
    # une clé enregistrée ailleurs que sur le site est refusée aussi
    r = alice.post("/api/account/passkeys/options", json={"password": PASSWORD}).json()
    body = {"name": "x", "credential": Device("https://autre.example.org").create(r)}
    assert alice.post("/api/account/passkeys", json=body).status_code == 403
    assert "Connexion refusée pour alice depuis testclient : clé d'accès" in journal(site)
    assert "secure" not in alice.cookies and count(site, Passkey) == 2


def test_refused_when_disabled_or_with_a_temporary_password(site):
    uid = account(site)
    client, _ = login(site)
    device = add(client)
    with site.state.core.session() as s:
        s.get(User, uid).must_change_password = True
    r = enter(site, device)[1]
    assert (r.status_code, r.json()["detail"]) == (403, "passkey_password_first") and "set-cookie" not in r.headers
    with site.state.core.session() as s:
        s.get(User, uid).must_change_password = False
        s.get(InstanceRecord, INSTANCE).disabled_at = site.state.auth.now()
    r = enter(site, device)[1]
    assert (r.status_code, r.json()["detail"]) == (403, "instance_disabled") and "set-cookie" not in r.headers


def test_required_two_factor_is_asked_after_a_passkey(site):
    account(site)
    client, _ = login(site)
    device = add(client)
    with site.state.core.session() as s:
        s.get(InstanceRecord, INSTANCE).require_2fa = True
    other, r = enter(site, device)
    assert r.json() == {"step": "enroll"}
    assert other.get("/api/auth/me").status_code == 401
    assert other.post("/api/auth/enroll/setup").status_code == 200


def test_reset_removes_passkeys_but_a_new_password_does_not(site, clock):  # noqa: F811
    uid = account(site, "bob", "reader")
    account(site)
    bob, _ = login(site, "bob")
    activate(bob, clock)
    device = add(bob)
    bob.post("/api/account/passkeys/options", json={"password": PASSWORD})  # un ajout en cours
    with site.state.core.session() as s:
        token = links.create(s, s.get(User, uid), clock())
    r = TestClient(site).post("/api/auth/link/password", json={"token": token, "password": NEW})
    assert r.json() == {"step": "totp"}
    assert count(site, WebauthnChallenge) == 0
    assert enter(site, device)[1].status_code == 200
    boss, _ = login(site)
    assert boss.post(f"/api/users/{uid}/reset-2fa", json={"password": PASSWORD}).status_code == 200
    assert count(site, Passkey) == 0
    with site.state.core.session() as s:
        assert s.scalar(select(func.count()).select_from(AuthSession).where(AuthSession.user_id == uid)) == 0
    assert enter(site, device)[1].status_code == 401


def test_one_account_never_touches_the_keys_of_another(site):
    account(site)
    account(site, "bob", "reader")
    alice, _ = login(site)
    bob, _ = login(site, "bob")
    add(alice)
    key = alice.get("/api/account/passkeys").json()["passkeys"][0]["id"]
    assert bob.get("/api/account/passkeys").json()["passkeys"] == []
    assert bob.delete(f"/api/account/passkeys/{key}").status_code == 404
    assert count(site, Passkey) == 1


def test_asking_for_challenges_is_limited(site):
    client = TestClient(site)
    assert [client.post("/api/auth/passkey/options").status_code for _ in range(31)] == [200] * 30 + [429]


def test_nothing_without_a_public_address_nor_in_galwin(app, settings):  # noqa: F811
    account(app)
    client, _ = login(app)
    assert client.get("/api/account/passkeys").json()["origin"] is None
    assert client.get("/api/auth/status").json()["passkey_origin"] is None
    r = client.post("/api/account/passkeys/options", json={"password": PASSWORD})
    assert r.json()["detail"] == "passkeys_unavailable"
    assert client.post("/api/auth/passkey/options").status_code == 409

    local = create_app(settings)  # moteur local, même avec une adresse publique dans sa base
    server_settings.write(local.state.core, server_settings.Values(public_url=SITE))
    owner = authed(local)
    assert owner.get("/api/auth/status").json()["passkey_origin"] is None
    assert owner.post("/api/account/passkeys/options", json={"password": PASSWORD}).status_code == 409
    assert owner.post("/api/auth/passkey/options").status_code == 409
