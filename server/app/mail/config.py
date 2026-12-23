"""Réglages de l'envoi, saisis dans la console et gardés dans son fichier de secrets (`console/secret_file.py`)."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from email.headerregistry import Address

from ..server_settings import valid_url

SECURITY = {"ssl": 465, "starttls": 587, "none": 25}  # chiffrement -> port habituel
_ADDRESS = re.compile(r"^[^@\s<>\"]+@[^@\s<>\"]+$")


def _valid_address(value: str) -> bool:
    try:
        Address(addr_spec=value)
    except (ValueError, IndexError):
        return False
    return bool(_ADDRESS.match(value))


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
    # dont l'en-tête `Host` est choisi par le client. Celle de l'écran « Réglages » la remplace
    # (`Mailer.use_public_url`).
    public_url: str = ""

    def account(self) -> dict:
        """Ce qui va dans le fichier de secrets : tout, sauf l'adresse publique, réglée à part."""
        return {k: v for k, v in asdict(self).items() if k != "public_url"}

    @property
    def account_problems(self) -> list[str]:
        """Ce qui manque au compte d'envoi. Ne cite jamais le mot de passe."""
        out = []
        if not self.host:
            out.append("Serveur SMTP manquant")
        if self.security not in SECURITY:
            out.append("Chiffrement : ssl, starttls ou none")
        if not self.sender:
            out.append("Adresse de l'expéditeur manquante")
        elif not _valid_address(self.sender):
            out.append("Adresse de l'expéditeur invalide")
        if bool(self.user) != bool(self.password):
            out.append("L'identifiant et le mot de passe vont ensemble")
        if self.user and self.security == "none":
            out.append("Sans chiffrement, le mot de passe circulerait en clair")
        return out

    @property
    def problems(self) -> list[str]:
        """Ce qui empêche d'envoyer ; vide si tout est réglé."""
        out = self.account_problems
        if not self.public_url:
            out.append("Adresse publique de Galadriel manquante (écran Réglages)")
        elif not valid_url(self.public_url):
            out.append("Adresse publique de Galadriel : adresse http(s) attendue (GALADRIEL_PUBLIC_URL)")
        return out

    @property
    def enabled(self) -> bool:
        return not self.problems
