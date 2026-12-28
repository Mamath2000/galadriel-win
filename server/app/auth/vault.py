"""Chiffrement des secrets TOTP et empreinte des codes de secours, avec la clé `GALADRIEL_TOTP_KEY` (homelab#419).

La clé n'existe que dans l'environnement de Galadriel : une copie de la base commune ne suffit donc pas à fabriquer un
code. Elle n'est jamais en base ni dans un journal. `cryptography` (extra `server`) n'est importé qu'ici, à l'usage : le
moteur local de GalWin s'en passe.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import logging
import re
import secrets

from sqlalchemy import select

from ..config import Settings
from ..db import Database
from ..db.core import InstanceRecord, User

log = logging.getLogger("galadriel.auth")

NAME = "GALADRIEL_TOTP_KEY"
_KEY = re.compile(r"^[0-9a-fA-F]{64}$")
_VERSION = "v1"


class VaultError(Exception):
    """Secret illisible : altéré, copié d'un autre compte, ou chiffré avec une autre clé."""


class Vault:
    def __init__(self, key: str):
        if not _KEY.match(key):
            raise ValueError(f"{NAME} invalide : 64 caractères hexadécimaux attendus (openssl rand -hex 32)")
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.hashes import SHA256
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF

        def derive(purpose: str) -> bytes:
            return HKDF(algorithm=SHA256(), length=32, salt=None, info=f"galadriel-{purpose}".encode()).derive(
                bytes.fromhex(key)
            )

        self._aead = AESGCM(derive("totp"))
        self._recovery = derive("recovery")

    @staticmethod
    def _context(user_id: int) -> bytes:
        return f"galadriel:totp:{user_id}".encode()

    def encrypt(self, secret: str, user_id: int) -> str:
        """Chiffré, lié à ce compte : recopié sur un autre, il ne se déchiffre pas."""
        nonce = secrets.token_bytes(12)
        data = nonce + self._aead.encrypt(nonce, secret.encode(), self._context(user_id))
        return f"{_VERSION}.{base64.urlsafe_b64encode(data).decode()}"

    def decrypt(self, value: str, user_id: int) -> str:
        from cryptography.exceptions import InvalidTag

        version, _, body = value.partition(".")
        try:
            data = base64.b64decode(body, altchars=b"-_", validate=True)
            if version != _VERSION or len(data) < 28:
                raise VaultError("format inconnu")
            return self._aead.decrypt(data[:12], data[12:], self._context(user_id)).decode()
        except (InvalidTag, binascii.Error, ValueError) as e:
            raise VaultError("secret illisible") from e

    def digest(self, code: str, user_id: int) -> str:
        """Empreinte (HMAC) d'un code de secours de ce compte."""
        return hmac.new(self._recovery, f"{user_id}:{code}".encode(), hashlib.sha256).hexdigest()


def open_vault(settings: Settings, core: Database) -> Vault | None:
    """Au démarrage de Galadriel. None : sans clé, la double authentification n'est pas proposée. Arrête le démarrage si
    la clé manque ou n'est pas la bonne alors que des comptes s'en servent : personne ne doit pouvoir entrer sans code,
    ni rester dehors sans explication. Jamais dans le moteur local de GalWin, qui se connecte tout seul."""
    if settings.editor:
        return None
    with core.session() as s:
        enrolled = list(
            s.execute(select(User.id, User.totp_secret).where(User.totp_enabled_at.is_not(None)).order_by(User.id))
        )
        required = s.scalar(select(InstanceRecord.id).where(InstanceRecord.require_2fa.is_(True)).limit(1)) is not None
    if not settings.totp_key:
        if enrolled or required:
            raise SystemExit(
                f"{NAME} manque alors que des comptes utilisent la double authentification : remettre la clé "
                "d'origine. Si elle est perdue, voir docs/comptes.md#clé-perdue"
            )
        return None
    try:
        vault = Vault(settings.totp_key)
    except ValueError as e:
        raise SystemExit(str(e)) from None
    except ImportError:
        raise SystemExit(
            f"{NAME} est donnée, mais la bibliothèque cryptography manque : pip install 'server[server]'"
        ) from None
    unreadable = []
    for user_id, secret in enrolled:
        try:
            vault.decrypt(secret or "", user_id)
        except VaultError:
            unreadable.append(user_id)
    if unreadable and len(unreadable) == len(enrolled):
        raise SystemExit(
            f"{NAME} ne correspond pas à celle qui a chiffré les secrets de la double authentification : remettre la "
            "clé d'origine. Si elle est perdue, voir docs/comptes.md#clé-perdue"
        )
    for user_id in unreadable:  # un secret abîmé ne ferme pas le serveur à tout le monde
        log.error("secret de double authentification illisible pour le compte n° %s : à réinitialiser", user_id)
    return vault
