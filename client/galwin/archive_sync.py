"""Copie de l'archive vers le serveur (homelab#507, G3) : originaux, RAW et JSON rangés dans
`archive/<lot>/<exécution>/` (un sous-dossier par exécution du plan : jamais deux fois le même nom).

Réglage `archive_mode` de `config.json` :

- `local`  : l'archive reste sur le PC, rien n'est envoyé (défaut) ;
- `both`   : chaque fichier est aussi envoyé au serveur, la copie du PC est gardée ;
- `remote` : chaque fichier est envoyé, puis retiré du PC **seulement** quand le serveur a confirmé le même contenu
  (taille et SHA-256) et que le fichier local n'a pas changé depuis.

L'envoi est **additif** : jamais d'écrasement ni de suppression côté serveur, donc aucune confirmation. Un fichier
déjà présent sous un contenu différent est signalé et laissé en place. Pas de file d'attente : la passe parcourt
l'archive, ignore ce que le serveur a déjà confirmé (`archive-sync.json`) et reprend où elle s'est arrêtée si le
serveur est injoignable.

Avec le moteur local, qui écrit dans la même archive : pas de passe pendant une exécution du plan (`busy`), aucun
fichier ni dossier modifié depuis moins de `MIN_AGE` secondes n'est lu ni retiré (le moteur, lui, recrée un dossier qui
aurait disparu entre-temps).

L'état ne vaut que pour un serveur (homelab#518) : relié à un autre, ou relié de nouveau, le PC fait tout revérifier,
et rien n'est retiré du PC avant que **ce** serveur ait confirmé.

Authentification : le **jeton du poste** (`station.py`), relu à chaque passe ; absent, illisible ou révoqué, la passe
attend sans rien retirer du PC, jusqu'au prochain appairage.

Contrat attendu du serveur (niveau `station` de `auth/policy.py` : jeton du poste) :

    POST /api/archive/check   {"files": [{"path": "lot/a.jpg", "size": 12, "sha256": "…"}]}
                              -> {"missing": ["lot/a.jpg"], "conflict": []}
    PUT  /api/archive/files?path=lot/a.jpg   en-tête X-Sha256, corps = le fichier
                              -> 201 créé, 200 déjà là (même contenu), 409 contenu différent, 422 empreinte fausse

Commande : `python archive_sync.py --home DOSSIER` (une passe)."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import threading
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from config import INSTANCE, Config, default_home
from station import Pairing, Revoked, StationApi, Unreachable, station_api

BATCH = 200
STATE_FILE = "archive-sync.json"
MIN_AGE = 30.0  # secondes : un fichier ou un dossier plus récent est peut-être en cours d'écriture par le moteur


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


class Remote:
    """Vérification et envoi des fichiers de l'archive, avec le jeton du poste."""

    def __init__(self, api: StationApi) -> None:
        self.api = api

    def check(self, files: list[dict]) -> dict:
        status, body = self.api.post("/api/archive/check", {"files": files})
        if status != 200:
            raise Unreachable(f"vérification refusée (HTTP {status})")
        return body

    def put(self, rel: str, path: Path, sha: str) -> int:
        size = path.stat().st_size
        url = self.api.base + "/api/archive/files?" + urllib.parse.urlencode({"path": rel})

        def make(headers: dict) -> urllib.request.Request:
            return urllib.request.Request(
                url,
                path.open("rb"),
                {
                    **headers,
                    "Content-Type": "application/octet-stream",
                    "Content-Length": str(size),
                    "X-Sha256": sha,
                },
                method="PUT",
            )

        status, _ = self.api.send(make)
        if status == 403:
            raise Unreachable(f"envoi refusé (HTTP {status})")
        return status


@dataclass
class Report:
    uploaded: list[str] = field(default_factory=list)
    already: list[str] = field(default_factory=list)  # déjà sur le serveur
    removed: list[str] = field(default_factory=list)  # retirés du PC (mode remote)
    warnings: list[str] = field(default_factory=list)
    pending: bool = False  # serveur injoignable : reste du travail


class ArchiveSync:
    """`remote` : le serveur, ou une fonction qui le rend à chaque passe (None : jeton absent ou illisible, la passe
    attend). `busy()` vrai : le moteur local exécute le plan, la passe est remise à plus tard."""

    def __init__(
        self,
        archive: Path,
        state_file: Path,
        mode: str,
        remote: Remote | Callable[[], Remote | None] | None,
        *,
        busy: Callable[[], bool] = lambda: False,
        clock: Callable[[], float] = time.time,
        server: Callable[[], str] = lambda: "",
    ) -> None:
        """`server()` : l'identité du serveur auquel se rapporte l'état (`Pairing.key`)."""
        if mode not in ("local", "remote", "both"):
            raise ValueError(f"archive_mode inconnu : {mode!r}")
        if mode != "local" and remote is None:
            raise ValueError("archive_mode demande un serveur (remote_url)")
        self.archive, self.state_file, self.mode = archive, state_file, mode
        self._remote = remote
        self.remote: Remote | None = None
        self.busy, self.clock, self.server = busy, clock, server
        self.passing = threading.Lock()  # une passe est en cours ; délier le PC attend qu'elle finisse
        self.known_server: str | None = None
        self.state = self._load()

    def _load(self) -> dict:
        try:
            raw = json.loads(self.state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}  # état perdu : tout est revérifié auprès du serveur, rien n'est perdu
        if not isinstance(raw, dict):
            return {}
        if isinstance(raw.get("files"), dict) and "server" in raw:
            self.known_server = raw["server"]
            return raw["files"]
        return raw  # état d'avant homelab#518, sans serveur : les empreintes servent, le reste est revérifié

    def _save(self) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_file.with_suffix(".tmp")
        data = {"server": self.known_server, "files": self.state}
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.state_file)

    def _settled(self, path: Path) -> bool:
        """Ni écrit ni déplacé depuis `MIN_AGE` secondes (le moteur peut être en train d'archiver)."""
        st = path.stat()
        return self.clock() - max(st.st_mtime, st.st_ctime) >= MIN_AGE

    def _same_server(self) -> None:
        """État d'un autre serveur : rien n'y est confirmé, tout est revérifié (les empreintes restent)."""
        server = self.server()
        if self.known_server != server:
            for entry in self.state.values():
                entry["remote"] = False
                entry.pop("conflict", None)
            self.known_server = server

    def close(self) -> None:
        """Plus aucune passe, même une déjà en attente : elle appliquerait l'ancien mode ou l'ancien dossier."""
        self.mode = "local"

    def pending(self) -> int:
        """Fichiers de l'archive que le serveur n'a pas encore confirmés, les plus récents compris ; ceux qu'il refuse
        parce qu'il a un autre contenu sous ce nom ne comptent pas : ils restent sur ce PC."""
        if self.mode == "local":
            return 0
        n = 0
        for rel, path in self._files(settled=False):
            entry = self.state.get(rel)
            try:
                st = path.stat()
            except OSError:
                continue
            same = entry and entry["size"] == st.st_size and entry["mtime_ns"] == st.st_mtime_ns
            if self.known_server != self.server() or not same or not (entry["remote"] or entry.get("conflict")):
                n += 1
        return n

    def conflicts(self) -> int:
        return sum(1 for e in list(self.state.values()) if e.get("conflict") and not e["remote"])

    def _files(self, settled: bool = True) -> list[tuple[str, Path]]:
        if not self.archive.is_dir():
            return []
        found = []
        for p in self.archive.rglob("*"):
            try:
                if p.is_file() and not p.name.startswith(".") and (not settled or self._settled(p)):
                    found.append((p.relative_to(self.archive).as_posix(), p))
            except OSError:  # déplacé pendant le parcours
                continue
        return sorted(found)

    def _entry(self, rel: str, path: Path) -> dict:
        """Taille, date et empreinte du fichier ; l'empreinte n'est recalculée que si le fichier a changé."""
        st = path.stat()
        known = self.state.get(rel)
        if known and known["size"] == st.st_size and known["mtime_ns"] == st.st_mtime_ns:
            return known
        entry = {
            "size": st.st_size,
            "mtime_ns": st.st_mtime_ns,
            "sha256": sha256_of(path),
            "remote": False,
        }
        self.state[rel] = entry
        return entry

    def sync_once(self) -> Report:
        with self.passing:
            return self._sync_once()

    def _sync_once(self) -> Report:
        rep = Report()
        if self.mode == "local":
            return rep
        self.remote = self._remote() if callable(self._remote) else self._remote
        if self.remote is None:
            rep.pending = True
            rep.warnings.append("jeton du poste absent ou illisible : l'archive attend (station.py pair)")
            return rep
        try:
            if self.busy():
                rep.pending = True
                return rep
        except Exception as e:  # noqa: BLE001 - moteur injoignable : prudence, pas de passe
            rep.pending = True
            rep.warnings.append(f"moteur local injoignable ({e}) : passe remise")
            return rep
        self._same_server()
        try:
            self._upload(rep)
            if self.mode == "remote":
                self._release(rep)
        except Revoked as e:
            rep.pending = True
            rep.warnings.append(str(e))
        except Unreachable as e:
            rep.pending = True
            rep.warnings.append(f"serveur injoignable : {e}")
        finally:
            self._save()
        return rep

    def _upload(self, rep: Report) -> None:
        assert self.remote is not None
        todo: list[tuple[str, Path, dict]] = []
        for rel, path in self._files():
            try:
                entry = self._entry(rel, path)
            except OSError as e:  # fichier ouvert ou déplacé pendant la passe : à la suivante
                rep.warnings.append(f"{rel} : illisible pour l'instant ({e})")
                continue
            if not entry["remote"]:
                todo.append((rel, path, entry))
        for i in range(0, len(todo), BATCH):
            chunk = todo[i : i + BATCH]
            wanted = [{"path": r, "size": e["size"], "sha256": e["sha256"]} for r, _, e in chunk]
            answer = self.remote.check(wanted)
            missing, conflict = (
                set(answer.get("missing", [])),
                set(answer.get("conflict", [])),
            )
            for rel, path, entry in chunk:
                if rel in conflict:
                    entry["conflict"] = True
                    rep.warnings.append(f"{rel} : le serveur a un autre contenu sous ce nom, laissé tel quel")
                elif rel not in missing:
                    entry["remote"] = True
                    rep.already.append(rel)
                else:
                    self._send(rel, path, entry, rep)
            self._save()

    def _send(self, rel: str, path: Path, entry: dict, rep: Report) -> None:
        assert self.remote is not None
        try:
            status = self.remote.put(rel, path, entry["sha256"])
        except OSError as e:
            rep.warnings.append(f"{rel} : envoi impossible ({e})")
            return
        if status in (200, 201):
            entry["remote"] = True
            rep.uploaded.append(rel)
        elif status == 409:
            entry["conflict"] = True
            rep.warnings.append(f"{rel} : le serveur a un autre contenu sous ce nom, laissé tel quel")
        else:
            rep.warnings.append(f"{rel} : refusé par le serveur (HTTP {status})")

    def _release(self, rep: Report) -> None:
        """Mode `remote` : retire du PC ce que le serveur a confirmé, si le fichier n'a pas changé depuis."""
        for rel, path in self._files():
            entry = self.state.get(rel)
            if not entry or not entry["remote"]:
                continue
            try:
                st = path.stat()
                if st.st_size != entry["size"] or st.st_mtime_ns != entry["mtime_ns"]:
                    entry["remote"] = False  # modifié depuis l'envoi : à revérifier
                    continue
                unlink_retry(path)
            except OSError as e:
                rep.warnings.append(f"{rel} : non retiré du PC ({e})")
                continue
            del self.state[rel]
            rep.removed.append(rel)
        for d in sorted((p for p in self.archive.rglob("*") if p.is_dir()), reverse=True):
            try:
                if self._settled(d):  # un dossier tout juste créé par le moteur va recevoir des fichiers
                    d.rmdir()  # seulement s'il est vide
            except OSError:
                pass


def unlink_retry(path: Path) -> None:
    """Windows : un fichier lu par un autre processus (antivirus, Syncthing) refuse de partir pendant un instant."""
    for pause in (0.05, 0.2, 0.5, 1.0):
        try:
            path.unlink()
            return
        except PermissionError:
            time.sleep(pause)
    path.unlink()


def build(home: Path, cfg: Config, archive: Path, busy: Callable[[], bool] = lambda: False) -> ArchiveSync | None:
    """`None` en mode `local`. Lève `SystemExit` si `remote_url` manque. Le jeton du poste est relu à chaque passe : un
    jeton absent ou illisible ne bloque pas GalWin, l'archive attend l'appairage."""
    if cfg.archive_mode == "local":
        return None
    if not cfg.remote_url:
        raise SystemExit("archive_mode demande `remote_url` dans config.json.")

    def remote() -> Remote | None:
        api = station_api(home, cfg)
        return Remote(api) if api is not None else None

    def server() -> str:
        p = Pairing.load(home)
        return p.key if p is not None else ""

    return ArchiveSync(archive, home / STATE_FILE, cfg.archive_mode, remote, busy=busy, server=server)


def forget_server(home: Path) -> None:
    """Le PC est délié : au retour, même sur ce serveur, chaque fichier sera revérifié."""
    path = home / STATE_FILE
    if path.is_file():
        sync = ArchiveSync(path.parent, path, "local", None)
        sync.known_server = None
        for entry in sync.state.values():
            entry["remote"] = False
        sync._save()


def local_archive(home: Path, cfg: Config) -> Path:
    """Le dossier d'archive choisi à l'installation, sinon celui des données de GalWin (ancienne config)."""
    return cfg.archive_path() or home / "data" / "instances" / INSTANCE / "archive"


def describe(rep: Report) -> str:
    parts = [f"{len(rep.uploaded)} envoyé(s)", f"{len(rep.already)} déjà présent(s)"]
    if rep.removed:
        parts.append(f"{len(rep.removed)} retiré(s) du PC")
    return ", ".join(parts)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--home", type=Path, default=default_home())
    a = ap.parse_args()
    home = a.home.resolve()
    cfg = Config.load(home)
    sync = build(home, cfg, local_archive(home, cfg))
    if sync is None:
        print("archive_mode = local : rien à envoyer.")
        return 0
    rep = sync.sync_once()
    print(describe(rep))
    for w in rep.warnings:
        print("!", w)
    return 1 if rep.pending else 0


if __name__ == "__main__":
    sys.exit(main())
