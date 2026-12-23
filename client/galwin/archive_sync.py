"""Copie de l'archive vers le serveur (homelab#507, G3) : originaux, RAW et JSON rangés dans `archive/<lot>/`.

Réglage `archive_mode` de `config.json` :

- `local`  : l'archive reste sur le PC, rien n'est envoyé (défaut) ;
- `both`   : chaque fichier est aussi envoyé au serveur, la copie du PC est gardée ;
- `remote` : chaque fichier est envoyé, puis retiré du PC **seulement** quand le serveur a confirmé le même contenu
  (taille et SHA-256) et que le fichier local n'a pas changé depuis.

L'envoi est **additif** : jamais d'écrasement ni de suppression côté serveur, donc aucune confirmation. Un fichier
déjà présent sous un contenu différent est signalé et laissé en place. Pas de file d'attente : la passe parcourt
l'archive, ignore ce que le serveur a déjà confirmé (`archive-sync.json`) et reprend où elle s'est arrêtée si le
serveur est injoignable.

Contrat attendu du serveur (compte propriétaire, classé dans `auth/policy.py`) :

    POST /api/archive/check   {"files": [{"path": "lot/a.jpg", "size": 12, "sha256": "…"}]}
                              -> {"missing": ["lot/a.jpg"], "conflict": []}
    PUT  /api/archive/files?path=lot/a.jpg   en-tête X-Sha256, corps = le fichier
                              -> 201 créé, 200 déjà là (même contenu), 409 contenu différent, 422 empreinte fausse

Commande : `python archive_sync.py --home DOSSIER [--login] [--once]`."""

from __future__ import annotations

import argparse
import getpass
import hashlib
import http.cookiejar
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from config import INSTANCE, Config, default_home
from credentials import load as load_secret
from credentials import save as save_secret

BATCH = 200
SECRET_FILE = "remote.secret"
STATE_FILE = "archive-sync.json"


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


class Unreachable(Exception):
    """Serveur injoignable ou en erreur : la passe s'arrête, la suivante reprendra."""


class Remote:
    """Appels au serveur avec la session du propriétaire ; se reconnecte une fois si la session a expiré."""

    def __init__(self, base: str, user: str, password: str) -> None:
        self.base, self.user, self.password = base.rstrip("/"), user, password
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.logged = False

    def _call(self, req: urllib.request.Request) -> tuple[int, dict]:
        try:
            with self.opener.open(req, timeout=60) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            body = e.read()
            try:
                return e.code, json.loads(body or b"{}")
            except ValueError:
                return e.code, {}
        except (urllib.error.URLError, OSError) as e:
            raise Unreachable(str(e)) from None

    def login(self) -> None:
        payload = json.dumps({"username": self.user, "password": self.password}).encode("utf-8")
        req = urllib.request.Request(
            self.base + "/api/auth/login",
            payload,
            {"Content-Type": "application/json"},
            method="POST",
        )
        status, _ = self._call(req)
        if status != 200:
            raise Unreachable(f"connexion refusée (HTTP {status})")
        self.logged = True

    def request(self, make) -> tuple[int, dict]:
        """`make()` construit la requête (un corps fichier se relit à chaque essai)."""
        if not self.logged:
            self.login()
        status, body = self._call(make())
        if status == 401:
            self.login()
            status, body = self._call(make())
        return status, body

    def check(self, files: list[dict]) -> dict:
        def make():
            return urllib.request.Request(
                self.base + "/api/archive/check",
                json.dumps({"files": files}).encode("utf-8"),
                {"Content-Type": "application/json"},
                method="POST",
            )

        status, body = self.request(make)
        if status != 200:
            raise Unreachable(f"vérification refusée (HTTP {status})")
        return body

    def put(self, rel: str, path: Path, sha: str) -> int:
        size = path.stat().st_size

        def make():
            return urllib.request.Request(
                self.base + "/api/archive/files?" + urllib.parse.urlencode({"path": rel}),
                path.open("rb"),
                {
                    "Content-Type": "application/octet-stream",
                    "Content-Length": str(size),
                    "X-Sha256": sha,
                },
                method="PUT",
            )

        status, _ = self.request(make)
        if status >= 500 or status in (401, 403):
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
    def __init__(self, archive: Path, state_file: Path, mode: str, remote: Remote | None) -> None:
        if mode not in ("local", "remote", "both"):
            raise ValueError(f"archive_mode inconnu : {mode!r}")
        if mode != "local" and remote is None:
            raise ValueError("archive_mode demande un serveur (remote_url)")
        self.archive, self.state_file, self.mode, self.remote = (
            archive,
            state_file,
            mode,
            remote,
        )
        self.state = self._load()

    def _load(self) -> dict:
        try:
            raw = json.loads(self.state_file.read_text(encoding="utf-8"))
            return raw if isinstance(raw, dict) else {}
        except (OSError, ValueError):
            return {}  # état perdu : tout est revérifié auprès du serveur, rien n'est perdu

    def _save(self) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.state_file)

    def _files(self) -> list[tuple[str, Path]]:
        if not self.archive.is_dir():
            return []
        found = [(p.relative_to(self.archive).as_posix(), p) for p in self.archive.rglob("*") if p.is_file()]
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
        rep = Report()
        if self.mode == "local":
            return rep
        assert self.remote is not None
        try:
            self._upload(rep)
            if self.mode == "remote":
                self._release(rep)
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


def build(home: Path, cfg: Config, archive: Path) -> ArchiveSync | None:
    """`None` en mode `local`. Lève `SystemExit` si le réglage est incomplet."""
    if cfg.archive_mode == "local":
        return None
    if not cfg.remote_url or not cfg.remote_user:
        raise SystemExit("archive_mode demande `remote_url` et `remote_user` dans config.json.")
    password = load_secret(home / SECRET_FILE)
    if not password:
        raise SystemExit(f"Mot de passe du serveur absent : python client/galwin/archive_sync.py --home {home} --login")
    remote = Remote(cfg.remote_url, cfg.remote_user, password)
    return ArchiveSync(archive, home / STATE_FILE, cfg.archive_mode, remote)


def local_archive(home: Path) -> Path:
    return home / "data" / "instances" / INSTANCE / "archive"


def describe(rep: Report) -> str:
    parts = [f"{len(rep.uploaded)} envoyé(s)", f"{len(rep.already)} déjà présent(s)"]
    if rep.removed:
        parts.append(f"{len(rep.removed)} retiré(s) du PC")
    return ", ".join(parts)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--home", type=Path, default=default_home())
    ap.add_argument(
        "--login",
        action="store_true",
        help="enregistre (chiffré) le mot de passe du serveur",
    )
    ap.add_argument("--once", action="store_true", help="une passe puis sortie")
    a = ap.parse_args()
    home = a.home.resolve()
    cfg = Config.load(home)
    if a.login:
        if not cfg.remote_user:
            raise SystemExit("Renseigner `remote_user` dans config.json d'abord.")
        save_secret(
            home / SECRET_FILE,
            getpass.getpass(f"Mot de passe de « {cfg.remote_user} » sur le serveur : "),
        )
        print("Enregistré.")
        return 0
    sync = build(home, cfg, local_archive(home))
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
