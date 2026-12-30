"""Lieux GeoNames hors ligne : import des fichiers de GeoNames dans l'index, recherche par préfixe.

Sert à donner des coordonnées GPS au lieu saisi dans l'atelier (homelab#414). Rien ne sort du homelab : seuls les
fichiers publics de GeoNames sont téléchargés, à l'import. Données GeoNames, licence CC BY 4.0.
"""

from .names import matches, normalize
from .search import Place, available, search

__all__ = ["Place", "available", "matches", "normalize", "search"]
