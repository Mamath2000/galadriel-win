"""Schéma de la base d'une instance : l'index de sa bibliothèque.

Les comptes et les sessions sont dans la base commune (`core.py`), les lieux GeoNames dans la leur (`geo.py`) : une
ligne d'ici qui désigne un compte (`user_id`) n'a pas de clé étrangère, le code la nettoie quand le compte disparaît.

La base est un index reconstructible : la bibliothèque (fichiers + XMP) reste la référence. Seuls les albums et
les favoris n'existent qu'ici ; ils s'exportent en JSON (`app.db.backup`).

Portabilité SQLite / PostgreSQL : types génériques, énumérations en VARCHAR + CHECK (`native_enum=False`),
année et mois dénormalisés pour que les comptes soient de simples `GROUP BY` sans fonction de date.
"""

from __future__ import annotations

import enum
import secrets
from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    false,
    func,
    true,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from .base import enum_type, metadata


class Base(DeclarativeBase):
    metadata = metadata()


class DatePrecision(enum.StrEnum):
    YEAR = "year"
    MONTH = "month"
    DAY = "day"
    TIME = "time"


class DateSource(enum.StrEnum):
    EXIF = "exif"
    PATH = "path"
    MANUAL = "manual"
    UNKNOWN = "unknown"


class TagCategory(enum.StrEnum):
    THEME = "theme"
    PLACE = "place"
    PERSON = "person"


class AlbumMatch(enum.StrEnum):
    ALL = "all"
    ANY = "any"


_enum = enum_type


class Folder(Base):
    __tablename__ = "folder"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("folder.id", ondelete="CASCADE"), index=True)
    # Chemin relatif à la bibliothèque, séparateur `/` ; "" = racine.
    rel_path: Mapped[str] = mapped_column(String(1024), unique=True)
    name: Mapped[str] = mapped_column(String(255))
    # Identité stable du dossier (homelab#509), lue dans son `.galadriel.json` (`library/folder_meta.py`) : un dossier
    # renommé ou déplacé par GalWin garde sa ligne, donc ses partages. Vide tant que le dossier n'en a pas.
    uid: Mapped[str | None] = mapped_column(String(32), unique=True, index=True)

    parent: Mapped[Folder | None] = relationship(remote_side=[id], back_populates="children")
    children: Mapped[list[Folder]] = relationship(back_populates="parent", passive_deletes=True)
    photos: Mapped[list[Photo]] = relationship(back_populates="folder", passive_deletes=True)


class Photo(Base):
    __tablename__ = "photo"
    __table_args__ = (
        CheckConstraint("month IS NULL OR (month >= 1 AND month <= 12)", name="month_range"),
        CheckConstraint("month IS NULL OR year IS NOT NULL", name="month_needs_year"),
        CheckConstraint(
            "(year IS NULL AND date_precision IS NULL AND taken_at IS NULL)"
            " OR (year IS NOT NULL AND date_precision IS NOT NULL AND taken_at IS NOT NULL)",
            name="date_consistent",
        ),
        # Comptes par année / mois et filtres de l'Explorer.
        Index("ix_photo_year_month", "year", "month"),
        # Défilement par curseur (chronologie) : (taken_at, id).
        Index("ix_photo_taken_at_id", "taken_at", "id"),
        Index("ix_photo_folder_taken_at", "folder_id", "taken_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # Identifiant exposé par l'API : hash du chemin relatif (jamais un chemin fourni par le client).
    uid: Mapped[str] = mapped_column(String(16), unique=True)
    rel_path: Mapped[str] = mapped_column(String(1024), unique=True)
    folder_id: Mapped[int] = mapped_column(ForeignKey("folder.id", ondelete="CASCADE"))

    # Fichier (rescan incrémental) : taille et date de modification du fichier et de son XMP annexe éventuel.
    size: Mapped[int] = mapped_column(BigInteger)
    mtime_ns: Mapped[int] = mapped_column(BigInteger)
    sidecar_mtime_ns: Mapped[int | None] = mapped_column(BigInteger)
    # RAW du même nom dans le même dossier (photo.dng à côté de photo.jpg) : fichier d'origine, non indexé à part.
    raw_path: Mapped[str | None] = mapped_column(String(1024))
    width: Mapped[int | None] = mapped_column(Integer)
    height: Mapped[int | None] = mapped_column(Integer)

    # Date de prise de vue. `taken_at` = début de la période connue (1985 → 1985-01-01 00:00), heure locale sans
    # fuseau comme dans l'EXIF ; `year` / `month` ne sont renseignés que jusqu'à la précision connue.
    taken_at: Mapped[datetime | None] = mapped_column(DateTime)
    year: Mapped[int | None] = mapped_column(Integer)
    month: Mapped[int | None] = mapped_column(Integer)
    date_precision: Mapped[DatePrecision | None] = mapped_column(_enum(DatePrecision, "date_precision"))
    date_source: Mapped[DateSource] = mapped_column(
        _enum(DateSource, "date_source"), default=DateSource.UNKNOWN, server_default=DateSource.UNKNOWN.value
    )

    description: Mapped[str | None] = mapped_column(Text)
    place: Mapped[str | None] = mapped_column(String(255))
    lat: Mapped[float | None] = mapped_column(Float)
    lon: Mapped[float | None] = mapped_column(Float)

    # Texte de recherche normalisé (minuscules, sans accents) : dossiers, nom, description, lieu, tags (library.search).
    search_text: Mapped[str | None] = mapped_column(Text)

    indexed_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.current_timestamp())

    folder: Mapped[Folder] = relationship(back_populates="photos")
    tags: Mapped[list[Tag]] = relationship(secondary="photo_tag", back_populates="photos")
    favorite: Mapped[Favorite | None] = relationship(back_populates="photo", passive_deletes=True)

    def set_date(self, when: datetime | None, precision: DatePrecision | None, source: DateSource) -> None:
        """Renseigne la date de façon cohérente avec sa précision (tronque ce qui n'est pas connu)."""
        if when is None or precision is None:
            self.taken_at = self.year = self.month = self.date_precision = None
            self.date_source = DateSource.UNKNOWN
            return
        if precision is DatePrecision.YEAR:
            when = datetime(when.year, 1, 1)
        elif precision is DatePrecision.MONTH:
            when = datetime(when.year, when.month, 1)
        elif precision is DatePrecision.DAY:
            when = datetime(when.year, when.month, when.day)
        self.taken_at = when.replace(tzinfo=None, microsecond=0)
        self.year = when.year
        self.month = None if precision is DatePrecision.YEAR else when.month
        self.date_precision = precision
        self.date_source = source


class Tag(Base):
    __tablename__ = "tag"
    __table_args__ = (UniqueConstraint("category", "name", name="uq_tag_category_name"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    category: Mapped[TagCategory] = mapped_column(
        _enum(TagCategory, "tag_category"), default=TagCategory.THEME, server_default=TagCategory.THEME.value
    )

    photos: Mapped[list[Photo]] = relationship(secondary="photo_tag", back_populates="tags", passive_deletes=True)


class PhotoTag(Base):
    __tablename__ = "photo_tag"
    __table_args__ = (Index("ix_photo_tag_tag_id_photo_id", "tag_id", "photo_id"),)

    photo_id: Mapped[int] = mapped_column(ForeignKey("photo.id", ondelete="CASCADE"), primary_key=True)
    tag_id: Mapped[int] = mapped_column(ForeignKey("tag.id", ondelete="CASCADE"), primary_key=True)


class Album(Base):
    """Un album est une règle sur des tags (tous ou l'un d'eux), avec une période facultative."""

    __tablename__ = "album"
    __table_args__ = (
        CheckConstraint("date_from IS NULL OR date_to IS NULL OR date_from <= date_to", name="period_order"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(255), unique=True)
    match: Mapped[AlbumMatch] = mapped_column(
        _enum(AlbumMatch, "album_match"), default=AlbumMatch.ALL, server_default=AlbumMatch.ALL.value
    )
    date_from: Mapped[date | None] = mapped_column(Date)
    date_to: Mapped[date | None] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.current_timestamp())

    tags: Mapped[list[Tag]] = relationship(secondary="album_tag")


class AlbumTag(Base):
    __tablename__ = "album_tag"

    album_id: Mapped[int] = mapped_column(ForeignKey("album.id", ondelete="CASCADE"), primary_key=True)
    tag_id: Mapped[int] = mapped_column(ForeignKey("tag.id", ondelete="CASCADE"), primary_key=True, index=True)


class Favorite(Base):
    __tablename__ = "favorite"

    photo_id: Mapped[int] = mapped_column(ForeignKey("photo.id", ondelete="CASCADE"), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.current_timestamp())

    photo: Mapped[Photo] = relationship(back_populates="favorite")


class Share(Base):
    """Partage (homelab#426, #427) : des dossiers et / ou des tags ouverts, en lecture seule, à des comptes nommés
    et, en option, à qui connaît un lien secret. L'empreinte du jeton ouvre le lien ; le jeton est gardé en clair pour
    être réaffiché au propriétaire (homelab#520), et ne sort que par la route dédiée."""

    __tablename__ = "share"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)  # interne à cette base, jamais montré
    # Identifiant public (adresses, cookies) : aléatoire, donc unique entre les instances d'un même serveur, dont les
    # compteurs `id` se répètent (homelab#459). Ce n'est pas un secret : il ne donne aucun accès.
    uid: Mapped[str] = mapped_column(String(16), unique=True, index=True, default=lambda: secrets.token_hex(8))
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime)
    # Fin de validité (exclusive, UTC) ; vide = sans expiration.
    expires_at: Mapped[datetime | None] = mapped_column(DateTime)
    active: Mapped[bool] = mapped_column(default=True, server_default=true())
    allow_download: Mapped[bool] = mapped_column(default=False, server_default=false())
    hide_gps: Mapped[bool] = mapped_column(default=False, server_default=false())
    show_people: Mapped[bool] = mapped_column(default=False, server_default=false())  # tags de personne
    # Lien secret facultatif : empreinte SHA-256 du jeton, mot de passe (scrypt) et fin de validité facultatifs.
    secret_hash: Mapped[str | None] = mapped_column(String(64), index=True)
    # Le jeton lui-même (homelab#520) ; vide pour un lien créé avant : il ne peut pas être réaffiché.
    secret_token: Mapped[str | None] = mapped_column(String(64))
    secret_password_hash: Mapped[str | None] = mapped_column(String(255))
    secret_expires_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_access_at: Mapped[datetime | None] = mapped_column(DateTime)
    access_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")

    scope: Mapped[list[ShareScope]] = relationship(cascade="all, delete-orphan", passive_deletes=True)
    people: Mapped[list[ShareUser]] = relationship(cascade="all, delete-orphan", passive_deletes=True)


class ShareScope(Base):
    """Périmètre d'un partage : un dossier (sous-dossiers compris) ou un tag."""

    __tablename__ = "share_scope"
    __table_args__ = (CheckConstraint("(folder_id IS NULL) <> (tag_id IS NULL)", name="folder_xor_tag"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    share_id: Mapped[int] = mapped_column(ForeignKey("share.id", ondelete="CASCADE"), index=True)
    folder_id: Mapped[int | None] = mapped_column(ForeignKey("folder.id", ondelete="CASCADE"))
    tag_id: Mapped[int | None] = mapped_column(ForeignKey("tag.id", ondelete="CASCADE"))


class ShareUser(Base):
    """Compte nommé qui a accès à un partage."""

    __tablename__ = "share_user"

    share_id: Mapped[int] = mapped_column(ForeignKey("share.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)  # compte de la base commune


class ShareGrant(Base):
    """Accès ouvert avec un lien secret : l'identifiant est l'empreinte du jeton du cookie."""

    __tablename__ = "share_grant"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    share_id: Mapped[int] = mapped_column(ForeignKey("share.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    expires_at: Mapped[datetime] = mapped_column(DateTime)


class AuditEvent(Base):
    """Événement d'audit : qui a fait quoi et quand. Sans secret (ni mot de passe, ni jeton de partage)."""

    __tablename__ = "audit_event"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime, index=True)
    username: Mapped[str | None] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(24))  # account, share, access
    summary: Mapped[str] = mapped_column(String(500))
    share_id: Mapped[int | None] = mapped_column(
        Integer, index=True
    )  # pas de clé étrangère : l'audit survit au partage


class OpStatus(enum.StrEnum):
    RUNNING = "running"  # en cours (ou interrompue : annulée au démarrage suivant)
    DONE = "done"
    FAILED = "failed"  # échouée, revenue à l'état précédent
    UNDONE = "undone"  # annulée par une opération `undo`


class LibraryOp(Base):
    """Opération sur les fichiers de la bibliothèque (homelab#421, #422, #423) : journal, annulation, corbeille.

    Comme les comptes, ce journal n'existe que dans la base : il ne se reconstruit pas depuis les fichiers.
    `data` (JSON) garde ce qu'il faut pour annuler : correspondance des chemins dans l'index, photos supprimées et leurs
    favoris, valeurs des métadonnées avant une modification.
    """

    __tablename__ = "library_op"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(32))
    status: Mapped[OpStatus] = mapped_column(_enum(OpStatus, "op_status"))
    summary: Mapped[str] = mapped_column(String(500))
    username: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)
    # Annulation : l'opération `undo` qui a annulé celle-ci, et pour une `undo`, l'opération annulée.
    undone_by: Mapped[int | None] = mapped_column(ForeignKey("library_op.id", ondelete="SET NULL"))
    undo_of: Mapped[int | None] = mapped_column(ForeignKey("library_op.id", ondelete="SET NULL"))
    # Corbeille vidée (délai de conservation dépassé) : l'opération ne peut plus être annulée.
    purged: Mapped[bool] = mapped_column(default=False, server_default=false())
    error: Mapped[str | None] = mapped_column(Text)
    data: Mapped[str] = mapped_column(Text, default="{}")

    items: Mapped[list[LibraryOpItem]] = relationship(
        back_populates="op", order_by="LibraryOpItem.seq", passive_deletes=True
    )


class LibraryOpItem(Base):
    """Un pas d'une opération, dans l'ordre d'exécution. Chemins relatifs à la bibliothèque, séparateur `/`.

    `file` / `dir` : déplacement ou renommage de `src` vers `dst` ; `mkdir` / `rmdir` : création / retrait de `dst` ;
    `meta` : métadonnées écrites dans le fichier `dst`. `size` / `mtime_ns` : état du fichier après l'opération, vérifié
    avant une annulation (un fichier modifié depuis n'est pas touché).
    """

    __tablename__ = "library_op_item"
    __table_args__ = (Index("ix_library_op_item_src", "src"), Index("ix_library_op_item_dst", "dst"))

    op_id: Mapped[int] = mapped_column(ForeignKey("library_op.id", ondelete="CASCADE"), primary_key=True)
    seq: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(8))
    src: Mapped[str | None] = mapped_column(String(1024))
    dst: Mapped[str] = mapped_column(String(1024))
    size: Mapped[int | None] = mapped_column(BigInteger)
    mtime_ns: Mapped[int | None] = mapped_column(BigInteger)
    done: Mapped[bool] = mapped_column(default=False, server_default=false())

    op: Mapped[LibraryOp] = relationship(back_populates="items")
