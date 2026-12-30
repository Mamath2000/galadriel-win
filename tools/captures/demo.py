"""Galadriel de démonstration pour les captures : le vrai moteur de GalWin, le vrai site et la vraie console, dans un
dossier temporaire, avec une famille et des photos fictives (`scenes.py`).

Seuls sont remplacés les moteurs de visages et d'empreintes : ils répondent d'après ce qui a été dessiné, sans modèle à
télécharger. Aucun chemin de la machine n'est utilisé, ni la bibliothèque réelle.
"""

# ruff: noqa: E501
from __future__ import annotations

import http.cookiejar
import json
import os
import random
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import namedtuple
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import uvicorn
from PIL import Image
from scenes import PEOPLE, Shot, photo, scan

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("OPENCV_LOG_LEVEL", "ERROR")
os.environ.setdefault("GALADRIEL_STATIC", str(ROOT / "frontend" / "dist"))
os.environ.setdefault("GALADRIEL_CONSOLE_STATIC", str(ROOT / "frontend" / "dist-console"))
os.environ["PATH"] = str(ROOT / "tools" / "exiftool") + os.pathsep + os.environ["PATH"]  # celui de GalWin, sous Windows
for name in [n for n in os.environ if n.startswith("GALADRIEL_") and not n.endswith("STATIC")]:
    del os.environ[name]  # réglages de ce poste : ils pourraient désigner de vrais dossiers

from app.auth.passwords import hash_password  # noqa: E402
from app.config import Settings  # noqa: E402
from app.console.app import create_app as create_console  # noqa: E402
from app.db import core as c  # noqa: E402
from app.db.models import Photo  # noqa: E402
from app.duplicates import engine as prints  # noqa: E402
from app.mail.config import MailSettings  # noqa: E402
from app.main import create_app  # noqa: E402
from app.people import engine as faces  # noqa: E402
from app.registry import Registry, open_core  # noqa: E402
from app.sync.syncthing import SyncthingSettings  # noqa: E402
from sqlalchemy import select  # noqa: E402

PASSWORD = "demonstration-galadriel"
PC, SITE = "galwin", "martin"  # instances : le moteur local de GalWin, la photothèque du serveur
NAMED = ("Jeanne", "Henri", "Claire", "Paul")  # personnes déjà identifiées ; les autres restent à rattacher


@dataclass
class Event:
    """Un dossier de la bibliothèque : `<année>/<date> - <nom>`."""

    date: str
    label: str
    scenes: str
    who: list[list[str]]
    look: str = "modern"
    place: str | None = None
    gps: tuple[float, float] | None = None
    tags: tuple[str, ...] = ()

    @property
    def folder(self) -> str:
        return f"{self.date[:4]}/{self.date} - {self.label}"


J, H, C, P, L, N = PEOPLE
EVENTS = [
    Event("1958-06-14", "Mariage de Jeanne et Henri", "village garden village garden", [[J, H], [J], [J, H], [H]], "bw", "Dinan", (48.454, -2.048), ("Mariage",)),
    Event("1964-08-xx", "Vacances en Bretagne", "sea sea sea sea sea", [[J, H], [], [J], [], [H]], "faded", "Perros-Guirec", (48.814, -3.443), ("Vacances", "Mer")),
    Event("1967-12-24", "Noël chez Mamie", "christmas christmas christmas", [[J, C], [H, C], [C]], "faded", "Dinan", (48.454, -2.048), ("Noël",)),
    Event("1972-02-xx", "Neige à Chamonix", "snow snow snow snow", [[C, P], [], [H], [P]], "faded", "Chamonix", (45.923, 6.869), ("Vacances", "Montagne")),
    Event("1977-04-xx", "Le jardin de Mamie", "garden garden garden garden", [[J], [C, P], [], [J, C]], "warm", "Dinan", (48.454, -2.048), ("Jardin",)),
    Event("1977-07-xx", "Camping en Ardèche", "camp lake camp mountain camp lake", [[H, J], [], [C, P], [], [P], [J]], "faded", "Vallon-Pont-d'Arc", (44.407, 4.394), ("Vacances", "Camping")),
    Event("1977-12-24", "Noël en famille", "christmas christmas christmas christmas", [[C, P], [J, H], [J, C, P], [P]], "warm", "Dinan", (48.454, -2.048), ("Noël",)),
    Event("1983-05-21", "Anniversaire de Paul", "party party garden", [[P, C, H], [J, P], [P]], "warm", "Rennes", (48.111, -1.68), ("Anniversaire",)),
    Event("1986-08-xx", "Venise", "canal canal canal canal", [[C], [], [C, P], []], "warm", "Venise", (45.437, 12.335), ("Vacances", "Voyage")),
    Event("1991-07-14", "Fête au village", "village village village", [[C, P, N], [N], [J, H]], "warm", "Dinan", (48.454, -2.048), ("Fête",)),
    Event("1998-08-xx", "Corse", "sea sea mountain sea", [[N], [], [], [C, N]], "warm", "Calvi", (42.567, 8.757), ("Vacances", "Mer")),
    Event("2004-10-xx", "Marrakech", "desert desert desert desert", [[], [P, N], [], [C]], "modern", "Marrakech", (31.63, -7.99), ("Voyage",)),
    Event("2012-02-xx", "Ski en famille", "snow snow snow", [[L], [L, N], []], "modern", "Les Gets", (46.159, 6.67), ("Vacances", "Montagne")),
    Event("2019-08-10", "Anniversaire de Jeanne", "party party party garden", [[J, L, N], [J], [C, J, P], [L]], "modern", "Dinan", (48.454, -2.048), ("Anniversaire",)),
    Event("2024-06-xx", "Lac d'Annecy", "lake mountain lake mountain lake", [[], [L, N], [L], [], [N]], "modern", "Annecy", (45.863, 6.167), ("Vacances", "Montagne")),
]  # fmt: skip
UNSORTED = "À trier/Boîte de Mamie"  # sans date : écran À dater
# Seconde version de photos déjà rangées : (dossier, rang) -> écran Doublons
TWINS = [("1977-07-xx", 0), ("1964-08-xx", 1), ("1986-08-xx", 2)]

shown: dict[str, list] = {}  # nom de fichier -> visages dessinés
looks_like: dict[str, tuple[int, float]] = {}  # nom de fichier -> dessin d'origine, écart d'empreinte


def _unit(v: np.ndarray) -> np.ndarray:
    return (v / np.linalg.norm(v)).astype(np.float32)


class Faces:
    """Rend les visages dessinés. L'empreinte d'une personne : sa direction, et un écart propre à la photo."""

    def __init__(self, _models):
        pass

    def faces(self, path: Path, rotate: int = 0) -> list[faces.Found]:
        img, out = None, []
        for i, (who, box) in enumerate(shown.get(path.name, ())):
            img = faces._load(path) if img is None else img
            noise = np.random.default_rng([len(path.name), i, *path.name.encode()]).normal(size=128)
            noise[: len(PEOPLE)] = 0
            v = 0.55 * _unit(noise)
            v[list(PEOPLE).index(who)] = 1
            out.append(faces.Found(box, 0.95, _unit(v), faces.crop(img, box)))
        return out


class Prints:
    def __init__(self, _models):
        pass

    def vector(self, path: Path) -> np.ndarray | None:
        if path.name not in looks_like:
            return None
        seed, gap = looks_like[path.name]
        v = _unit(np.random.default_rng(seed).normal(size=512))
        return _unit(v + gap * _unit(np.random.default_rng(seed + 10_000).normal(size=512)))


class Client:
    """Un navigateur minimal : JSON et cookie de session."""

    def __init__(self, base: str):
        self.base = base
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def __call__(self, method: str, path: str, body: object | None = None):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data, {"Content-Type": "application/json"}, method=method)
        try:
            with self.opener.open(req, timeout=60) as r:
                return json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"{method} {path} : {e.code} {e.read().decode(errors='replace')[:500]}") from None

    def login(self, username: str) -> Client:
        self("POST", "/api/auth/login", {"username": username, "password": PASSWORD})
        return self


def wait(what: str, done, timeout: float = 60) -> None:
    end = time.monotonic() + timeout
    while not done():
        if time.monotonic() > end:
            raise RuntimeError(f"trop long : {what}")
        time.sleep(0.1)


def _exif(when: datetime, model: str) -> Image.Exif:
    exif = Image.Exif()
    exif[0x010F], exif[0x0110] = "Samsung", model
    exif.get_ifd(0x8769)[0x9003] = when.strftime("%Y:%m:%d %H:%M:%S")
    return exif


class Demo:
    """`with Demo(dossier) as demo` : tout est prêt à photographier. Adresses dans `galwin`, `site`, `console`."""

    def __init__(self, root: Path):
        self.root = root
        self.servers: list[tuple[uvicorn.Server, threading.Thread]] = []
        self.hubs: list = []
        self.console_core = None
        self.rnd = random.Random(383)
        self.ids: dict[str, str] = {}  # repères pour les captures : lots, groupes, dossiers, photos

    def __enter__(self) -> Demo:
        faces.load, prints.load = Faces, Prints
        # l'espace libre est à l'écran (État, console) : pas celui de cette machine
        usage = namedtuple("usage", "total used free")(2 * 10**12, 8 * 10**11, 12 * 10**11)
        shutil.disk_usage = lambda _path: usage
        try:
            self._galwin()
            self._site()
            self._console()
            self._changes()
            self._atelier()
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def close(self) -> None:
        for server, _ in self.servers:
            server.should_exit = True
        for _, thread in self.servers:
            thread.join(10)
        for hub in self.hubs:
            hub.dispose()
            hub.core.dispose()
            hub.geo.dispose()
        if self.console_core:
            self.console_core.dispose()

    def _serve(self, app) -> str:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        # sans `lifespan` : la console n'envoie aucun e-mail et n'appelle pas Syncthing
        server = uvicorn.Server(uvicorn.Config(app, "127.0.0.1", port, log_level="error", lifespan="off"))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        self.servers.append((server, thread))
        wait("démarrage", lambda: server.started)
        return f"http://127.0.0.1:{port}"

    # --- photos ---

    def _library(self, library: Path) -> None:
        jobs, args = [], []

        def add(rel: str, shot: Shot, tags: list[str], gap: float = 0.0) -> None:
            path = library / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            jobs.append((path, shot))
            looks_like[path.name] = (shot.seed, gap)
            args.extend([*tags, "-overwrite_original", str(path), "-execute"])

        shots = {}
        for n, e in enumerate(EVENTS):
            year, month, day = (p if p != "xx" else None for p in e.date.split("-"))
            known = ":".join(p for p in (year, month, day) if p)
            full = f"{year}:{month or '01'}:{day or '01'} 12:00:00"
            for i, (scene, who) in enumerate(zip(e.scenes.split(), e.who, strict=True)):
                shot = shots[e.date, i] = Shot(scene, 100 * n + i, who, e.look)
                tags = [
                    f"-XMP-photoshop:DateCreated={known}",
                    f"-EXIF:DateTimeOriginal={full}",
                    f"-EXIF:CreateDate={full}",
                ]
                if e.place and e.gps:
                    lat, lon = (v + self.rnd.uniform(-0.02, 0.02) for v in e.gps)
                    tags += [f"-XMP-iptcCore:Location={e.place}", f"-GPSLatitude*={lat}", f"-GPSLongitude*={lon}"]
                    tags += [f"-XMP-lr:HierarchicalSubject=Lieux|{e.place}", f"-XMP-dc:Subject={e.place}"]
                for t in e.tags:
                    tags += [f"-XMP-lr:HierarchicalSubject={t}", f"-XMP-dc:Subject={t}"]
                if i == 0:
                    tags.append(f"-XMP-dc:Description={e.label}")
                add(f"{e.folder}/{e.date} - {e.label} - {i + 1:03d}.jpg", shot, tags)
        for i in range(6):
            shot = Shot(
                ("garden", "sea", "village", "christmas", "camp", "party")[i],
                5000 + i,
                [[J], [], [H], [C], [], [L]][i],
                "bw" if i % 2 else "faded",
            )
            add(f"{UNSORTED}/scan-{i + 1:03d}.jpg", shot, [])
        for i, key in enumerate(TWINS):
            add(f"{UNSORTED}/scan-{i + 7:03d}.jpg", replace(shots[key], look="bw"), [], 0.25 + 0.2 * i)
        self._draw(jobs)
        argfile = self.root / "exiftool.args"
        argfile.write_text("\n".join(args), encoding="utf-8")
        cmd = ["exiftool", "-@", str(argfile), "-common_args", "-q", "-charset", "filename=utf8"]
        subprocess.run(cmd, check=True, stdin=subprocess.DEVNULL)

    @staticmethod
    def _draw(jobs: list, tilt: bool = False, exif: list | None = None) -> None:
        def one(job) -> None:
            i, (path, shot) = job
            img, found = scan(shot, (3.5, -4, 2, -2.5)[i % 4]) if tilt else photo(shot)
            shown[path.name] = found
            img.save(path, "JPEG", quality=88, **({"exif": exif[i]} if exif else {}))

        with ThreadPoolExecutor(min(8, max(1, (os.cpu_count() or 1) // 2))) as pool:
            list(pool.map(one, enumerate(jobs)))

    def _photos(self, instance) -> dict[str, str]:
        """Identifiant public de chaque photo, par nom de fichier."""
        with instance.db.session() as s:
            return {rel.rsplit("/", 1)[1]: uid for uid, rel in s.execute(select(Photo.uid, Photo.rel_path))}

    def _scan(self, api: Client) -> None:
        api("POST", "/api/library/scan")
        wait("scan", lambda: not api("GET", "/api/library/scan")["running"])

    # --- GalWin : le moteur local, seul à modifier ---

    def _galwin(self) -> None:
        settings = Settings(data=self.root / "pc", role="editor", cookie_secure=False)
        self._instance(settings, PC, "Famille Martin", [("proprietaire", "Claire Martin", "owner", None)])
        paths = Registry(self.core, settings.roots).paths(PC)
        self.core.dispose()
        self._library(paths.library)
        app = create_app(settings)
        self.hubs.append(app.state.hub)
        self.pc = app.state.hub.get(PC).instance
        self.pc.inbox.stable_seconds = 0
        self.galwin = self._serve(app)
        self.api = api = Client(self.galwin).login("proprietaire")
        self._scan(api)
        self.pc.duplicates.wait()
        people = self.pc.people
        api("POST", "/api/people/analyze", {"uids": list(self._photos(self.pc).values())})
        people.wait()
        with people.store.tx() as db:
            who = {
                r["id"]: list(PEOPLE)[int(np.frombuffer(r["vector"], np.float32)[: len(PEOPLE)].argmax())]
                for r in db.execute("SELECT id, vector FROM face")
            }
        for group in api("GET", "/api/people/groups"):
            name = who[group["faces"][0]["id"]]
            if name in NAMED:
                api("POST", "/api/people/actions", {"kind": "attach", "groups": [group["id"]], "name": name})
                people.wait()
        api("POST", "/api/library/publish/prepare")
        api("POST", "/api/library/publish/done")

    def _instance(self, settings: Settings, instance: str, name: str, users: list[tuple]) -> None:
        """Une instance et ses comptes, dans la base commune (`self.core`, laissée ouverte)."""
        self.core = open_core(settings)
        Registry(self.core, settings.roots).create(instance, name)
        now = datetime.now(UTC).replace(tzinfo=None)
        with self.core.session() as s:
            for i, (username, full, profile, email) in enumerate(users):
                seen = None if profile == "invited" else now - timedelta(hours=5 + 31 * i)
                role = c.UserProfile("reader" if profile == "invited" else profile)
                password = hash_password(PASSWORD) if seen else None
                s.add(
                    c.User(
                        username=username,
                        name=full,
                        instance_id=instance,
                        profile=role,
                        email=email,
                        password_hash=password,
                        must_change_password=False,
                        last_login_at=seen,
                    )
                )

    # --- le site : la bibliothèque publiée, et ses partages ---

    def _site(self) -> None:
        self.settings = Settings(data=self.root / "serveur", cookie_secure=False, totp_key="ab" * 32)
        self._instance(self.settings, SITE, "Famille Martin", [
            ("claire", "Claire Martin", "owner", "claire@example.org"),
            ("paul", "Paul Martin", "operator", "paul@example.org"),
            ("jeanne", "Jeanne Martin", "reader", "jeanne@example.org"),
            ("lucie", "Lucie Martin", "invited", "lucie@example.org"),
        ])  # fmt: skip
        paths = Registry(self.core, self.settings.roots).paths(SITE)
        shutil.copytree(
            self.pc.paths.library, paths.library, dirs_exist_ok=True, ignore=shutil.ignore_patterns(".galadriel")
        )
        self.core.dispose()
        app = create_app(self.settings)
        self.hubs.append(app.state.hub)
        self.site = self._serve(app)
        owner = Client(self.site).login("claire")
        self._scan(owner)
        choices = owner("GET", "/api/shares/choices")
        folders = {f["rel_path"].rsplit(" - ", 1)[-1]: f["id"] for f in choices["folders"]}
        soon = (datetime.now() + timedelta(days=60)).strftime("%Y-%m-%d")

        def share(name: str, labels: list[str], **more) -> dict:
            return owner("POST", "/api/shares", {"name": name, "folders": [folders[x] for x in labels], **more})

        with app.state.core.session() as s:
            users = {u.username: u.id for u in s.scalars(select(c.User))}
        made = share(
            "Vacances en famille",
            ["Vacances en Bretagne", "Camping en Ardèche", "Corse", "Lac d'Annecy"],
            description="Toutes nos vacances, pour les cousins.",
            allow_download=True,
            secret={},
            expires_on=soon,
        )
        share(
            "Anniversaire de Jeanne",
            ["Anniversaire de Jeanne"],
            users=[users["jeanne"], users["paul"]],
            show_people=True,
        )
        share("Noëls d'autrefois", ["Noël chez Mamie", "Noël en famille"], users=[users["jeanne"]], hide_gps=True)
        self.ids["token"] = made["link_token"]
        self.ids["share"] = made["id"]
        Client(self.site)("POST", "/api/shared/open", {"token": made["link_token"]})
        camping = next(f for f in owner("GET", "/api/library/folders") if f["name"].endswith("Camping en Ardèche"))
        self.ids["site-folder"] = str(camping["id"])

    # --- la console : trois photothèques, des e-mails et des téléphones ---

    def _console(self) -> None:
        core = open_core(self.settings)
        registry = Registry(core, self.settings.roots)
        registry.create("cousins", "Les cousins Morel")
        registry.create("randonnee", "Club de randonnée")
        now = datetime.now(UTC).replace(tzinfo=None)
        server_id = "-".join("DEMO234" for _ in range(8))
        with core.session() as s:
            s.add(
                c.User(
                    username="nora",
                    name="Nora Morel",
                    instance_id="cousins",
                    profile=c.UserProfile("owner"),
                    email="nora@example.org",
                    password_hash=hash_password(PASSWORD),
                    last_login_at=now - timedelta(days=2),
                )
            )
            s.add(
                c.User(
                    username="henri",
                    name="Henri Petit",
                    instance_id="randonnee",
                    profile=c.UserProfile("owner"),
                    email="henri@example.org",
                )
            )
            s.flush()
            users = {u.username: u.id for u in s.scalars(select(c.User))}
            s.merge(c.MailState(id=1, enabled=True, updated_at=now))
            s.merge(c.ServerSettings(id=1, public_url="https://photos.example.org", max_scans=1, updated_at=now))
            s.merge(
                c.SyncState(
                    id=1,
                    configured=True,
                    server_device_id=server_id,
                    version="v2.0.13",
                    checked_at=now - timedelta(minutes=2),
                )
            )
            mails = [
                ("invite", "lucie", SITE, "sent", 3),
                ("share", "jeanne", SITE, "sent", 26),
                ("invite", "henri", "randonnee", "pending", 1),
                ("sync_device", "claire", SITE, "sent", 50),
                ("reset", "nora", "cousins", "sent", 75),
                ("new_login", "paul", SITE, "sent", 98),
            ]
            for kind, user, instance, status, hours in sorted(mails, key=lambda m: -m[4]):
                at, done = now - timedelta(hours=hours), status == "sent"
                s.add(
                    c.Mail(
                        kind=kind,
                        status=c.MailStatus(status),
                        created_at=at,
                        next_at=at,
                        sent_at=at + timedelta(seconds=9) if done else None,
                        attempts=int(done),
                        user_id=users[user],
                        recipient=f"{user}@example.org",
                        instance_id=instance,
                        params={},
                    )
                )
            for instance, owner, phone, dirs in (
                (SITE, "claire", "Téléphone de Claire", ("Appareil photo", "Scans")),
                ("cousins", "nora", "Téléphone de Nora", ("Appareil photo",)),
            ):
                device = "-".join(owner.upper().ljust(7, "X")[:7] for _ in range(8))
                s.add(
                    c.SyncInstance(
                        instance_id=instance, enabled=True, updated_at=now, applied_at=now - timedelta(minutes=2)
                    )
                )
                s.add(
                    c.SyncDevice(
                        device_id=device,
                        instance_id=instance,
                        user_id=users[owner],
                        name=phone,
                        added_at=now - timedelta(days=40),
                    )
                )
                s.flush()
                for d in dirs:
                    s.add(
                        c.SyncFolder(
                            instance_id=instance,
                            user_id=users[owner],
                            device_id=device,
                            label=d,
                            dirname=f"{owner} - {d}",
                            created_at=now,
                            remote_id=f"{owner}-{d}",
                        )
                    )
        core.dispose()
        mail = MailSettings(
            host="smtp.example.org", user="galadriel@example.org", password=PASSWORD, sender="galadriel@example.org"
        )
        app = create_console(self.settings, mail, SyncthingSettings("http://galadriel-syncthing:8384", "demo"))
        self.console_core = app.state.core
        self.console = self._serve(app)
        manager = {"username": "gestionnaire", "name": "Gestionnaire", "password": PASSWORD}
        Client(self.console)("POST", "/api/auth/setup", manager)

    # --- des modifications depuis la publication : historique, corbeille, Publier ---

    def _changes(self) -> None:
        api, uid = self.api, self._photos(self.pc)
        folders = {f["name"]: f["id"] for f in api("GET", "/api/library/folders")}

        def of(date: str) -> list[str]:
            return [u for name, u in sorted(uid.items()) if name.startswith(date)]

        for u in (of("1958")[0], of("1977-07")[2], of("2019")[0], of("2024")[1]):
            api("PUT", f"/api/library/photos/{u}/favorite", {"favorite": True})
        api(
            "POST",
            "/api/library/tags/apply",
            {"uids": of("1977-07")[:4], "add": [{"name": "Rivière", "category": "theme"}]},
        )
        api(
            "PATCH",
            f"/api/library/photos/{of('1983')[1]}",
            {"description": "Paul souffle ses bougies", "date": "1983-05-21"},
        )
        api("POST", "/api/library/ops", {"kind": "delete_photos", "uids": [of("2004")[2]]})
        api("POST", "/api/library/ops", {"kind": "delete_photos", "uids": of("1998")[1:3]})
        api("POST", "/api/library/edit", {"uids": [uid["scan-002.jpg"]], "date": "1965-08", "place": "Perros-Guirec"})
        rename = {
            "kind": "rename_folder",
            "folder": folders["1986-08-xx - Venise"],
            "name": "1986-08-xx - Voyage à Venise",
        }
        api("POST", "/api/library/ops", rename)
        self.pc.people.wait()
        uid = self._photos(self.pc)
        self.ids |= {
            "folder": str(folders["1977-07-xx - Camping en Ardèche"]),
            "photo": next(u for n, u in uid.items() if n.startswith("1977-12-24") and n.endswith("003.jpg")),
            "photo-folder": str(folders["1977-12-24 - Noël en famille"]),
            "person": str(next(p["id"] for p in api("GET", "/api/people")["people"] if p["name"] == "Claire")),
        }

    # --- l'atelier : un lot à trier, un à retoucher, des groupes prêts à exporter ---

    def _drop(self, folder: str, shots: list[Shot], start: datetime, tilt: bool, stem: str) -> None:
        jobs, exif = [], []
        for i, shot in enumerate(shots):
            path = self.pc.paths.inbox / folder / f"{stem}{i + 1:03d}.jpg"
            path.parent.mkdir(parents=True, exist_ok=True)
            jobs.append((path, shot))
            looks_like[path.name] = (shot.seed, 0.2)
            exif.append(_exif(start + timedelta(minutes=7 * i), "Galaxy S25"))
        self._draw(jobs, tilt, exif)

    def _atelier(self) -> None:
        api, now = self.api, datetime.now().replace(hour=15, minute=0, second=0, microsecond=0)
        trip = [("mountain", []), ("mountain", [L]), ("lake", []), ("lake", [L, N]), ("mountain", [N]), ("lake", []),
                ("village", [L]), ("village", []), ("village", [C, P]), ("garden", [L, N]), ("garden", []), ("garden", [J])]  # fmt: skip
        album = [
            ("camp", [J, H]),
            ("sea", [J]),
            ("sea", []),
            ("garden", [C]),
            ("village", [H, J]),
            ("christmas", [C, P]),
        ]
        older = [("party", [L]), ("party", [N, L]), ("party", [P, L]), ("sea", [N]), ("sea", []), ("sea", [L, N])]
        self._drop(
            "Appareil photo",
            [Shot(s, 7000 + i, w) for i, (s, w) in enumerate(trip)],
            now - timedelta(days=130),
            False,
            "IMG_08",
        )
        self._drop(
            "Album de Mamie",
            [Shot(s, 7100 + i, w, "faded") for i, (s, w) in enumerate(album)],
            now - timedelta(days=3),
            True,
            "tirage-",
        )
        self._drop(
            "Ancien téléphone",
            [Shot(s, 7200 + i, w) for i, (s, w) in enumerate(older)],
            now - timedelta(days=900),
            False,
            "DSC_",
        )
        # le premier tirage est déjà dans la bibliothèque : l'atelier prévient
        looks_like["tirage-001.jpg"] = (looks_like["1977-07-xx - Camping en Ardèche - 001.jpg"][0], 0.3)
        api("POST", "/api/atelier/inbox/analyze")
        wait("analyse", lambda: not any(j["running"] for j in api("GET", "/api/atelier/jobs")["jobs"]))
        lots = {lot["name"].split(" - ")[-1]: lot["id"] for lot in api("GET", "/api/atelier/lots")["lots"]}

        def photos(lot: str) -> list[str]:
            return [p["id"] for p in api("GET", f"/api/atelier/lots/{lots[lot]}")["photos"]]

        def groups(lot: str) -> list[dict]:
            return api("GET", f"/api/atelier/lots/{lots[lot]}")["groups"]

        phone = {"exif": "keep"}
        ids = photos("Appareil photo")
        api("POST", "/api/atelier/groups", {"label": "Fête du village", "photos": ids[6:9]})
        api("POST", "/api/atelier/groups", {"label": "Pique-nique au jardin", "photos": ids[9:12]})
        ids = photos("Ancien téléphone")
        api("POST", "/api/atelier/groups", {"photos": ids[3:]})
        year = (now - timedelta(days=900)).year
        named = [
            ("Anniversaire de Lucie", "Rennes", [{"name": "Anniversaire"}]),
            ("Week-end à la mer", "Saint-Malo", [{"name": "Mer"}]),
        ]
        for g, (label, place, tags) in zip(groups("Ancien téléphone"), named, strict=True):
            api(
                "POST",
                f"/api/atelier/groups/{g['id']}/start",
                {
                    "options": phone,
                    "preset": "phone",
                    "label": label,
                    "date": f"{year}-07",
                    "place": place,
                    "tags": tags,
                    "identify": False,
                },
            )
            api("POST", f"/api/atelier/groups/{g['id']}/check")
        scans = groups("Album de Mamie")[0]["id"]
        erase = {"exif": "erase", "write_date": True, "gps": "replace", "detect": True, "ratio": "3:2"}
        api(
            "POST",
            f"/api/atelier/groups/{scans}/start",
            {
                "options": erase,
                "preset": "scans",
                "label": "Album de Mamie",
                "date": "1968-08",
                "place": "Dinan",
                "identify": True,
            },
        )
        # une photo validée : sans elle, l'écran rouvre la boîte des options
        api("PATCH", f"/api/atelier/photos/{photos('Album de Mamie')[1]}", {"state": "checked"})
        self.ids |= {"sort": lots["Appareil photo"], "retouch": lots["Album de Mamie"], "scans": scans}
        self.ids["to-start"] = groups("Appareil photo")[0]["id"]
        self.pc.duplicates.wait()
        self.pc.people.wait()
        # arrivées depuis : à analyser
        self._drop(
            "Appareil photo",
            [Shot("snow", 7300 + i, w) for i, w in enumerate(([], [N], [L, N], []))],
            now - timedelta(days=1),
            False,
            "IMG_12",
        )
