"""Schéma de la base commune (`GALADRIEL_CONSOLE_DATA/core.db`, homelab#457) : ce qui concerne l'hébergement, jamais le
contenu des photos. Registre des instances, comptes et sessions, gestionnaires de la console et leur journal, e-mails à
envoyer et liens à usage unique (homelab#458).

Un compte appartient à une seule instance, avec un seul rôle : pas de table de membres, l'instance et le rôle sont sur
le compte. Seule la console crée une instance ; Galadriel lit le registre et gère les comptes de son instance.

Un gestionnaire de la console (`Manager`) n'est pas un compte d'instance : autre table, autres sessions, autre cookie.
Il peut porter le même identifiant que son compte dans une instance sans que l'un ouvre l'autre.
"""

from __future__ import annotations

import enum
import re
from datetime import datetime

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, LargeBinary, String, UniqueConstraint, false, func, true
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from .base import enum_type, metadata

# Identifiant d'instance : nom court figé (nom de son dossier, de son espace de noms PBS, de son dossier Syncthing).
INSTANCE_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,30}[a-z0-9]$")


class CoreBase(DeclarativeBase):
    metadata = metadata()


class InstanceRecord(CoreBase):
    """Une instance du registre : une photothèque hébergée, dans `GALADRIEL_INSTANCES/<id>/`."""

    __tablename__ = "instance"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)  # figé à la création
    name: Mapped[str] = mapped_column(String(120))  # nom affiché, modifiable
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.current_timestamp())
    # Désactivée par la console (UTC) : ni connexion, ni partages, ni synchro ; ses fichiers ne bougent pas.
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime)
    # Double authentification (homelab#419), réglée par le propriétaire : obligatoire ou non, et durée (jours) d'un
    # appareil de confiance.
    require_2fa: Mapped[bool] = mapped_column(default=False, server_default=false())
    trusted_days: Mapped[int] = mapped_column(Integer, default=30, server_default="30")


class UserProfile(enum.StrEnum):
    """Rôle dans l'instance (homelab#460) ; ce qu'il permet est dans `auth/policy.py`."""

    OWNER = "owner"  # propriétaire : tout, dont les utilisateurs et les partages
    OPERATOR = "operator"  # opérateur : import, édition, albums, corbeille
    READER = "reader"  # lecteur : consultation


class User(CoreBase):
    """Compte d'une instance. Ne se reconstruit pas depuis les fichiers."""

    __tablename__ = "user"
    # Jamais un identifiant réutilisé : une ligne oubliée dans une base d'instance ne passe pas à un nouveau compte.
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # Identifiant de connexion, toujours en minuscules, unique sur le serveur (la connexion ne demande pas l'instance).
    username: Mapped[str] = mapped_column(String(64), unique=True)
    # Unique sur le serveur : une adresse déjà utilisée dans une instance ne peut pas être invitée dans une autre.
    email: Mapped[str | None] = mapped_column(String(254), unique=True)
    name: Mapped[str | None] = mapped_column(String(120))
    instance_id: Mapped[str] = mapped_column(ForeignKey("instance.id", ondelete="CASCADE"), index=True)
    profile: Mapped[UserProfile] = mapped_column(enum_type(UserProfile, "user_profile"))
    # `scrypt$N$r$p$sel$empreinte` ; vide = compte invité qui n'a pas encore choisi le sien (ne peut pas se connecter).
    password_hash: Mapped[str | None] = mapped_column(String(255))
    # Mot de passe temporaire : à remplacer avant tout autre usage.
    must_change_password: Mapped[bool] = mapped_column(default=False, server_default=false())
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime)
    # E-mail quotidien quand des photos attendent dans la boîte d'arrivée (propriétaire, homelab#472).
    notify_inbox: Mapped[bool] = mapped_column(default=True, server_default=true())
    # Double authentification (homelab#419) : secret chiffré par `auth/vault.py`, en attente de son premier code tant
    # que `totp_enabled_at` est vide ; dernier pas de temps utilisé, pour qu'un code ne serve qu'une fois.
    totp_secret: Mapped[str | None] = mapped_column(String(255))
    totp_enabled_at: Mapped[datetime | None] = mapped_column(DateTime)
    totp_last_step: Mapped[int | None] = mapped_column(Integer)

    sessions: Mapped[list[AuthSession]] = relationship(back_populates="user", passive_deletes=True)


class AuthSession(CoreBase):
    """Session d'un navigateur. L'identifiant est l'empreinte du jeton du cookie : il ne permet pas de la rejouer."""

    __tablename__ = "auth_session"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime)
    # Fin effective : la fin absolue ou le délai d'inactivité depuis la dernière utilisation, le premier des deux.
    expires_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    ends_at: Mapped[datetime] = mapped_column(DateTime)
    ip: Mapped[str | None] = mapped_column(String(64))
    user_agent: Mapped[str | None] = mapped_column(String(256))
    # Étape de la connexion (homelab#419) : `full`, ou en attente du code (`totp`) ou de l'activation (`enroll`). Seule
    # une session `full` ouvre l'application.
    stage: Mapped[str] = mapped_column(String(8), default="full", server_default="full")
    factor_at: Mapped[datetime | None] = mapped_column(DateTime)  # dernier second facteur validé

    user: Mapped[User] = relationship(back_populates="sessions")


class RecoveryCode(CoreBase):
    """Code de secours pas encore utilisé, par son empreinte (HMAC, `auth/vault.py`)."""

    __tablename__ = "recovery_code"

    user_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), primary_key=True)
    digest: Mapped[str] = mapped_column(String(64), primary_key=True)


class TrustedDevice(CoreBase):
    """Appareil où le code n'est plus demandé pendant un temps (cookie, par l'empreinte de son jeton) ; le mot de passe,
    lui, l'est toujours. Rien à voir avec `KnownBrowser`, qui ne donne aucun droit."""

    __tablename__ = "trusted_device"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    last_used_at: Mapped[datetime] = mapped_column(DateTime)
    expires_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    ip: Mapped[str | None] = mapped_column(String(64))
    user_agent: Mapped[str | None] = mapped_column(String(256))


class Passkey(CoreBase):
    """Clé d'accès (WebAuthn, homelab#419) : la partie publique seulement. `id` : empreinte de l'identifiant de la
    clé."""

    __tablename__ = "passkey"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(60))
    credential_id: Mapped[bytes] = mapped_column(LargeBinary)
    public_key: Mapped[bytes] = mapped_column(LargeBinary)
    sign_count: Mapped[int] = mapped_column(Integer)  # compteur de l'appareil ; 0 s'il n'en tient pas
    created_at: Mapped[datetime] = mapped_column(DateTime)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime)


class WebauthnChallenge(CoreBase):
    """Défi en cours, par son empreinte : il ne sert qu'une fois, pour cet usage et ce compte (aucun : connexion)."""

    __tablename__ = "webauthn_challenge"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    purpose: Mapped[str] = mapped_column(String(8))
    user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime, index=True)


class Manager(CoreBase):
    """Gestionnaire du serveur : se connecte à la console, jamais à une instance."""

    __tablename__ = "manager"
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str | None] = mapped_column(String(120))
    # Où partent ses alertes et l'e-mail de test ; rien à voir avec l'adresse d'un compte d'instance.
    email: Mapped[str | None] = mapped_column(String(254))
    password_hash: Mapped[str | None] = mapped_column(String(255))
    must_change_password: Mapped[bool] = mapped_column(default=False, server_default=false())
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime)


class ManagerSession(CoreBase):
    """Session d'un gestionnaire dans la console ; comme `AuthSession`, sans double authentification."""

    __tablename__ = "manager_session"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    # attribut `user_id` comme `AuthSession` : `auth/sessions.py` traite les deux tables de la même façon
    user_id: Mapped[int] = mapped_column("manager_id", ForeignKey("manager.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime)
    expires_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    ends_at: Mapped[datetime] = mapped_column(DateTime)
    ip: Mapped[str | None] = mapped_column(String(64))
    user_agent: Mapped[str | None] = mapped_column(String(256))


class ConsoleEvent(CoreBase):
    """Journal de la console : qui a fait quoi sur les instances. Sans secret."""

    __tablename__ = "console_event"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime, index=True)  # UTC
    manager: Mapped[str | None] = mapped_column(String(64))  # vide = console en ligne de commande
    kind: Mapped[str] = mapped_column(String(32))
    # pas de clé étrangère : le journal survit à ce qu'il nomme
    instance_id: Mapped[str | None] = mapped_column(String(32))
    summary: Mapped[str] = mapped_column(String(500))


class ServerSettings(CoreBase):
    """Réglages du serveur modifiés dans la console, écran « Réglages » (une seule ligne) ; lecture et écriture dans
    `server_settings.py`. Sans secret : Galadriel lit aussi cette base."""

    __tablename__ = "server_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    public_url: Mapped[str] = mapped_column(String(300), default="", server_default="")  # vide : non réglée ici
    max_scans: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    updated_at: Mapped[datetime] = mapped_column(DateTime)  # UTC


class AccountLink(CoreBase):
    """Lien à usage unique envoyé par e-mail : activer un compte invité, ou choisir un nouveau mot de passe. Seule
    l'empreinte du jeton est gardée, comme pour une session."""

    __tablename__ = "account_link"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    expires_at: Mapped[datetime] = mapped_column(DateTime, index=True)


class KnownBrowser(CoreBase):
    """Navigateur où un compte s'est déjà connecté (cookie `galadriel_browser`, par son empreinte) : une connexion
    depuis un autre déclenche une alerte. Il ne donne aucun droit."""

    __tablename__ = "known_browser"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), primary_key=True, index=True)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, index=True)


class MailStatus(enum.StrEnum):
    PENDING = "pending"  # à envoyer, ou à réessayer à `next_at`
    SENT = "sent"
    FAILED = "failed"  # abandonné : refus définitif, ou trop d'essais
    CANCELLED = "cancelled"  # sans objet au moment de l'envoi (compte supprimé ou déjà activé…)


class Mail(CoreBase):
    """File d'envoi et journal des e-mails. Galadriel et la console y déposent, **seule la console envoie**.

    Ni texte ni lien : l'e-mail est rédigé, et son jeton créé, au moment de l'envoi. `params` (nom d'un partage, adresse
    d'une connexion) est vidé dès que l'e-mail est parti ou abandonné.
    """

    __tablename__ = "mail"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(32))  # `mail.templates.KINDS`
    status: Mapped[MailStatus] = mapped_column(enum_type(MailStatus, "mail_status"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    # Destinataire : un compte ou un gestionnaire ; son adresse est relue à l'envoi.
    user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id", ondelete="SET NULL"), index=True)
    manager_id: Mapped[int | None] = mapped_column(ForeignKey("manager.id", ondelete="SET NULL"), index=True)
    # Pour le journal, qui survit au compte et à l'instance.
    recipient: Mapped[str] = mapped_column(String(254))
    instance_id: Mapped[str | None] = mapped_column(String(32))
    # Ce dont il parle (identifiant public d'un partage) : ne pas prévenir deux fois la même personne.
    ref: Mapped[str | None] = mapped_column(String(64))
    params: Mapped[dict] = mapped_column(JSON, default=dict)
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    next_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime)
    error: Mapped[str | None] = mapped_column(String(300))


class MailState(CoreBase):
    """Ce que la console dit de l'envoi, à son démarrage (une seule ligne) : Galadriel ne connaît aucun réglage SMTP, il
    lit ici s'il peut proposer une invitation ou « mot de passe oublié »."""

    __tablename__ = "mail_state"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    enabled: Mapped[bool] = mapped_column(default=False, server_default=false())
    updated_at: Mapped[datetime] = mapped_column(DateTime)


# --- Réception des scans du téléphone par Syncthing (homelab#471) ------------------------------------------------
# L'instance écrit l'état voulu et une demande ; la console, seule à détenir la clé de l'API de Syncthing, l'applique.
# Ni secret ni chemin ici : la console calcule le dossier de chaque partage depuis l'instance et `dirname`, qu'elle
# revalide. Pas de clé étrangère vers `instance` : un retrait doit pouvoir s'appliquer après la disparition de
# l'instance.


class SyncInstance(CoreBase):
    """Synchro du téléphone d'une instance : activée ou non par son propriétaire, et ce que la console en a fait."""

    __tablename__ = "sync_instance"

    instance_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    enabled: Mapped[bool] = mapped_column(default=False, server_default=false())
    updated_at: Mapped[datetime] = mapped_column(DateTime)
    applied_at: Mapped[datetime | None] = mapped_column(DateTime)  # dernière application réussie par la console
    error: Mapped[str | None] = mapped_column(String(300))  # dernière erreur de la console, sans secret


class SyncPairing(CoreBase):
    """Association en cours : l'utilisateur a ajouté le serveur dans Syncthing sur son téléphone et donne le début de
    l'identifiant de celui-ci. La console cherche, parmi les appareils inconnus qui se présentent, celui qui commence
    ainsi : Galadriel ne voit jamais la liste de ces appareils, qui peuvent être ceux d'une autre instance."""

    __tablename__ = "sync_pairing"

    user_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), primary_key=True)
    instance_id: Mapped[str] = mapped_column(String(32), index=True)
    code: Mapped[str] = mapped_column(String(7))
    created_at: Mapped[datetime] = mapped_column(DateTime)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    error: Mapped[str | None] = mapped_column(String(32))  # code d'erreur montré par l'interface


class SyncDevice(CoreBase):
    """Le téléphone d'un utilisateur (un seul par compte), associé par la console. Il ne sert qu'une instance (clé
    primaire : son ID)."""

    __tablename__ = "sync_device"

    device_id: Mapped[str] = mapped_column(String(63), primary_key=True)  # forme canonique
    instance_id: Mapped[str] = mapped_column(String(32), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(60))
    added_at: Mapped[datetime] = mapped_column(DateTime)
    error: Mapped[str | None] = mapped_column(String(300))  # partages du téléphone que la console n'a pas acceptés


class SyncStation(CoreBase):
    """Le PC GalWin du propriétaire (homelab#507), un seul par instance : la console lui partage le dossier atelier de
    l'instance, en envoi-réception. Déclaré par l'instance ; `connected` et `last_seen` sont relevés par la console,
    seule à parler à Syncthing."""

    __tablename__ = "sync_station"

    instance_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    device_id: Mapped[str] = mapped_column(String(63), unique=True)  # forme canonique
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(60))
    added_at: Mapped[datetime] = mapped_column(DateTime)
    connected: Mapped[bool] = mapped_column(default=False, server_default=false())
    last_seen: Mapped[datetime | None] = mapped_column(DateTime)  # UTC
    # Jeton du poste (homelab#507) : son empreinte SHA-256 seulement ; il ne donne que l'archive, le transfert et
    # l'appairage (niveau `station` de `auth/policy.py`). Retirer ou remplacer le poste le révoque.
    token_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    token_at: Mapped[datetime | None] = mapped_column(DateTime)  # UTC
    # Âge minimal (secondes) d'un fichier de la boîte d'arrivée avant son transfert automatique vers l'atelier.
    transfer_delay: Mapped[int] = mapped_column(default=3600, server_default="3600")


class SyncFolder(CoreBase):
    """Un partage créé sur le téléphone, reçu dans la boîte d'arrivée : `inbox/<instance>/<dirname>/`, un lot de
    l'atelier. En Réception seule, avec ce seul téléphone."""

    __tablename__ = "sync_folder"
    __table_args__ = (UniqueConstraint("instance_id", "dirname"), {"sqlite_autoincrement": True})

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    instance_id: Mapped[str] = mapped_column(String(32), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), index=True)
    device_id: Mapped[str] = mapped_column(ForeignKey("sync_device.device_id", ondelete="CASCADE"), index=True)
    label: Mapped[str] = mapped_column(String(40))
    dirname: Mapped[str] = mapped_column(String(120))  # « <identifiant> - <libellé> », figé à la création
    created_at: Mapped[datetime] = mapped_column(DateTime)
    # Identifiant dans Syncthing : celui du téléphone, ou `galadriel.<instance>.<n>` (créé avant l'association).
    remote_id: Mapped[str] = mapped_column(String(128), index=True, unique=True, server_default="")
    # Retiré dans Galadriel : le téléphone le propose toujours, la console ne doit pas le reprendre d'elle-même.
    removed_at: Mapped[datetime | None] = mapped_column(DateTime)


class SyncRequestStatus(enum.StrEnum):
    PENDING = "pending"
    DONE = "done"
    FAILED = "failed"  # refusée par la console (instance inconnue, plafond…) ; le détail est dans `error`


class SyncRequest(CoreBase):
    """Demande déposée par une instance (dans la transaction de ce qu'elle change) : la console fait converger
    Syncthing vers l'état voulu de l'instance, puis la marque traitée. Journal des demandes."""

    __tablename__ = "sync_request"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    instance_id: Mapped[str] = mapped_column(String(32), index=True)
    kind: Mapped[str] = mapped_column(String(16))  # `sync.requests.KINDS`
    summary: Mapped[str] = mapped_column(String(200))
    user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id", ondelete="SET NULL"))
    status: Mapped[SyncRequestStatus] = mapped_column(enum_type(SyncRequestStatus, "sync_request_status"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    done_at: Mapped[datetime | None] = mapped_column(DateTime)
    error: Mapped[str | None] = mapped_column(String(300))


class SyncState(CoreBase):
    """Ce que la console dit de Syncthing (une seule ligne) : Galadriel n'en connaît ni l'adresse ni la clé, il lit
    ici si la synchro peut être proposée et l'ID de l'appareil serveur à montrer au téléphone."""

    __tablename__ = "sync_state"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    configured: Mapped[bool] = mapped_column(default=False, server_default=false())  # adresse et clé données
    server_device_id: Mapped[str | None] = mapped_column(String(63))
    version: Mapped[str | None] = mapped_column(String(40))
    error: Mapped[str | None] = mapped_column(String(300))  # Syncthing injoignable, clé refusée…
    checked_at: Mapped[datetime | None] = mapped_column(DateTime)
