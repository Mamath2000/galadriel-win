"""Essai de Paramètres › Dossiers (homelab#517) sans serveur, dans des dossiers temporaires, avec le vrai moteur.

    python client/galwin/folders_selftest.py

Avec un serveur (Syncthing, archive, publication) : `station_e2e.py --only dossiers`."""

from __future__ import annotations

import shutil
import tempfile
import time
from pathlib import Path

import firstrun
from common import free_port, utf8_console
from config import Config
from folders import Folders
from launcher import Engine, assemble


def jpeg(path: Path, shade: int) -> None:
    from PIL import Image  # celui du venv du moteur

    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 48), (shade, 120, 60)).save(path, "JPEG")


def scan(local) -> int:
    local.post("/api/library/scan")
    while local.get("/api/library/scan")["running"]:
        time.sleep(0.2)
    return local.get("/api/library/summary")["total"]


def content(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


class Case:
    """GalWin installé, sans serveur : deux photos en bibliothèque, un original en archive."""

    def __init__(self, tmp: Path) -> None:
        self.tmp, self.home = tmp, tmp / "home"
        (self.home / "data").mkdir(parents=True)
        self.first = {k: str(tmp / "photos" / k) for k in firstrun.FOLDERS}
        jpeg(tmp / "photos" / "library" / "1987" / "1987-07 - Été" / "a.jpg", 10)
        jpeg(tmp / "photos" / "library" / "1987" / "1987-07 - Été" / "b.jpg", 90)
        jpeg(tmp / "photos" / "archive" / "lot" / "run" / "a.jpg", 10)
        self.cfg = Config(**self.first, setup_done=True)
        self.cfg.save(self.home)
        self.engine = Engine(self.home, self.cfg, tmp, free_port(18965))
        self.engine.start()
        self.local, self.publisher, self.link, self.services = assemble(self.home, self.cfg, self.engine, None)
        parts = (self.engine, self.local, self.publisher, self.link, self.services)
        self.folders = Folders(self.home, self.cfg, *parts)
        assert scan(self.local) == 2

    def save(self, confirmed: bool = False, **values) -> dict:
        return self.folders.save({**self.folders.status(), **values}, confirmed)

    def refused(self, field: str, text: str, **values) -> None:
        """Refusé sous ce champ, et rien n'a changé."""
        before, pid = Config.load(self.home), self.engine.proc.pid
        out = self.save(**values)
        assert not out["ok"] and text in out["errors"].get(field, ""), out
        assert Config.load(self.home) == before == self.cfg and self.engine.proc.pid == pid, out


def archive_mode(c: Case) -> None:
    pid = c.engine.proc.pid
    assert c.save()["message"] == "Rien n'a changé."
    c.refused("archive_mode", "Reliez d'abord", archive_mode="remote")
    assert c.save(archive_mode="both")["ok"]
    assert Config.load(c.home).archive_mode == "both" and c.engine.proc.pid == pid, "sans relancer le moteur"
    print("OK mode d'archive : changé sans relance ; « Sur le serveur » refusé tant que le PC n'est pas relié")


def busy(c: Case) -> None:
    def blocked(text: str) -> None:
        out = c.save(archive_mode="local")
        assert not out["ok"] and text in out["message"] and c.cfg.archive_mode == "both", out

    c.publisher._set(running=True)
    blocked("publication")
    c.publisher._set(running=False)
    real, c.local.running = c.local.running, lambda: True
    blocked("export")
    c.local.running = real
    get, c.local.get = c.local.get, lambda path: {"running": path == "/api/library/scan"}
    blocked("scan")
    c.local.get = get
    with c.link.lock:
        blocked("liaison")
    assert c.publisher.hold(), "la publication n'est pas restée bloquée"
    c.publisher.release()
    print("OK refusé pendant une publication, un export, un scan, une liaison")


def library(c: Case) -> None:
    old, new = Path(c.first["library"]), c.tmp / "ailleurs" / "bibliothèque"
    c.refused("library", "2 fichiers", library=str(new))
    c.refused("library", "séparé", library=str(old.parent / "archive" / "dedans"))
    shutil.copytree(old, new)
    lost = new / "1987" / "1987-07 - Été" / "b.jpg"
    lost.write_bytes(b"autre chose")
    c.refused("library", "b.jpg", library=str(new))
    # déplacée au lieu d'être copiée, puis perdue : l'index s'en souvient
    lost.unlink()
    aside = shutil.move(old / "1987" / "1987-07 - Été" / "b.jpg", c.tmp / "b.jpg")
    c.refused("library", "b.jpg", library=str(new))
    shutil.move(aside, lost)
    before = content(old)
    out = c.save(library=str(new))
    assert out["ok"] and str(old) in out["message"], out
    assert Config.load(c.home).library == str(new) and scan(c.local) == 2
    assert content(old) == before, "l'ancien dossier ne doit pas être touché"
    print("OK bibliothèque : refusée s'il manque une photo, même connue de l'index seul ; sinon changée")


def archive(c: Case) -> None:
    new = c.tmp / "ailleurs" / "archive"
    c.refused("archive", "1 fichier", archive=str(new))
    shutil.copytree(c.first["archive"], new)
    assert c.save(archive=str(new))["ok"] and c.engine.archive_dir() == new
    print("OK archive : mêmes contrôles")


def atelier(c: Case) -> None:
    old, new = Path(c.first["atelier"]), c.tmp / "ailleurs" / "atelier"
    jpeg(old / "lot" / "x.jpg", 30)
    c.refused("atelier", "1 lot en cours", atelier=str(new))
    shutil.rmtree(old / "lot")
    (old / "plan.json").write_text('{"groups": []}', encoding="utf-8")
    (old / ".personnes").mkdir(exist_ok=True)
    (old / ".personnes" / "copie.db").write_bytes(b"p" * 100)
    new.mkdir(parents=True)
    (new / "plan.json").write_text("{}", encoding="utf-8")
    c.refused("atelier", "pas vide", atelier=str(new))
    (new / "plan.json").unlink()

    # le moteur ne démarre pas avec le nouveau dossier : tout revient
    start, tries = c.engine.start, []

    def fails_once() -> None:
        tries.append(c.cfg.atelier)
        if len(tries) == 1:
            raise SystemExit("panne simulée")
        start()

    c.engine.start = fails_once
    before = Config.load(c.home)
    out = c.save(atelier=str(new), archive_mode="local")
    assert not out["ok"] and "panne simulée" in out["message"], out
    assert tries == [str(new), str(old)] and Config.load(c.home) == before == c.cfg
    assert not content(new), "le nouveau dossier doit rester vide, pour recommencer"
    assert c.local.get("/api/library/summary")["total"] == 2 and c.engine.alive()
    c.engine.start = start
    print("OK échec : anciens réglages repris, moteur relancé, raison rendue, nouvel atelier laissé vide")

    kept = content(old)
    out = c.save(atelier=str(new))
    assert out["ok"], out
    assert (new / ".personnes" / "copie.db").read_bytes() == kept[".personnes/copie.db"] and (
        new / "plan.json"
    ).is_file()
    assert content(old) == kept and Config.load(c.home).atelier == str(new)
    print("OK atelier : refusé avec un lot en cours ou vers un dossier rempli ; plan et personnes recopiés")


def inbox(c: Case) -> None:
    jpeg(Path(c.first["inbox"]) / "Scans" / "oubliée.jpg", 50)
    new = str(c.tmp / "ailleurs" / "arrivée")
    out = c.save(inbox=new)
    assert not out["ok"] and "1 fichier" in out["confirm"][0] and c.cfg.inbox == c.first["inbox"], out
    assert c.save(confirmed=True, inbox=new)["ok"] and Config.load(c.home).inbox == new
    print("OK boîte d'arrivée : ce qui reste dans l'ancienne est annoncé, puis confirmé")


def main() -> int:
    utf8_console()
    with tempfile.TemporaryDirectory(prefix="galwin-dossiers-", ignore_cleanup_errors=True) as tmp:
        c = Case(Path(tmp).resolve())
        try:
            for step in (archive_mode, busy, library, archive, atelier, inbox):
                step(c)
        finally:
            c.engine.stop()
    print("\nDossiers : OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
