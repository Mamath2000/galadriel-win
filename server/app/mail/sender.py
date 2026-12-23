"""Envoi de la file, dans le processus de la console seulement.

Un e-mail est réservé (son prochain essai est repoussé) avant d'être envoyé : un arrêt brutal le laisse dans la file, et
deux consoles lancées par erreur ne l'envoient pas deux fois. Une panne du serveur SMTP ou un mot de passe refusé arrête
tout l'envoi un moment : insister ferait bloquer le compte chez le fournisseur.
"""

from __future__ import annotations

import logging
import smtplib
import ssl
import threading
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import format_datetime

from sqlalchemy import delete, func, select, update

from ..auth.sessions import utcnow
from ..db import Database
from ..db.core import InstanceRecord, KnownBrowser, Mail, MailStatus, Manager, User
from . import links
from .config import MailSettings
from .queue import set_enabled
from .templates import INVITE, RESET, TEST, Context, render

log = logging.getLogger("galadriel.mail")

# Attente avant chaque nouvel essai ; la dernière se répète jusqu'à `GIVE_UP`.
RETRY = [timedelta(minutes=m) for m in (1, 5, 15, 30, 60, 120)]
GIVE_UP = timedelta(hours=24)
LEASE = timedelta(minutes=5)  # réservation d'un e-mail pendant son envoi
KEEP = timedelta(days=90)  # durée de conservation du journal
KEEP_BROWSERS = timedelta(days=400)  # durée de vie du cookie qui les reconnaît
POLL = 10.0  # secondes entre deux lectures de la file
TIMEOUT = 30.0  # secondes, pour chaque échange avec le serveur SMTP


class Refused(Exception):
    """Cet e-mail ne partira jamais (adresse refusée…)."""


class Unavailable(Exception):
    """Le serveur ne répond pas ou refuse la connexion : aucun e-mail ne partirait."""


class Later(Exception):
    """Refus passager de cet e-mail."""


def _reply(code: int, message: bytes | str) -> str:
    text = message.decode("utf-8", "replace") if isinstance(message, bytes) else str(message)
    return f"{code} {text}"


@contextmanager
def _closing(smtp: smtplib.SMTP):
    """Ferme la connexion sans rien conclure de la réponse au `QUIT` : le `with` de smtplib lève une erreur si elle est
    inattendue, et un e-mail déjà parti serait renvoyé."""
    try:
        yield
    finally:
        try:
            smtp.quit()
        except (smtplib.SMTPException, OSError):
            smtp.close()


def smtp_send(settings: MailSettings, message: EmailMessage) -> None:
    """Envoie un message ; lève `Refused`, `Later` ou `Unavailable` selon ce qu'il faut faire ensuite."""
    context = ssl.create_default_context()  # certificat et nom du serveur vérifiés
    try:
        if settings.security == "ssl":
            smtp = smtplib.SMTP_SSL(settings.host, settings.port, timeout=TIMEOUT, context=context)
        else:
            smtp = smtplib.SMTP(settings.host, settings.port, timeout=TIMEOUT)
        with _closing(smtp):
            if settings.security == "starttls":
                smtp.starttls(context=context)
            if settings.user:
                smtp.login(settings.user, settings.password)
            try:
                smtp.send_message(message)
            except smtplib.SMTPRecipientsRefused as e:
                code, reply = next(iter(e.recipients.values()))
                raise (Refused if code >= 500 else Later)(f"destinataire refusé : {_reply(code, reply)}") from None
            except smtplib.SMTPSenderRefused as e:  # le réglage est en cause, pas cet e-mail
                raise Unavailable(f"expéditeur refusé : {_reply(e.smtp_code, e.smtp_error)}") from None
            except smtplib.SMTPDataError as e:  # 4xx : quota, liste grise… ; 5xx : contenu refusé
                kind = Refused if e.smtp_code >= 500 else Later
                raise kind(f"message refusé : {_reply(e.smtp_code, e.smtp_error)}") from None
            except smtplib.SMTPNotSupportedError:
                raise Refused("adresse avec des caractères que le serveur SMTP n'accepte pas") from None
    except smtplib.SMTPAuthenticationError as e:
        raise Unavailable(f"identifiant ou mot de passe SMTP refusé : {_reply(e.smtp_code, e.smtp_error)}") from None
    except (smtplib.SMTPException, OSError) as e:
        raise Unavailable(f"serveur SMTP injoignable : {e or type(e).__name__}") from None


Transport = Callable[[MailSettings, EmailMessage], None]


class Mailer:
    def __init__(
        self,
        db: Database,
        settings: MailSettings,
        *,
        transport: Transport = smtp_send,
        now: Callable[[], datetime] = utcnow,
    ):
        self.db, self.settings, self.transport, self.now = db, settings, transport, now
        self.default_url = settings.public_url  # celle de l'environnement
        self.paused_until: datetime | None = None
        self.last_error: str | None = None  # panne en cours ; None dès qu'un envoi réussit
        self._failures = 0  # pannes de suite
        self._sending = threading.Lock()
        self._wake, self._stop = threading.Event(), threading.Event()
        self._thread: threading.Thread | None = None

    # --- tâche de fond --------------------------------------------------------------------------------------

    def use_public_url(self, url: str) -> None:
        """Adresse réglée dans la console ; vide : celle de l'environnement. Vaut pour les prochains e-mails."""
        self.settings = replace(self.settings, public_url=url or self.default_url)
        self.publish()

    def configure(self, account: MailSettings) -> None:
        """Compte d'envoi saisi dans la console : pris en compte tout de suite, et une suspension est levée."""
        self.settings = replace(account, public_url=self.settings.public_url)
        self._recovered()
        self.publish()
        self.wake()

    def publish(self) -> None:
        """Dit à Galadriel, par la base commune, si des e-mails peuvent partir."""
        set_enabled(self.db, self.settings.enabled)

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._loop, name="mailer", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(2)

    def wake(self) -> None:
        """Un e-mail vient d'être déposé par la console : ne pas attendre la prochaine lecture."""
        self._wake.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                if self.settings.enabled:  # sinon la file attend : le compte peut être saisi à tout moment
                    self.run()
            except Exception:  # noqa: BLE001 - la file doit survivre à tout (base verrouillée, disque absent…)
                log.exception("file d'envoi interrompue, nouvel essai dans %d s", POLL)
            self._wake.wait(POLL)
            self._wake.clear()

    # --- file -----------------------------------------------------------------------------------------------

    def run(self) -> int:
        """Envoie tout ce qui est prêt ; renvoie le nombre d'e-mails partis."""
        self._tidy()
        sent = 0
        while not self._stop.is_set() and not (self.paused_until and self.now() < self.paused_until):
            mail = self._claim()
            if mail is None:
                break
            sent += self._deliver(mail)
        return sent

    def _tidy(self) -> None:
        now = self.now()
        with self.db.session() as s:
            # réservé mais jamais confirmé, ou resté en file pendant une longue panne : même abandon
            s.execute(
                update(Mail)
                .where(Mail.status == MailStatus.PENDING, Mail.next_at <= now, Mail.created_at <= now - GIVE_UP)
                .values(
                    status=MailStatus.FAILED, params={}, error=func.coalesce(Mail.error, "resté trop longtemps en file")
                )
            )
            s.execute(delete(Mail).where(Mail.created_at <= now - KEEP))
            s.execute(delete(KnownBrowser).where(KnownBrowser.last_seen_at <= now - KEEP_BROWSERS))

    def _claim(self) -> Mail | None:
        """Le prochain e-mail à envoyer, réservé."""
        now = self.now()
        with self.db.session() as s:
            ready = (Mail.status == MailStatus.PENDING, Mail.next_at <= now)
            mail_id = s.scalar(select(Mail.id).where(*ready).order_by(Mail.next_at, Mail.id).limit(1))
            if mail_id is None:
                return None
            taken = s.execute(
                update(Mail).where(Mail.id == mail_id, *ready).values(next_at=now + LEASE, attempts=Mail.attempts + 1)
            )
            return s.get(Mail, mail_id) if taken.rowcount == 1 else None

    def _deliver(self, mail: Mail) -> bool:
        try:
            message = self._compose(mail)
        except Exception:  # noqa: BLE001 - un e-mail impossible à rédiger ne doit pas bloquer les autres
            log.exception("e-mail %d (%s) impossible à rédiger", mail.id, mail.kind)
            self._settle(mail, MailStatus.FAILED, "impossible à rédiger (voir le journal du serveur)")
            return False
        if message is None:
            self._settle(mail, MailStatus.CANCELLED)
            return False
        try:
            self._transmit(message)
        except Refused as e:
            self._settle(mail, MailStatus.FAILED, str(e))
            return False
        except (Later, Unavailable) as e:
            self._postpone(mail, str(e))
            return False
        self._settle(mail, MailStatus.SENT)
        log.info("e-mail %d (%s) envoyé", mail.id, mail.kind)
        return True

    def _transmit(self, message: EmailMessage) -> None:
        with self._sending:
            settings = self.settings
            try:
                self.transport(settings, message)
            except Unavailable as e:
                if settings.account() != self.settings.account():  # compte remplacé entre-temps : rien à suspendre
                    raise
                self.paused_until = self.now() + RETRY[min(self._failures, len(RETRY) - 1)]
                self._failures += 1
                self.last_error = self._clean(str(e))
                log.warning("envoi des e-mails suspendu : %s", self.last_error)
                raise
            # une réponse, même un refus de cet e-mail, prouve que le serveur et le compte fonctionnent
            except (Refused, Later):
                self._recovered()
                raise
            self._recovered()

    def _recovered(self) -> None:
        self.paused_until, self.last_error, self._failures = None, None, 0

    def _clean(self, error: str) -> str:
        """Réponse du serveur SMTP, sur une ligne ; le mot de passe n'a rien à y faire, mais on s'en assure."""
        text = " ".join(error.split())
        if self.settings.password:
            text = text.replace(self.settings.password, "***")
        return text[:300]

    def _settle(self, mail: Mail, status: MailStatus, error: str | None = None) -> None:
        """Fin de l'histoire : les détails (`params`) ne servent plus, ils sont effacés."""
        if status is MailStatus.FAILED:
            log.warning("e-mail %d (%s) abandonné : %s", mail.id, mail.kind, self._clean(error or ""))
        with self.db.session() as s:
            s.execute(
                update(Mail)
                .where(Mail.id == mail.id)
                .values(
                    status=status,
                    params={},
                    sent_at=self.now() if status is MailStatus.SENT else None,
                    error=self._clean(error) if error else None,
                )
            )

    def _postpone(self, mail: Mail, error: str) -> None:
        now = self.now()
        if now - mail.created_at >= GIVE_UP:
            return self._settle(mail, MailStatus.FAILED, error)
        wait = RETRY[min(mail.attempts, len(RETRY)) - 1]
        with self.db.session() as s:
            s.execute(update(Mail).where(Mail.id == mail.id).values(next_at=now + wait, error=self._clean(error)))

    # --- message --------------------------------------------------------------------------------------------

    def _compose(self, mail: Mail) -> EmailMessage | None:
        """Le message, avec un lien tout neuf s'il en faut un ; None si l'e-mail n'a plus d'objet."""
        now = self.now()
        with self.db.session() as s:
            if mail.manager_id is not None:
                manager = s.get(Manager, mail.manager_id)
                if manager is None or not manager.email:
                    return None
                record = s.get(InstanceRecord, mail.instance_id) if mail.instance_id else None
                to, context = manager.email, self._manager_context(manager, mail.params, record.name if record else "")
            else:
                user = s.get(User, mail.user_id) if mail.user_id is not None else None
                if user is None or not user.email:
                    return None
                # invité activé entre-temps, ou compte sans mot de passe à remplacer
                if (mail.kind == INVITE and user.password_hash) or (mail.kind == RESET and not user.password_hash):
                    return None
                record = s.get(InstanceRecord, user.instance_id)
                if mail.kind in (INVITE, RESET) and record is not None and record.disabled_at is not None:
                    return None
                link = ""
                if mail.kind in (INVITE, RESET):
                    link = f"{self.settings.public_url}/#/activation/{links.create(s, user, now)}"
                to = user.email
                context = Context(
                    name=user.name or user.username,
                    username=user.username,
                    url=self.settings.public_url,
                    instance=record.name if record else "",
                    role=user.profile.value,
                    link=link,
                    params=mail.params,
                )
            s.execute(update(Mail).where(Mail.id == mail.id).values(recipient=to))
        return self.message(to, mail.kind, context, ref=f"{mail.id}.{int(mail.created_at.timestamp())}")

    def _manager_context(self, manager: Manager, params: dict, instance: str = "") -> Context:
        return Context(
            name=manager.name or manager.username,
            username=manager.username,
            url=self.settings.public_url,
            instance=instance,
            params=params,
        )

    def message(self, to: str, kind: str, context: Context, *, ref: str) -> EmailMessage:
        subject, text, page = render(kind, context)
        m = EmailMessage()
        m["From"] = Address(self.settings.sender_name, addr_spec=self.settings.sender)
        m["To"] = Address(addr_spec=to)
        m["Subject"] = subject
        m["Date"] = format_datetime(self.now().replace(tzinfo=UTC).astimezone())
        # le même à chaque essai : une messagerie qui l'aurait déjà reçu peut écarter le doublon
        m["Message-ID"] = f"<galadriel.{ref}@{self.settings.sender.rsplit('@', 1)[1]}>"
        m["Auto-Submitted"] = "auto-generated"  # pas de réponse automatique d'absence
        m.set_content(text)
        m.add_alternative(page, subtype="html")
        return m

    def send_test(self, manager: Manager) -> None:
        """E-mail de test, envoyé tout de suite et sans passer par la file ; inscrit au journal dans tous les cas.
        Réussi, il lève une éventuelle suspension."""
        now = self.now()
        mail = Mail(
            kind=TEST,
            status=MailStatus.FAILED,
            created_at=now,
            next_at=now,
            manager_id=manager.id,
            recipient=manager.email,
            params={},
            attempts=1,
            error="envoi interrompu",
        )
        with self.db.session() as s:
            s.add(mail)
        message = self.message(
            manager.email, TEST, self._manager_context(manager, {}), ref=f"{mail.id}.{int(now.timestamp())}"
        )
        try:
            self._transmit(message)
        except (Refused, Later, Unavailable) as e:
            self._settle(mail, MailStatus.FAILED, str(e))
            raise
        self._settle(mail, MailStatus.SENT)
        self.wake()

    # --- journal --------------------------------------------------------------------------------------------

    def recent(self, limit: int = 100) -> list[Mail]:
        with self.db.session() as s:
            return list(s.scalars(select(Mail).order_by(Mail.id.desc()).limit(limit)))
