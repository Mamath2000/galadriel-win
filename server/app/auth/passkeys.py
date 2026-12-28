"""Clés d'accès (WebAuthn, homelab#419) : se connecter d'un geste (empreinte, visage, code de l'appareil, clé USB), sans
identifiant, mot de passe ni code. La vérification de la personne par l'appareil est exigée : la clé vaut les deux
facteurs.

Une clé est liée à l'adresse publique réglée dans la console (`server_settings`) : en changer rend les clés
inutilisables. Sans cette adresse, ou si elle n'est pas en HTTPS (sauf `localhost`), rien n'est proposé ; dans le moteur
local de GalWin non plus.

Chaque défi ne sert qu'une fois, pendant 5 minutes, pour l'usage et le compte qui l'ont demandé : il est effacé avant
toute vérification. La bibliothèque `webauthn` n'est importée qu'ici, et seulement quand une clé sert.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import secrets
from datetime import timedelta
from urllib.parse import urlsplit

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .. import server_settings
from ..db.core import Passkey, User, WebauthnChallenge
from ..mail.queue import enqueue
from ..mail.templates import PASSKEY_ADDED, PASSKEY_REMOVED, one_line, when_text
from .limits import FailureLimiter
from .service import Accounts
from .sessions import AuthError, too_many

REGISTER, LOGIN = "register", "login"
CHALLENGE_LIFETIME = timedelta(minutes=5)
NAME = "Galadriel"  # montré par l'appareil à la création de la clé


def origin_of(url: str) -> tuple[str, str] | None:
    """(origine, domaine) d'une adresse publique où une clé d'accès peut servir, ou None. Un navigateur les refuse hors
    de HTTPS (sauf `localhost`) et sur une adresse IP."""
    if not server_settings.valid_url(url):
        return None
    try:
        parts = urlsplit(url)
        host, port = (parts.hostname or "").lower(), parts.port
    except ValueError:
        return None
    try:
        ipaddress.ip_address(host)
        return None
    except ValueError:
        pass
    if parts.scheme != "https" and host != "localhost":
        return None
    default = {"https": 443, "http": 80}[parts.scheme]
    return f"{parts.scheme}://{host}" + (f":{port}" if port and port != default else ""), host


def clear(s: Session, user_id: int) -> None:
    for table in (WebauthnChallenge, Passkey):
        s.execute(delete(table).where(table.user_id == user_id))


def _key(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _handle(user_id: int) -> bytes:
    """Identifiant du compte dans la clé : opaque, sans rien de personnel."""
    return hashlib.sha256(f"galadriel:{user_id}".encode()).digest()


class Passkeys:
    def __init__(self, accounts: Accounts):
        self.accounts, self.db = accounts, accounts.db
        # Sans session, chaque demande de connexion garde un défi 5 minutes : une adresse n'en remplit pas la base.
        self._asked = FailureLimiter(free=30, base_delay=10, max_delay=300, window=300)

    def origin(self) -> str | None:
        """L'adresse où les clés servent, ou None si elles ne sont pas proposées. L'interface la compare à la sienne."""
        site = self._site()
        return site[0] if site else None

    def _site(self) -> tuple[str, str] | None:
        return None if self.accounts.local else origin_of(server_settings.read(self.db).public_url)

    def _need_site(self) -> tuple[str, str]:
        site = self._site()
        if site is None:
            raise AuthError("passkeys_unavailable", 409)
        return site

    # --- défis ---------------------------------------------------------------------------------------------

    def _challenge(self, purpose: str, user_id: int | None) -> bytes:
        challenge, now = secrets.token_bytes(32), self.accounts.now()
        with self.db.session() as s:
            s.execute(delete(WebauthnChallenge).where(WebauthnChallenge.expires_at <= now))
            row = WebauthnChallenge(
                id=_key(challenge), purpose=purpose, user_id=user_id, expires_at=now + CHALLENGE_LIFETIME
            )
            s.add(row)
        return challenge

    def _take(self, credential: dict, purpose: str, user_id: int | None) -> bytes | None:
        """Consomme le défi auquel répond `credential` ; None s'il n'existe pas, plus, ou pas pour cet usage."""
        from webauthn import base64url_to_bytes

        try:
            client = json.loads(base64url_to_bytes(credential["response"]["clientDataJSON"]))
            challenge = base64url_to_bytes(client["challenge"])
        except Exception:  # noqa: BLE001 - réponse mal formée, quelle qu'en soit la façon
            return None
        mine = WebauthnChallenge.user_id.is_(None) if user_id is None else WebauthnChallenge.user_id == user_id
        q = delete(WebauthnChallenge).where(
            WebauthnChallenge.id == _key(challenge),
            WebauthnChallenge.purpose == purpose,
            WebauthnChallenge.expires_at > self.accounts.now(),
            mine,
        )
        with self.db.session() as s:
            return challenge if s.execute(q).rowcount == 1 else None

    # --- mon compte ----------------------------------------------------------------------------------------

    def listing(self, user: User) -> list[dict]:
        with self.db.session() as s:
            rows = s.scalars(select(Passkey).where(Passkey.user_id == user.id).order_by(Passkey.created_at))
            return [
                {"id": k.id, "name": k.name, "created_at": k.created_at, "last_used_at": k.last_used_at} for k in rows
            ]

    def start_adding(self, user: User, password: str | None) -> dict:
        """Options à donner à `navigator.credentials.create`, une fois le mot de passe redonné."""
        _, domain = self._need_site()
        self.accounts.confirm_password(user, password)
        from webauthn import generate_registration_options, options_to_json
        from webauthn.helpers.structs import (
            AuthenticatorSelectionCriteria,
            PublicKeyCredentialDescriptor,
            ResidentKeyRequirement,
            UserVerificationRequirement,
        )

        with self.db.session() as s:
            known = s.scalars(select(Passkey.credential_id).where(Passkey.user_id == user.id)).all()
        options = generate_registration_options(
            rp_id=domain,
            rp_name=NAME,
            user_name=user.username,
            user_id=_handle(user.id),
            user_display_name=user.name or user.username,
            challenge=self._challenge(REGISTER, user.id),
            authenticator_selection=AuthenticatorSelectionCriteria(
                resident_key=ResidentKeyRequirement.REQUIRED,  # connexion sans identifiant
                user_verification=UserVerificationRequirement.REQUIRED,
            ),
            exclude_credentials=[PublicKeyCredentialDescriptor(id=k) for k in known],
        )
        return json.loads(options_to_json(options))

    def add(self, user: User, name: str, credential: dict) -> None:
        origin, domain = self._need_site()
        name = one_line(name, 60) or "Clé d'accès"
        challenge = self._take(credential, REGISTER, user.id)
        if challenge is None:
            raise AuthError("passkey_expired", 409)
        from webauthn import verify_registration_response

        try:
            done = verify_registration_response(
                credential=credential,
                expected_challenge=challenge,
                expected_rp_id=domain,
                expected_origin=origin,
                require_user_verification=True,
            )
        except Exception:  # noqa: BLE001 - réponse fausse ou mal formée
            raise AuthError("invalid_passkey", 403) from None
        with self.db.session() as s:
            if s.get(Passkey, _key(done.credential_id)) is not None:
                raise AuthError("passkey_known", 409)
            s.add(
                Passkey(
                    id=_key(done.credential_id),
                    user_id=user.id,
                    name=name,
                    credential_id=done.credential_id,
                    public_key=done.credential_public_key,
                    sign_count=done.sign_count,
                    created_at=self.accounts.now(),
                )
            )
            enqueue(s, PASSKEY_ADDED, s.get(User, user.id), {"when": when_text(), "name": name})
        self.accounts.journal(user, f"Clé d'accès « {name} » ajoutée par {user.username}")

    def remove(self, user: User, passkey_id: str) -> None:
        with self.db.session() as s:
            row = s.get(Passkey, passkey_id)
            if row is None or row.user_id != user.id:
                raise AuthError("passkey_not_found", 404)
            name = row.name
            s.delete(row)
            enqueue(s, PASSKEY_REMOVED, s.get(User, user.id), {"when": when_text(), "name": name})
        self.accounts.journal(user, f"Clé d'accès « {name} » retirée par {user.username}")

    # --- connexion -----------------------------------------------------------------------------------------

    def start_login(self, ip: str) -> dict:
        """Options à donner à `navigator.credentials.get` : aucune clé nommée, l'appareil propose les siennes."""
        _, domain = self._need_site()
        wait = self._asked.check(ip)
        if wait:
            raise too_many(wait)
        self._asked.fail(ip)
        from webauthn import generate_authentication_options, options_to_json
        from webauthn.helpers.structs import UserVerificationRequirement

        options = generate_authentication_options(
            rp_id=domain,
            challenge=self._challenge(LOGIN, None),
            user_verification=UserVerificationRequirement.REQUIRED,
        )
        return json.loads(options_to_json(options))

    def login(self, credential: dict, ip: str) -> User:
        """Le compte dont la clé vient de signer le défi. L'appelant ouvre la session (`SignIn`)."""
        origin, domain = self._need_site()
        challenge = self._take(credential, LOGIN, None)
        if challenge is None:
            raise AuthError("passkey_expired", 401)
        from webauthn import base64url_to_bytes, verify_authentication_response

        try:
            key = _key(base64url_to_bytes(credential["id"]))
            handle = credential["response"].get("userHandle")
            handle = base64url_to_bytes(handle) if handle else None
        except Exception:  # noqa: BLE001
            raise AuthError("invalid_passkey", 401) from None
        with self.db.session() as s:
            row = s.get(Passkey, key)
            user = s.get(User, row.user_id) if row else None
        if user is None:
            raise AuthError("invalid_passkey", 401)
        try:
            if handle is not None and handle != _handle(user.id):
                raise ValueError("clé d'un autre compte")
            done = verify_authentication_response(
                credential=credential,
                expected_challenge=challenge,
                expected_rp_id=domain,
                expected_origin=origin,
                credential_public_key=row.public_key,
                credential_current_sign_count=row.sign_count,
                require_user_verification=True,
            )
        except Exception:  # noqa: BLE001 - signature fausse, clé copiée (compteur), réponse mal formée
            self.accounts.journal(user, f"Connexion refusée pour {user.username} depuis {ip} : clé d'accès", later=True)
            raise AuthError("invalid_passkey", 401) from None
        if user.must_change_password:
            raise AuthError("passkey_password_first", 403)
        with self.db.session() as s:
            row = s.get(Passkey, key)
            if row is None:  # retirée à l'instant
                raise AuthError("invalid_passkey", 401)
            row.sign_count, row.last_used_at = done.new_sign_count, self.accounts.now()
        return user
