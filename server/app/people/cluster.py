"""Regroupement des visages semblables : calcul pur, sans base ni fichier.

Ressemblance de deux groupes = moyenne des ressemblances de leurs visages, c'est-à-dire le produit des sommes de leurs
empreintes divisé par leurs effectifs. Aucune matrice visage × visage à garder d'une analyse à l'autre.
"""

from __future__ import annotations

from collections.abc import Iterable

import numpy as np

THRESHOLD = 0.36  # réglage retenu sur l'échantillon du propriétaire


def similarity(sums_a: np.ndarray, n_a: np.ndarray, sums_b: np.ndarray, n_b: np.ndarray) -> np.ndarray:
    """Ressemblance moyenne de chaque groupe de `a` avec chaque groupe de `b`."""
    return (sums_a @ sums_b.T) / (n_a[:, None] * n_b[None, :])


def merge(
    sums: np.ndarray,
    counts: np.ndarray,
    photos: list[Iterable[int]],
    apart: Iterable[tuple[int, int]] = (),
    threshold: float = THRESHOLD,
) -> list[int]:
    """Réunit les groupes qui se ressemblent, du plus sûr au moins sûr ; rend le représentant de chacun (le plus petit
    indice de son groupe). Jamais réunis : deux groupes qui ont une photo en commun (deux visages d'une même photo sont
    deux personnes), et les paires `apart` (séparées par l'utilisateur)."""
    n = len(sums)
    label = list(range(n))
    if n < 2:
        return label
    size = counts.astype(np.float32)
    sim = similarity(sums, size, sums, size).astype(np.float32)
    np.fill_diagonal(sim, -np.inf)
    where: dict[int, list[int]] = {}
    for i, ids in enumerate(photos):
        for p in set(ids):
            where.setdefault(p, []).append(i)
    for ids in where.values():
        if len(ids) > 1:
            sim[np.ix_(ids, ids)] = -np.inf
    for a, b in apart:
        sim[a, b] = sim[b, a] = -np.inf
    # Meilleur voisin de chaque ligne, tenu à jour : une fusion ne recalcule que les lignes qu'elle concerne.
    best = sim.argmax(axis=1)
    value = sim[np.arange(n), best]
    while True:
        i = int(value.argmax())
        if value[i] < threshold:
            return label
        a, b = sorted((i, int(best[i])))
        row = (sim[a] * size[a] + sim[b] * size[b]) / (size[a] + size[b])  # -inf : l'interdiction se transmet
        sim[a], sim[:, a] = row, row
        sim[b], sim[:, b] = -np.inf, -np.inf
        size[a] += size[b]
        label = [a if g == b else g for g in label]
        stale = np.flatnonzero((best == a) | (best == b) | (np.arange(n) == a) | (np.arange(n) == b))
        best[stale] = sim[stale].argmax(axis=1)
        value[stale] = sim[stale, best[stale]]


def halves(vectors: np.ndarray) -> np.ndarray:
    """Coupure proposée d'un groupe en deux : vrai pour les visages du second. Le premier visage reste du premier côté.
    Départ des deux visages les moins ressemblants, puis chacun rejoint le côté dont il est le plus proche."""
    n = len(vectors)
    if n < 2:
        return np.zeros(n, bool)
    sim = vectors @ vectors.T
    a, b = divmod(int(sim.argmin()), n)
    side = sim[b] > sim[a]
    side[a], side[b] = False, True
    for _ in range(20):
        new = vectors @ vectors[side].mean(axis=0) > vectors @ vectors[~side].mean(axis=0)
        if new.all() or not new.any() or (new == side).all():
            break
        side = new
    return ~side if side[0] else side
