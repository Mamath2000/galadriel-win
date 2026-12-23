"""Schéma de la base GeoNames (`GALADRIEL_CONSOLE_DATA/geonames/geonames.db`) : données de référence communes à toutes
les instances, écrites par `make geonames-import`, lues seulement par les instances. Aucune photo n'y fait référence."""

from __future__ import annotations

from sqlalchemy import BigInteger, Float, ForeignKey, Integer, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from .base import metadata


class GeoBase(DeclarativeBase):
    metadata = metadata()


class GeoPlace(GeoBase):
    """Lieu GeoNames : coordonnées proposées pour le lieu saisi dans l'atelier.

    Données de référence, réimportables à tout moment (GeoNames, CC BY 4.0) ; `id` = geonameid.
    """

    __tablename__ = "geoplace"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    name: Mapped[str] = mapped_column(String(200))
    admin2: Mapped[str | None] = mapped_column(String(200))  # département
    admin1: Mapped[str | None] = mapped_column(String(200))  # région
    country: Mapped[str] = mapped_column(String(2))
    country_name: Mapped[str | None] = mapped_column(String(100))
    lat: Mapped[float] = mapped_column(Float)
    lon: Mapped[float] = mapped_column(Float)
    population: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    feature: Mapped[str] = mapped_column(String(10))  # code GeoNames : PPL, PPLA2, PPLX…


class GeoName(GeoBase):
    """Nom normalisé (minuscules, sans accents) d'un lieu GeoNames : recherche par préfixe sur l'index de la clé."""

    __tablename__ = "geoname"

    key: Mapped[str] = mapped_column(String(200), primary_key=True)
    place_id: Mapped[int] = mapped_column(ForeignKey("geoplace.id", ondelete="CASCADE"), primary_key=True, index=True)
