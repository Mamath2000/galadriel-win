"""Identification des personnes sur les photos (moteur local de GalWin seulement).

Un **visage** détecté appartient à un **groupe de détection** (des visages que le moteur juge semblables), et un groupe
peut être rattaché à une **personne**. Rien n'est écrit dans une photo avant qu'un groupe soit confirmé : les noms
confirmés deviennent alors des tags `Personnes|<nom>`. Voir docs/personnes.md.
"""

from .service import People, PeopleBusy, PeopleError

__all__ = ["People", "PeopleBusy", "PeopleError"]
