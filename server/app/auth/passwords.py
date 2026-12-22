"""Mots de passe : empreinte scrypt et règles de choix (reprises de homelab-manager, homelab#291 et #292)."""

from __future__ import annotations

import base64
import gzip
import hashlib
import hmac
import secrets
from functools import lru_cache
from importlib import resources

# Règles d'un mot de passe choisi par l'utilisateur ; vérifiées seulement quand il est défini : ceux déjà en place
# restent valables.
MIN_LENGTH = 12

# Mots de passe divulgués de 12 caractères ou plus, en minuscules, un par ligne : l'union des 1 000 000 premiers des
# listes xato-net et Pwdb et des 100 000 du NCSC, issues de SecLists (MIT, Passwords/Common-Credentials). Les plus
# courts sont déjà refusés par la longueur.
COMMON_LIST = "common-passwords.txt.gz"

_N, _R, _P, _DKLEN = 2**14, 8, 1, 64


def random_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=_DKLEN)
    return f"scrypt${_N}${_R}${_P}${_b64(salt)}${_b64(digest)}"


@lru_cache(maxsize=1)
def _dummy_hash() -> str:
    return hash_password(random_token())


def verify_password(password: str, stored: str | None) -> bool:
    """Vrai si le mot de passe correspond. Le coût est le même sans empreinte (compte inconnu, sans mot de passe) :
    le temps de réponse ne distingue pas ces cas (homelab#292)."""
    parsed = None
    if stored:
        try:
            scheme, n, r, p, salt, digest = stored.split("$")
            if scheme == "scrypt":
                parsed = (int(n), int(r), int(p), base64.b64decode(salt), base64.b64decode(digest))
        except ValueError:
            parsed = None
    if parsed is None:
        _, n, r, p, salt, digest = _dummy_hash().split("$")
        parsed = (int(n), int(r), int(p), base64.b64decode(salt), base64.b64decode(digest))
        usable = False
    else:
        usable = True
    n, r, p, salt, expected = parsed
    actual = hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, dklen=len(expected), maxmem=128 * n * r * 2)
    return hmac.compare_digest(actual, expected) and usable


@lru_cache(maxsize=1)
def common_passwords() -> frozenset[str]:
    raw = gzip.decompress(resources.files("app.auth").joinpath(COMMON_LIST).read_bytes())
    return frozenset(line for line in raw.decode("utf-8").split("\n") if line)


def password_problem(password: str, username: str, common=common_passwords) -> str | None:
    """Code de l'erreur d'un mot de passe choisi, ou None s'il est acceptable."""
    if len(password) < MIN_LENGTH:
        return "password_too_short"
    lower = password.lower()
    if lower == username.lower():
        return "password_same_as_username"
    if lower in common():
        return "password_too_common"
    return None


def temporary_password() -> str:
    """Mot de passe temporaire (création d'un compte, réinitialisation) : affiché une seule fois."""
    return secrets.token_urlsafe(12)
