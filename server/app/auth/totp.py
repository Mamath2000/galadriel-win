"""Codes à usage unique d'une application d'authentification (RFC 6238 : SHA-1, 6 chiffres, 30 s), avec la
bibliothèque standard seulement."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import secrets
import struct
from urllib.parse import quote, urlencode

PERIOD = 30
DIGITS = 6
DRIFT = 1  # périodes de décalage acceptées de chaque côté
ISSUER = "Galadriel"


def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode()


def code_at(secret: str, step: int) -> str:
    """Le code du pas de temps `step` (RFC 4226, troncature dynamique)."""
    digest = hmac.new(base64.b32decode(secret), struct.pack(">Q", step), hashlib.sha1).digest()
    at = digest[-1] & 0x0F
    return str((struct.unpack(">I", digest[at : at + 4])[0] & 0x7FFFFFFF) % 10**DIGITS).zfill(DIGITS)


def clean(code: str) -> str:
    """Le code tel que saisi, sans espace ni tiret."""
    return "".join(c for c in (code or "") if c.isascii() and c.isalnum())


def matching_step(secret: str, code: str, timestamp: float) -> int | None:
    """Le pas de temps d'un code valable à cet instant, ou None."""
    if len(code) != DIGITS or not code.isdigit():
        return None
    now, found = int(timestamp) // PERIOD, None
    try:
        for step in range(max(0, now - DRIFT), now + DRIFT + 1):
            if hmac.compare_digest(code_at(secret, step), code):
                found = step
    except (binascii.Error, ValueError):
        return None
    return found


def uri(secret: str, username: str) -> str:
    """Adresse `otpauth:` à montrer en QR code."""
    label = quote(f"{ISSUER}:{username}", safe="")
    params = {"secret": secret, "issuer": ISSUER, "algorithm": "SHA1", "digits": DIGITS, "period": PERIOD}
    return f"otpauth://totp/{label}?{urlencode(params)}"
