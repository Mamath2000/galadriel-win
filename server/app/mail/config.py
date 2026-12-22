"""Réglages de l'envoi, lus dans l'environnement de la console (jamais dans celui de Galadriel)."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urlsplit

SECURITY = {"ssl": 465, "starttls": 587, "none": 25}  # chiffrement -> port habituel
_ADDRESS = re.compile(r"^[^@\s<>\"]+@[^@\s<>\"]+$")


@dataclass(frozen=True)
class MailSettings:
    host: str = ""
    port: int = 465
    security: str = "ssl"
    user: str = ""
    password: str = field(default="", repr=False)
    sender: str = ""
    sender_name: str = "Galadriel"
    # Adresse de Galadriel vue par les destinataires : les liens des e-mails en partent. Jamais déduite d'une requête,
    # dont l'en-tête `Host` est choisi par le client.
    public_url: str = ""
    # Valeurs illisibles de l'environnement, à montrer au gestionnaire.
    invalid: tuple[str, ...] = ()

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> MailSettings:
        env = os.environ if env is None else env

        def get(name: str, default: str = "") -> str:
            return env.get(f"GALADRIEL_{name}", "").strip() or default

        security = get("SMTP_SECURITY", "ssl").lower()
        invalid, port = [], get("SMTP_PORT", str(SECURITY.get(security, 465)))
        if not (port.isdigit() and 0 < int(port) < 65536):
            invalid.append("GALADRIEL_SMTP_PORT : nombre attendu")
            port = "0"
        return cls(
            host=get("SMTP_HOST"),
            port=int(port),
            security=security,
            user=get("SMTP_USER"),
            password=env.get("GALADRIEL_SMTP_PASSWORD", ""),
            sender=get("SMTP_FROM"),
            sender_name=get("SMTP_FROM_NAME", "Galadriel"),
            public_url=get("PUBLIC_URL").rstrip("/"),
            invalid=tuple(invalid),
        )

    @property
    def problems(self) -> list[str]:
        """Ce qui empêche d'envoyer ; vide si tout est réglé. Nomme les variables, jamais leurs valeurs."""
        out = list(self.invalid)
        if not self.host:
            out.append("GALADRIEL_SMTP_HOST manque")
        if self.security not in SECURITY:
            out.append("GALADRIEL_SMTP_SECURITY : ssl, starttls ou none")
        if not self.sender:
            out.append("GALADRIEL_SMTP_FROM manque")
        elif not _ADDRESS.match(self.sender):
            out.append("GALADRIEL_SMTP_FROM : adresse e-mail invalide")
        if bool(self.user) != bool(self.password):
            out.append("GALADRIEL_SMTP_USER et GALADRIEL_SMTP_PASSWORD vont ensemble")
        if self.user and self.security == "none":
            out.append("GALADRIEL_SMTP_SECURITY=none : le mot de passe circulerait en clair")
        url = urlsplit(self.public_url)
        if not self.public_url:
            out.append("GALADRIEL_PUBLIC_URL manque")
        elif url.scheme not in ("http", "https") or not url.netloc or url.query or url.fragment:
            out.append("GALADRIEL_PUBLIC_URL : adresse http(s) attendue")
        return out

    @property
    def enabled(self) -> bool:
        return not self.problems
