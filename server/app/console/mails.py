"""Écran « E-mails » de la console (maquette 17, homelab#469) : réglages en lecture seule, e-mail de test, derniers
envois.

Les réglages viennent de l'environnement (`mail.config`) : la console les montre, sans le mot de passe, sans
pouvoir les modifier. Le journal donne le type, le destinataire et l'état d'un e-mail, jamais son contenu.
"""

from __future__ import annotations

from email.headerregistry import Address

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from ..auth.api import http_error
from ..auth.sessions import AuthError
from ..db.core import Mail, MailStatus
from ..mail.sender import Later, Mailer, Refused, Unavailable
from .managers import ManagerAuth, manager_dto


class EmailBody(BaseModel):
    email: str = Field(max_length=254)  # "" efface l'adresse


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


def create_mail_router(mailer: Mailer, managers: ManagerAuth) -> APIRouter:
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
