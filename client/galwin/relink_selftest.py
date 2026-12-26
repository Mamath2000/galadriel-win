"""Vérifie la reprise d'un PC délié puis relié (homelab#518), sans réseau ni Syncthing ; quelques secondes.

    python client/galwin/relink_selftest.py

Dossiers temporaires uniquement. Contrôle ce qui décide qu'un fichier du serveur est rangé dans sa corbeille : jamais un
fichier que le PC n'a pas connu, jamais sur un serveur inconnu, et la liaison refusée quand l'atelier du PC est
introuvable. L'archive revérifiée après un changement de serveur. Le tout avec de vrais Syncthing : `station_e2e.py`."""

from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path

import relink
from archive_sync import ArchiveSync, Remote, forget_server
from common import utf8_console
from config import Config
from station import Pairing, Refused

A = Pairing("AAAA", "galadriel.x.atelier", "atelier", ["dynamic"], "galadriel.x.library", "bibliothèque", "id-a")
B = Pairing("AAAA", "galadriel.x.atelier", "atelier", ["dynamic"], "galadriel.x.library", "bibliothèque", "id-b")


class FakeServer:
    """`GET files` et `POST aside`, comme `StationApi` les donne."""

    def __init__(self, atelier: dict, library: dict | None = None) -> None:
        self.atelier, self.library = atelier, library or {"files": {}, "folders": {}}
        self.aside: dict = {}
        self.changed: list[str] = []

    def get(self, path: str, timeout: float = 60) -> dict:
        assert path == "/api/sync/station/files"
        return {"atelier": self.atelier, "library": self.library}

    def post(self, path: str, body: dict) -> tuple[int, dict]:
        assert path == "/api/sync/station/aside"
        self.aside = body["atelier"]
        return 200, {"aside": len(self.aside), "changed": self.changed}


def refused(code: str, fn) -> None:
    try:
        fn()
    except Refused as e:
        assert e.code == code, e
        return
    raise AssertionError(f"refus attendu : {code}")


def decisions(tmp: Path) -> None:
    home, atelier, library = tmp / "home", tmp / "atelier", tmp / "bibliothèque"
    cfg = Config(atelier=str(atelier), library=str(library))
    library.mkdir(parents=True)
    now = time.time_ns()
    for rel in ("plan.json", "lot/garde.jpg", "lot/exportée.jpg", "lot/changée.jpg", "lot/garde.json"):
        (atelier / rel).parent.mkdir(parents=True, exist_ok=True)
        (atelier / rel).write_text("v1", encoding="utf-8")
        os.utime(atelier / rel, ns=(now, now))
    server = {rel: [2, now] for rel in relink.atelier_files(atelier)}
    before = relink.atelier_files(atelier)
    relink.write_json(relink.state_path(home) / "published.json", {"files": {"2001/a.jpg": [1, 1]}, "folders": {}})
    # « avant.jpg » : supprimée du PC juste avant de délier, le serveur ne l'a pas su
    relink.remember(home, cfg, A, before, ["lot/avant.jpg"])
    server["lot/avant.jpg"] = [777, 5]

    (atelier / "lot" / "exportée.jpg").unlink()
    (atelier / "lot" / "changée.jpg").write_text("v2 plus longue", encoding="utf-8")
    (atelier / "plan.json").write_text("v3", encoding="utf-8")
    os.utime(atelier / "plan.json", ns=(now + 10**11, now + 10**11))
    server["lot/téléphone.jpg"] = [9, now]
    server["lot/garde.jpg"] = [2, now + 10**9]  # date arrondie par l'autre système de fichiers

    other = FakeServer(dict(server))
    relink.resume(home, cfg, other, B)  # même Syncthing, autre instance : inconnue
    assert other.aside == {}, other.aside
    seen = relink.read_json(relink.state_path(home) / relink.RELINKED)
    assert seen["known"] == {} and seen["files"] == {}, seen
    print("OK serveur inconnu : rien n'y est rangé, rien n'est annoncé comme supprimé")

    (atelier / "plan.json").rename(atelier / "ailleurs")
    refused("atelier_missing", lambda: relink.resume(home, cfg, FakeServer(dict(server)), A))
    (atelier / "ailleurs").rename(atelier / "plan.json")
    absent = Config(atelier=str(tmp / "disque-absent"), library=str(library))
    refused("atelier_missing", lambda: relink.resume(home, absent, FakeServer(dict(server)), A))
    old = Pairing("AAAA", A.folder_id, "", ["dynamic"])
    refused("server_too_old", lambda: relink.resume(home, cfg, FakeServer(dict(server)), old))
    moving = FakeServer(dict(server))
    moving.changed = ["lot/exportée.jpg"]
    refused("files_changed", lambda: relink.resume(home, cfg, moving, A))
    print("OK refusé : atelier du PC introuvable ou vidé, serveur trop ancien, atelier du serveur en mouvement")

    same = FakeServer(dict(server))
    relink.resume(home, cfg, same, A)
    assert set(same.aside) == {"lot/exportée.jpg", "lot/changée.jpg", "lot/avant.jpg", "plan.json"}, same.aside
    seen = relink.read_json(relink.state_path(home) / relink.RELINKED)
    assert seen["known"] == {"2001/a.jpg": [1, 1]}, "publié sur ce serveur : gardé malgré les refus précédents"
    print("OK même serveur : seul ce que le PC connaissait et n'a plus, ou a changé, est rangé")

    # délié de nouveau sans que le serveur ait jamais répondu : Syncthing ne sait rien des suppressions
    (atelier / "lot" / "garde.jpg").unlink()
    relink.remember(home, cfg, A, relink.atelier_files(atelier), [])
    again = FakeServer({"lot/garde.jpg": [2, now], "lot/téléphone.jpg": [9, now]})
    relink.resume(home, cfg, again, A)
    assert set(again.aside) == {"lot/garde.jpg"}, again.aside
    print("OK délié sans que le serveur ait répondu entre-temps : la suppression est encore connue")


class FakeArchive(Remote):
    def __init__(self) -> None:
        self.files: dict[str, str] = {}

    def check(self, files: list[dict]) -> dict:
        return {"missing": [f["path"] for f in files if f["path"] not in self.files], "conflict": []}

    def put(self, rel: str, path: Path, sha: str) -> int:
        self.files[rel] = sha
        return 201


def archive(tmp: Path) -> None:
    root, home = tmp / "archive", tmp / "home2"
    (root / "lot").mkdir(parents=True)
    (root / "lot" / "é.jpg").write_bytes(b"original")
    state = home / "archive-sync.json"
    first, second = FakeArchive(), FakeArchive()

    def sync(remote: FakeArchive, key: str, mode: str = "both") -> ArchiveSync:
        return ArchiveSync(root, state, mode, remote, clock=lambda: time.time() + 60, server=lambda: key)

    one = sync(first, "a")
    assert one.pending() == 1
    assert one.sync_once().uploaded == ["lot/é.jpg"] and one.pending() == 0
    assert sync(second, "b").pending() == 1, "confirmé par un autre serveur : ne compte pas"
    rep = sync(second, "b", "remote").sync_once()
    assert rep.uploaded == ["lot/é.jpg"] and second.files, "envoyé au nouveau serveur avant d'être retiré du PC"
    (root / "lot").mkdir(exist_ok=True)
    (root / "lot" / "é.jpg").write_bytes(b"original")
    sync(second, "b").sync_once()
    forget_server(home)
    assert sync(second, "b").pending() == 1 and sync(second, "b").sync_once().already == ["lot/é.jpg"]
    # état d'avant homelab#518 : à plat, sans serveur
    raw = json.loads(state.read_text(encoding="utf-8"))["files"]
    state.write_text(json.dumps(raw), encoding="utf-8")
    assert sync(second, "b").sync_once().already == ["lot/é.jpg"]
    print("OK archive : revérifiée auprès de chaque serveur, jamais retirée du PC sur la foi d'un autre")


def main() -> int:
    utf8_console()
    with tempfile.TemporaryDirectory(prefix="galwin-relink-") as tmp:
        decisions(Path(tmp))
        archive(Path(tmp))
    print("\nReprise : OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
