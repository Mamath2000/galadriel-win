"""Écran « E-mails » de la console (maquette 17, homelab#469) : compte d'envoi, e-mail de test, derniers envois.

Le compte est gardé dans le fichier de secrets de la console ; son mot de passe n'est jamais renvoyé.
Le journal donne le type, le destinataire et l'état d'un e-mail, jamais son contenu.
"""

from __future__ import annotations

from email.headerregistry import Address
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from ..auth.api import http_error
from ..auth.sessions import AuthError
from ..db.core import Mail, MailStatus
from ..mail.config import SECURITY, MailSettings
from ..mail.sender import Later, Mailer, Refused, Unavailable
from .hosting import Hosting
from .managers import ManagerAuth, manager_dto
from .secret_file import SecretFile


class EmailBody(BaseModel):
    email: str = Field(max_length=254)  # "" efface l'adresse


class AccountBody(BaseModel):
    host: str = Field(max_length=253)  # "" efface le compte, mot de passe compris
    port: int | None = Field(default=None, ge=1, le=65535)  # None : celui du chiffrement
    security: Literal["ssl", "starttls", "none"] = "ssl"
    user: str = Field(default="", max_length=320)
    password: str = Field(default="", max_length=1000)  # "" : garde celui qui est enregistré
    sender: str = Field(default="", max_length=254)
    sender_name: str = Field(default="", max_length=120)


def mail_dto(mail: Mail) -> dict:
    return {
        "id": mail.id,
        "kind": mail.kind,
        "status": mail.status.value,
        "created_at": mail.created_at,
        "sent_at": mail.sent_at,
        "next_at": mail.next_at if mail.status is MailStatus.PENDING else None,
        "recipient": mail.recipient,
        "instance_id": mail.instance_id,
        "attempts": mail.attempts,
        "error": mail.error,
    }


def create_mail_router(mailer: Mailer, managers: ManagerAuth, hosting: Hosting, secrets: SecretFile) -> APIRouter:
    router = APIRouter()

    @router.get("/api/mails")
    def mails():
        c = mailer.settings
        return {
            "enabled": c.enabled,
            "problems": c.problems,
            "settings": {
                "host": c.host,
                "port": c.port,
                "security": c.security,
                "user": c.user,
                "password_set": bool(c.password),
                "sender": c.sender,
                "sender_name": c.sender_name,
                "public_url": c.public_url,
            },
            "error": mailer.last_error,
            "paused_until": mailer.paused_until,
            "mails": [mail_dto(m) for m in mailer.recent()],
        }

    @router.put("/api/mails/settings")
    def set_account(body: AccountBody, request: Request):
        before, host, user = mailer.settings, body.host.strip(), body.user.strip()
        if not host:
            account = MailSettings()
        else:
            password = body.password if user else ""
            if user and not password and before.password:
                # une session volée ne doit pas pouvoir envoyer le mot de passe enregistré à un autre serveur
                if host != before.host:
                    raise HTTPException(422, "smtp_password_required")
                password = before.password
            account = MailSettings(
                host=host,
                port=body.port or SECURITY[body.security],
                security=body.security,
                user=user,
                password=password,
                sender=body.sender.strip(),
                sender_name=" ".join(body.sender_name.split()) or "Galadriel",
            )
            if account.account_problems:
                raise HTTPException(422, " ; ".join(account.account_problems))
        if account.account() != before.account():
            secrets.put("smtp", account.account() if host else {})
            mailer.configure(account)
            summary = f"Compte d'envoi des e-mails modifié ({host})" if host else "Compte d'envoi des e-mails effacé"
            hosting.record(request.state.user.username, "settings_updated", None, summary)
        return mails()

    @router.post("/api/mails/test")
    def send_test(request: Request):
        """Envoie tout de suite un e-mail de test au gestionnaire connecté ; l'erreur du serveur SMTP revient telle
        quelle."""
        manager = request.state.user
        if not mailer.settings.enabled:
            raise HTTPException(409, "mail_disabled")
        if not manager.email:
            raise HTTPException(409, "no_email")
        try:
            mailer.send_test(manager)
        except (Refused, Later, Unavailable) as e:
            raise HTTPException(502, str(e)) from None
        return {"ok": True}

    @router.put("/api/account/email")
    def set_email(body: EmailBody, request: Request):
        try:
            if body.email.strip():
                Address(addr_spec=body.email.strip())
            return manager_dto(managers.set_email(request.state.user.id, body.email))
        except AuthError as e:
            raise http_error(e) from None
        except (ValueError, IndexError):
            raise HTTPException(422, "invalid_email") from None

    return router
