"""Installation de GalWin dans la fenêtre : au premier lancement, aucun dossier n'est pris par défaut.

Étape « folders » : bibliothèque, boîte d'arrivée, atelier et archive, choisis par le sélecteur de dossiers de
Windows, puis le moteur local est (re)lancé avec eux. Étape « server » : relier le PC au serveur (`link.py`),
facultatif. Ensuite « done ».

Règles des dossiers : quatre dossiers distincts, aucun dans un autre, pas un disque entier. L'atelier doit être vide
(ou un atelier existant) : son contenu serait pris pour des lots en cours, et partirait sur le serveur si le PC y est
relié par Syncthing. Les dossiers se changent ensuite dans Paramètres › Dossiers (`folders.py`), avec les mêmes règles.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Callable
from pathlib import Path

from config import ARCHIVE_MODES, Config, clean_path

FOLDERS = ("library", "inbox", "atelier", "archive")
ATELIER_MARKS = ("plan.json", ".stfolder")  # un atelier déjà en service


def step(cfg: Config) -> str:
    if not cfg.folders_chosen:
        return "folders"
    return "done" if cfg.setup_done else "server"


def status(cfg: Config) -> dict:
    return {
        "step": step(cfg),
        "library": cfg.library or "",
        "inbox": cfg.inbox or "",
        "atelier": cfg.atelier or "",
        "archive": cfg.archive or "",
        "archive_mode": cfg.archive_mode,
    }


def _inside(a: Path, b: Path) -> bool:
    return a == b or b in a.parents


def check(values: dict, home: Path, current: dict[str, Path] | None = None) -> dict[str, str]:
    """Les erreurs, par champ (`library`, `inbox`, `atelier`, `archive`, `archive_mode`) ; vide si tout va. `current` :
    les dossiers déjà en service (`folders.py`) ; un dossier inchangé n'est pas remis en cause, un nouvel atelier
    doit être vide."""
    current = current or {}
    errors: dict[str, str] = {}
    paths: dict[str, Path] = {}
    for key in FOLDERS:
        raw = str(values.get(key) or "").strip()
        if not raw:
            errors[key] = "Choisissez un dossier."
            continue
        if re.fullmatch(r"[A-Za-z]:[\\/]?", raw):
            errors[key] = "Choisissez un dossier, pas un disque entier."
            continue
        p = clean_path(raw)
        if not p.is_absolute():
            errors[key] = "Chemin complet attendu (ex. D:\\Photos)."
            continue
        p = p.resolve()
        if p == current.get(key):
            paths[key] = p
        elif p.parent == p:
            errors[key] = "Choisissez un dossier, pas un disque entier."
        elif p.exists() and not p.is_dir():
            errors[key] = "C'est un fichier, pas un dossier."
        elif not p.exists() and not _creatable(p):
            errors[key] = "Ce dossier ne peut pas être créé ici."
        elif _inside(p, home.resolve()) or _inside(home.resolve(), p):
            errors[key] = "Choisissez un dossier hors des fichiers internes de GalWin."
        else:
            paths[key] = p
    names = {
        "library": "la bibliothèque",
        "inbox": "la boîte d'arrivée",
        "atelier": "l'atelier",
        "archive": "l'archive",
    }
    kept = {key for key, p in paths.items() if p == current.get(key)}
    for key, p in paths.items():
        for other, q in paths.items():
            if key == other or not _inside(p, q) or {key, other} <= kept:
                continue
            wrong, right = (other, key) if key in kept else (key, other)  # l'erreur va au dossier qui change
            errors.setdefault(wrong, f"Doit être séparé de {names[right]}.")
    at = paths.get("atelier")
    if at is not None and "atelier" not in errors and "atelier" not in kept and at.is_dir():
        content = [c for c in at.iterdir()]
        if content and (current or not any((at / m).exists() for m in ATELIER_MARKS)):
            errors["atelier"] = "Ce dossier n'est pas vide : choisissez un dossier vide pour l'atelier."
    if values.get("archive_mode") not in ARCHIVE_MODES:
        errors["archive_mode"] = "Choisissez où garder l'archive."
    return errors


def _creatable(p: Path) -> bool:
    """Le premier parent existant est un dossier (le reste sera créé)."""
    for parent in p.parents:
        if parent.exists():
            return parent.is_dir()
    return False


def apply(cfg: Config, values: dict, home: Path, restart: Callable[[], None]) -> None:
    """Après `check` sans erreur : dossiers créés, moteur relancé avec eux (`restart`), puis `config.json` écrit
    (l'étape du serveur reste à faire). En cas d'échec, `cfg` et le moteur sont remis comme avant et l'erreur est
    relancée : rien n'est retenu d'un choix qui n'a pas marché, on peut le corriger et recommencer."""
    before = dataclasses.replace(cfg)
    try:
        for key in FOLDERS:
            p = clean_path(str(values[key])).resolve()
            p.mkdir(parents=True, exist_ok=True)
            setattr(cfg, key, str(p))
        cfg.archive_mode = values["archive_mode"]
        restart()
        cfg.save(home)
    except (Exception, SystemExit):
        for f in dataclasses.fields(cfg):
            setattr(cfg, f.name, getattr(before, f.name))
        try:
            restart()
        except (Exception, SystemExit) as e:  # l'erreur utile est la première ; le prochain essai le relancera
            print(f"Installation : moteur non relancé après l'échec ({type(e).__name__} : {e})", flush=True)
        raise


def finish(cfg: Config, home: Path) -> None:
    cfg.setup_done = True
    cfg.save(home)
