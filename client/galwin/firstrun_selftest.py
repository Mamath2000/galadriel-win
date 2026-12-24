"""Essai de l'installation au premier lancement (homelab#513), dans des dossiers temporaires, avec le vrai moteur.

python client/galwin/firstrun_selftest.py"""

from __future__ import annotations

import contextlib
import tempfile
import urllib.request
from pathlib import Path

import firstrun
from common import free_port
from config import Config
from launcher import Engine


def serves(engine: Engine) -> bool:
    with urllib.request.urlopen(engine.url + "api/health", timeout=5) as r:
        return r.status == 200


@contextlib.contextmanager
def first_launch():
    """GalWin jamais installé : le moteur tourne sans instance ; quatre dossiers à choisir."""
    with tempfile.TemporaryDirectory(prefix="galwin-install-") as tmp:
        root = Path(tmp).resolve()
        home = root / "home"
        (home / "data").mkdir(parents=True)
        cfg = Config.load(home)
        engine = Engine(home, cfg, root, free_port(18865))
        values = {k: str(root / "photos" / k) for k in firstrun.FOLDERS} | {"archive_mode": "remote"}
        try:
            engine.start()
            yield home, cfg, engine, values
        finally:
            engine.stop()


def failure(when: str) -> None:
    """`before` : le moteur échoue avant de créer l'instance ; `after` : une fois l'instance et le compte créés."""
    with first_launch() as (home, cfg, engine, values):
        calls = []

        def restart() -> None:
            calls.append(cfg.folders_chosen)
            if len(calls) > 1:
                engine.restart()
                return
            if when == "after":
                engine.restart()
            engine.stop()
            raise SystemExit("panne simulée")

        try:
            firstrun.apply(cfg, values, home, restart)
        except SystemExit as e:
            assert str(e) == "panne simulée", e
        else:
            raise AssertionError("l'échec du moteur n'est pas remonté")
        assert calls == [True, False], calls
        assert cfg == Config() and not Config.file(home).exists(), "un choix raté a été retenu"
        assert firstrun.step(cfg) == "folders" and serves(engine)

        fixed = {**values, "library": values["library"] + " bis", "archive_mode": "local"}
        assert firstrun.check(fixed, home) == {}
        firstrun.apply(cfg, fixed, home, engine.restart)
        saved = Config.load(home)
        assert (saved.library, saved.archive_mode) == (fixed["library"], "local"), saved
        assert firstrun.step(saved) == "server" and engine.password and serves(engine)
    print(f"OK échec du moteur ({when}) : rien de retenu, le second essai prend les choix corrigés")


def main() -> int:
    with first_launch() as (home, cfg, engine, values):
        for key in ("library", "inbox", "archive"):
            Path(values[key]).mkdir(parents=True)
            (Path(values[key]) / "a.jpg").write_bytes(b"x")
        assert firstrun.check(values, home) == {}
        firstrun.apply(cfg, values, home, engine.restart)
        assert firstrun.step(Config.load(home)) == "server" and engine.password and serves(engine)
        assert all((Path(values[k]) / "a.jpg").read_bytes() == b"x" for k in ("library", "inbox", "archive"))
        print("OK dossiers déjà remplis : acceptés, contenu intact")

    for when in ("before", "after"):
        failure(when)
    print("\nInstallation : OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
