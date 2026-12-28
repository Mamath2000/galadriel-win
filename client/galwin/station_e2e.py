"""Essai de bout en bout de G3 (homelab#507) : le vrai serveur, sa console et deux vrais Syncthing, dans des dossiers
temporaires (jamais la vraie bibliothèque), sans réseau.

    python client/galwin/station_e2e.py [--only base|code|relier|vide|dossiers]

`code` (homelab#419) : le propriétaire a la double authentification ; voir `with_a_code`. `relier` et `vide` (homelab#518) : le PC est délié puis relié, au même serveur (avec et sans serveur joignable) et à un
serveur vide ; voir `same_server` et `empty_server`. `dossiers` (homelab#517) : les dossiers et le mode d'archive
changent sans que le serveur perde rien ; voir `other_folders`. `base`, le reste :

Déroulé : instance créée par la console, serveur lancé sur un port libre ; la console pilote le Syncthing « serveur ».
Le PC s'appaire (mot de passe donné une fois, jamais écrit), puis GalWin est lancé sans fenêtre : il démarre son
Syncthing, demande le transfert de la boîte d'arrivée (« traiter maintenant »). Les scans déposés dans l'arrivée du
serveur arrivent dans l'atelier du PC (noms accentués) ; le plan écrit par le PC remonte au serveur ; l'export du PC
déplace les originaux dans son archive : la suppression se propage à l'atelier du serveur (gardée dans `.stversions`)
et l'archive part au serveur avec le jeton du poste. G4 (homelab#508) : la bibliothèque du PC est publiée vers le
serveur vide (tout est ajouté), un dossier partagé sur le serveur est renommé dans GalWin puis republié : le partage
tient. Partages (homelab#519) : l'écran de GalWin gère ceux du serveur, avec le jeton du poste. Pendant une sauvegarde
du serveur, la publication est reportée. Enfin, PC réinstallé (nouvel identifiant) : refusé sans remplacement explicite,
accepté avec le mot de passe ; il retrouve l'atelier, et l'ancien jeton est révoqué.

Les noms interdits sous Windows ne peuvent pas être créés ici (serveur lancé sous Windows) : ils sont vérifiés par
`server/tests/test_transfer.py` sous Linux (`make check`).
"""

from __future__ import annotations

import argparse
import dataclasses
import http.cookiejar
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

import launcher as launcher_mod
import relink
import station
from common import POPEN_GROUP, SERVER, env_with_tools, find_syncthing, static_dir, stop, utf8_console
from config import Config
from credentials import load as load_secret
from folders import Folders
from link import Link
from syncthing import Syncthing

HERE = Path(__file__).resolve().parent
PASSWORD = "mot de passe d'essai, jamais écrit"
INSTANCE = "famille"


def free_tcp() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait(what: str, cond, timeout: float = 120) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            if cond():
                return
        except OSError:
            pass
        time.sleep(0.5)
    raise SystemExit(f"Délai dépassé : {what}")


class Client:
    """Un navigateur minimal : JSON et cookie de session."""

    def __init__(self, base: str) -> None:
        self.base = base.rstrip("/")
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def call(self, method: str, path: str, body: object | None = None) -> tuple[int, dict]:
        return station.call(self.opener, station.json_request(self.base + path, body, method), timeout=60)

    def ok(self, method: str, path: str, body: object | None = None) -> dict:
        status, out = self.call(method, path, body)
        assert status < 300, (method, path, status, out)
        return out


def jpeg(path: Path, shade: int) -> None:
    from PIL import Image  # celui du venv du moteur

    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (640, 480), (shade, 120, 60)).save(path, "JPEG")


def start_launcher(home: Path) -> tuple[subprocess.Popen, str, list[str]]:
    p = subprocess.Popen(
        [sys.executable, str(HERE / "launcher.py"), "--home", str(home), "--headless"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdin=subprocess.DEVNULL,
        creationflags=POPEN_GROUP,
    )
    lines: list[str] = []
    for line in p.stdout:  # type: ignore[union-attr]
        lines.append(line)
        if found := re.search(r"GalWin : (http://\S+)", line):
            return p, found.group(1), lines
    raise SystemExit("le lanceur s'est arrêté :\n" + "".join(lines)[-2000:])


def publish_now(home: Path, ok: bool = True) -> str:
    """`launcher.py --publish` : la publication sans fenêtre, comme le bouton « Publier »."""
    r = subprocess.run(
        [sys.executable, str(HERE / "launcher.py"), "--home", str(home), "--publish"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdin=subprocess.DEVNULL,
        timeout=900,
        creationflags=POPEN_GROUP,
    )
    line = next((x for x in r.stdout.splitlines() if x.startswith("Publication :")), "")
    assert line and (r.returncode == 0) == ok, r.stdout[-3000:]
    return line


def scanned(owner: Client, total: int) -> None:
    """Le scan demandé par la publication est fini et le serveur montre `total` photos."""
    wait(
        f"scan du serveur ({total} photos)",
        lambda: (
            not owner.ok("GET", "/api/library/scan")["running"]
            and owner.ok("GET", "/api/library/summary")["total"] == total
        ),
        180,
    )


def shares_from_the_window(
    tmp: Path, home: Path, cfg: Config, link: Link, owner: Client, base: str, known: str
) -> None:
    """Ce que fait l'écran Partages par le pont (`Bridge.server_shares`) : le partage est créé sur le serveur, son lien
    s'y ouvre, et rien n'est possible sans lui."""

    def ask(method: str, path: str, body: object | None = None, status: int = 200) -> dict:
        out = link.shares(method, path, body)
        assert (out["status"], out["error"]) == (status, ""), (method, path, out)
        assert out["address"] == base, out  # sans adresse publique réglée, les liens portent celle de la liaison
        return out["body"]

    assert [s["id"] for s in ask("GET", "/api/shares")] == [known], "les partages faits sur le site"
    choices = ask("GET", "/api/shares/choices")
    folder = next(f for f in choices["folders"] if f["rel_path"].endswith("Essai à Noël"))
    on_pc = [
        json.loads(p.read_text(encoding="utf-8"))["id"]
        for p in station.library_path(home, cfg).rglob("Essai à Noël/.galadriel.json")
    ]
    assert on_pc == [folder["uid"]], "le dossier se reconnaît par son identité, pas par son numéro"
    assert choices["people"] == []
    made = ask("POST", "/api/shares", {"name": "De GalWin", "folders": [folder["id"]], "secret": {}}, 201)
    assert made["public_url"] is None and made["photos"] == 2, made
    path = f"/api/shares/{made['id']}"
    assert ask("GET", f"{path}/secret")["link_token"] == made["link_token"]
    visitor = Client(base)  # quelqu'un qui a reçu le lien, sans compte
    assert visitor.ok("POST", "/api/shared/open", {"token": made["link_token"]})["id"] == made["id"]
    assert len(visitor.ok("GET", f"/api/shared/{made['id']}/photos")["items"]) == 2
    assert ask("PATCH", path, {"active": False})["status"] == "disabled"
    assert visitor.call("GET", f"/api/shared/{made['id']}/photos")[0] == 404
    ask("DELETE", path)
    assert [s["id"] for s in owner.ok("GET", "/api/shares")] == [known]
    # le pont ne transmet rien d'autre, et dit clairement ce qui empêche
    for method, other in (("GET", "/api/users"), ("GET", "/api/shares/../users"), ("PUT", "/api/shares")):
        assert link.shares(method, other)["status"] == 0, other
    away = station.shares_call(
        home, dataclasses.replace(cfg, remote_url="http://127.0.0.1:9"), "POST", "/api/shares", {}
    )
    assert away["status"] == 0 and "injoignable" in away["error"], away
    alone = station.shares_call(tmp / "ailleurs", cfg, "GET", "/api/shares")
    assert alone["status"] == 0 and "relié" in alone["error"], alone
    print("OK partages depuis GalWin : créés sur le serveur, lien ouvert sans compte, modifiés, révoqués")


def console_command(env: dict, *args: str) -> None:
    r = subprocess.run(
        [sys.executable, "-m", "app.console", *args],
        cwd=SERVER,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert r.returncode == 0, r.stdout + r.stderr


def no_password_on_disk(root: Path) -> None:
    needle = PASSWORD.encode("utf-8")
    for p in root.rglob("*"):
        if p.is_file() and p.stat().st_size < 50_000_000:
            assert needle not in p.read_bytes(), f"mot de passe en clair dans {p}"


class Server:
    """Un serveur Galadriel, sa console et son Syncthing, dans `folder` ; vide, avec son propriétaire et la synchro."""

    def __init__(self, folder: Path) -> None:
        self.data = folder / "serveur"
        self.env = env_with_tools({"GALADRIEL_DATA": str(self.data), "GALADRIEL_COOKIE_SECURE": "false"})
        self.log = folder / "serveur.log"
        self.sst = Syncthing(folder / "serveur-syncthing")
        self.sync_port, self.core, self.proc = free_tcp(), None, None
        self.inbox = self.data / "inbox" / INSTANCE
        self.atelier = self.inbox / ".atelier"
        self.library = self.data / "instances" / INSTANCE / "library"
        self.archive = self.data / "instances" / INSTANCE / "archive"

    def start(self) -> Server:
        made = subprocess.run(
            [sys.executable, "-m", "app.console", "create-instance", INSTANCE, "--owner", "proprietaire"],
            cwd=SERVER,
            env=self.env,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        assert made.returncode == 0, made.stderr
        temporary = re.search(r"^\s*Mot de passe\s*:\s*(\S+)", made.stdout, re.M).group(1)  # type: ignore[union-attr]
        port = free_tcp()
        self.base = f"http://127.0.0.1:{port}"
        with self.log.open("ab") as log:
            self.proc = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "app.main:create_app", "--factory", "--host", "127.0.0.1"]
                + ["--port", str(port)],
                cwd=SERVER,
                env=self.env,
                stdout=log,
                stderr=subprocess.STDOUT,
                creationflags=POPEN_GROUP,
            )
        wait("serveur", lambda: urllib.request.urlopen(self.base + "/api/health", timeout=2).status == 200, 60)
        self.owner = Client(self.base)
        self.owner.ok("POST", "/api/auth/login", {"username": "proprietaire", "password": temporary})
        self.owner.ok("POST", "/api/account/password", {"current_password": temporary, "new_password": PASSWORD})
        # la console, dans ce processus, avec le Syncthing du serveur
        self.id = self.sst.start()
        self.sst.isolate(self.sync_port)
        os.environ.update(self.env)
        if str(SERVER) not in sys.path:
            sys.path.insert(0, str(SERVER))
        from app.config import Settings
        from app.registry import open_core
        from app.sync.syncthing import SyncthingSettings
        from app.sync.worker import Reconciler

        settings = Settings.from_env()
        self.core = open_core(settings)
        self.console = Reconciler(
            self.core,
            settings.roots,
            SyncthingSettings(
                f"http://127.0.0.1:{self.sst.port}",
                self.sst.key,
                inbox=str(self.data / "inbox"),
                instances=str(self.data / "instances"),
            ),
        )
        self.console._check_mount = lambda: None  # chemins Windows dans /rest/system/browse ; vu par test_sync.py
        self.console._library_seen = lambda _instance: True
        self.console.check()
        self.owner.ok("PUT", "/api/settings/sync", {"enabled": True})
        return self

    def stop(self) -> None:
        self.sst.stop()
        stop(self.proc)
        if self.core is not None:
            self.core.dispose()
            self.core = None

    def tail(self) -> str:
        return self.log.read_text(encoding="utf-8", errors="replace")[-3000:] if self.log.is_file() else ""

    def phone(self, *names: str) -> None:
        """Des photos envoyées par un téléphone, dans la boîte d'arrivée."""
        for n, name in enumerate(names):
            jpeg(self.inbox / "proprietaire - Scans" / name, 20 + 17 * n + len(name))


def pc_config(server: Server) -> dict:
    return {
        "remote_url": server.base,
        "remote_user": "proprietaire",
        "archive_mode": "both",
        "server_addresses": [f"tcp://127.0.0.1:{server.sync_port}"],
        "station_name": "PC d'essai",
    }


class Window:
    """GalWin tel que sa fenêtre le pilote (`launcher.assemble`), sans WebView2 : moteur local, Syncthing, publication,
    archive et liaison dans ce processus."""

    def __init__(self, home: Path) -> None:
        self.home, self.cfg = home, Config.load(home)
        self.engine = launcher_mod.Engine(home, self.cfg, static_dir() or home, free_tcp())
        st = launcher_mod.start_station(home, self.cfg)
        self.engine.start()
        self.local, self.publisher, self.link, self.services = launcher_mod.assemble(home, self.cfg, self.engine, st)
        self.services.start()
        self.api = Client(self.engine.url)
        self.api.ok("POST", "/api/auth/login", {"username": self.cfg.owner, "password": self.engine.password})
        self.atelier = station.atelier_path(home, self.cfg)
        self.library = station.library_path(home, self.cfg)

    def close(self) -> None:
        self.services.stop_archive()
        self.link.stop()
        self.engine.stop()

    def pair(self, server: Server) -> None:
        self.cfg.server_addresses = [f"tcp://127.0.0.1:{server.sync_port}"]
        done = self.link.pair(server.base, "proprietaire", PASSWORD)
        assert done["ok"], done
        self.services.start_archive()
        server.console.run_once(full=True)

    def export(self, label: str, *names: str) -> None:
        """Trie, retouche et exporte ces photos de l'atelier, comme l'écran Exporter."""
        self.api.ok("POST", "/api/atelier/arrivals")
        found = {}
        for lot in self.api.ok("GET", "/api/atelier/lots")["lots"]:
            for p in self.api.ok("GET", f"/api/atelier/lots/{lot['id']}")["photos"]:
                found[p["files"][0]] = p["id"]
        pids = [found[n] for n in names]
        for pid in pids:
            self.api.ok("PATCH", f"/api/atelier/photos/{pid}", {"state": "checked"})
        body = {"date": "1987", "label": label, "options": {}, "photos": pids}
        group = self.api.ok("POST", "/api/atelier/groups", body)
        self.api.ok("POST", "/api/atelier/execute", {"groups": [group["id"]]})
        wait("export", lambda: not self.api.ok("GET", "/api/atelier/execute")["running"], 120)
        status = self.api.ok("GET", "/api/atelier/execute")["status"]
        assert status["error"] is None, status

    def publish(self) -> dict:
        done = self.publisher.run()
        assert done["ok"], done
        return done

    def folder(self, end: str) -> dict:
        return next(f for f in self.api.ok("GET", "/api/library/folders") if f["rel_path"].endswith(end))


def photos(root: Path) -> set[str]:
    """Noms des photos sous `root`, hors corbeilles."""
    return {p.name for p in root.rglob("*.jpg") if not any(d in p.parts for d in (".stversions", ".galadriel"))}


def everything(*roots: Path) -> dict[str, bytes]:
    return {
        str(p): p.read_bytes()
        for root in roots
        for p in root.rglob("*")
        if p.is_file() and p.suffix in (".jpg", ".json") and ".stversions" not in p.parts
    }


def no_conflict(*roots: Path) -> None:
    found = [str(p) for root in roots for p in root.rglob("*sync-conflict*")]
    assert not found, f"copies de conflit : {found}"


def in_phase(win: Window, server: Server) -> None:
    """L'atelier est identique des deux côtés, et le reste."""

    def same() -> bool:
        server.console.run_once()
        both = [{r: s[0] for r, s in relink.atelier_files(root).items()} for root in (win.atelier, server.atelier)]
        return both[0] == both[1]

    wait("atelier en phase", same, 120)
    time.sleep(12)  # ce que Syncthing ferait encore (surveillance des fichiers : 10 s)
    assert same(), "l'atelier a bougé après coup"


def ready(win: Window) -> dict:
    """Attend que tout soit synchronisé, archive comprise (une passe par minute, fichiers de 30 s au moins)."""
    seen: dict = {}

    def check() -> bool:
        if win.services.archive is not None:
            win.services.archive.sync_once()
        seen.update(win.link.unlink_check())
        return seen["state"] == "ready"

    try:
        wait("tout synchronisé", check, 150)
    except SystemExit:
        raise SystemExit(f"Pas synchronisé : {seen}") from None
    return seen


def linked_pc(tmp: Path, server: Server) -> Window:
    """Un PC relié au serveur, avec des photos à trier, et une bibliothèque publiée et partagée."""
    home = tmp / "pc"
    home.mkdir()
    (home / "config.json").write_text(json.dumps(pc_config(server)), encoding="utf-8")
    server.phone("exportee.jpg", "supprimee.jpg", "gardee.jpg", "publiee-1.jpg", "publiee-2.jpg", "publiee-3.jpg")
    win = Window(home)
    try:
        seed = Syncthing(home)  # le Syncthing de ce PC, sans réseau
        seed.start()
        seed.isolate(free_tcp())
        seed.stop()
        win.pair(server)
        time.sleep(31)  # délai de stabilité de la boîte d'arrivée
        assert station.process_now(home, win.cfg)["ok"]
        wait("arrivée -> atelier du PC", lambda: len(photos(win.atelier)) == 6, 120)
        win.export("Publiées", "publiee-1.jpg", "publiee-2.jpg", "publiee-3.jpg")
        win.publish()
        scanned(server.owner, 3)
    except BaseException:
        win.close()  # personne d'autre ne l'arrêterait : son Syncthing resterait lancé
        raise
    return win


def same_server(tmp: Path) -> None:
    """Délier puis relier au même serveur (homelab#518) : rien ne revient, rien n'est perdu ; puis la même chose avec un
    serveur injoignable au moment de délier."""
    server = Server(tmp).start()
    win = None
    try:
        win = linked_pc(tmp, server)
        owner, home = server.owner, win.home
        shared = next(f for f in owner.ok("GET", "/api/library/folders") if f["rel_path"].endswith("Publiées"))
        share = owner.ok("POST", "/api/shares", {"name": "Famille", "folders": [shared["id"]], "secret": {}})

        def loved() -> list[str]:
            """Les favoris que voit le serveur."""
            items = owner.ok("GET", "/api/library/photos")["items"]
            return [p["name"] for p in items if owner.ok("GET", f"/api/library/photos/{p['uid']}")["favorite"]]

        # refusé tant que tout n'est pas parti
        first = min(win.api.ok("GET", "/api/library/photos")["items"], key=lambda p: p["name"])  # pas touchée ensuite
        win.api.ok("PUT", f"/api/library/photos/{first['uid']}/favorite")
        refused = win.link.unlink(force=True)
        assert not refused["ok"] and refused["code"] == "pending" and "publier" in refused["message"], refused
        assert win.link.status()["paired"]
        win.publish()
        scanned(owner, 3)
        ready(win)
        print("OK délier : refusé tant qu'il reste à publier ou à envoyer, même en insistant")

        token = station.load_token(home)
        before = everything(win.atelier, win.library, server.atelier, server.library, server.archive)
        done = win.link.unlink()
        assert done["ok"], done
        assert not win.link.status()["paired"] and win.link.st is None and win.services.archive is None
        assert not (home / "station.json").exists() and not (home / "station.token").exists()
        try:
            station.StationApi(server.base, token).get("/api/sync/station")
            raise AssertionError("le jeton doit être révoqué")
        except station.Revoked:
            pass
        assert owner.ok("GET", "/api/sync/station")["station"] is None
        server.console.run_once()
        assert not [f for f in server.sst.folders() if f["id"].startswith("galadriel.")]
        assert before == everything(win.atelier, win.library, server.atelier, server.library, server.archive)
        visitor = Client(server.base)
        assert visitor.ok("POST", "/api/shared/open", {"token": share["link_token"]})["id"] == share["id"]
        assert win.api.ok("GET", "/api/library/summary")["total"] == 3, "GalWin continue sans être relancé"
        print("OK délié sans relancer GalWin : jeton révoqué, Syncthing et archive arrêtés, aucune photo touchée,")
        print("   partage du serveur toujours ouvert")

        # pendant la coupure
        win.export("Exportée seule", "exportee.jpg")
        next(win.atelier.rglob("supprimee.jpg")).unlink()
        kinds = {p["name"]: p["uid"] for p in win.api.ok("GET", "/api/library/photos")["items"]}
        in_folder = sorted(n for n in kinds if n.startswith("Publiées") or "Publi" in n)
        assert len(in_folder) == 3, kinds
        win.api.ok("POST", "/api/library/ops", {"kind": "delete_photos", "uids": [kinds[in_folder[1]]]})
        win.api.ok("PATCH", f"/api/library/photos/{kinds[in_folder[2]]}", {"description": "Changée pendant la coupure"})
        folder = win.folder("Publiées")
        body = {"kind": "rename_folder", "folder": folder["id"], "name": "Publiées à Noël"}
        win.api.ok("POST", "/api/library/ops", body)
        server.phone("telephone.jpg")
        time.sleep(31)

        win.pair(server)
        wait("photo du téléphone -> PC", lambda: "telephone.jpg" in photos(win.atelier), 120)
        in_phase(win, server)
        assert photos(win.atelier) == {"gardee.jpg", "telephone.jpg"} == photos(server.atelier), photos(win.atelier)
        no_conflict(win.atelier, server.atelier)
        trash = {p.name for p in (server.atelier / ".stversions").rglob("*.jpg")}
        assert {"exportee.jpg", "supprimee.jpg"} <= trash, trash
        print("OK relié au même serveur : photos exportées et supprimées pendant la coupure pas revenues, celle du")
        print("   téléphone arrivée, aucune copie de conflit")

        preview = win.api.ok("GET", "/api/library/publish")
        assert preview["first"] is False and preview["deleted"] >= 1 and preview["added"] >= 1, preview
        assert [r["to"].rsplit("/", 1)[-1] for r in preview["renamed"]] == ["Publiées à Noël"], preview
        assert len(photos(server.library)) == 3, "rien ne change sur le serveur avant de publier"
        assert loved() == [first["name"]], (loved(), first["name"])
        win.publish()
        scanned(owner, 3)
        names = {str(p.relative_to(r)) for r in (win.library,) for p in r.rglob("*.jpg") if ".galadriel" not in p.parts}
        there = {
            str(p.relative_to(server.library)) for p in server.library.rglob("*.jpg") if ".stversions" not in p.parts
        }
        assert names == there and len(names) == 3, (names, there)
        no_conflict(win.library, server.library)
        assert win.api.ok("GET", "/api/library/publish")["pending"] is False
        seen = owner.ok("GET", f"/api/shares/{share['id']}")
        assert seen["folders"][0]["rel_path"].endswith("Publiées à Noël") and seen["photos"] == 2, seen
        # la photo a été renommée avec son dossier
        assert loved() == [f"Publiées à Noël - {first['name'][-7:]}"], (loved(), first["name"])
        assert len(list(server.library.rglob(".galadriel.json"))) >= 1
        print("OK publié ensuite : le serveur a exactement la bibliothèque du PC ; dossier, partage et favori gardés")

        # le serveur ne répond plus au moment de délier ; il reste déclaré et continue à recevoir les téléphones
        ready(win)
        server.phone("tardive.jpg")
        time.sleep(31)
        server.sst.stop()
        next(win.atelier.rglob("gardee.jpg")).unlink()
        real, win.cfg.remote_url = win.cfg.remote_url, "http://127.0.0.1:9"
        assert win.link.unlink_check()["state"] == "unverified"
        refused = win.link.unlink()
        assert not refused["ok"] and refused["code"] == "unverified" and "injoignable" in refused["message"], refused
        assert win.link.status()["paired"]
        done = win.link.unlink(force=True)
        assert done["ok"] and "reste déclaré" in done["message"], done
        win.cfg.remote_url = real
        assert owner.ok("GET", "/api/sync/station")["station"] is not None
        owner.ok("POST", "/api/sync/station/process", {})
        wait("transfert vers l'atelier", lambda: "tardive.jpg" in photos(server.atelier), 60)
        next(win.atelier.rglob("telephone.jpg")).unlink()
        server.sst.start()
        server.console.client.settings = dataclasses.replace(
            server.console.settings, url=f"http://127.0.0.1:{server.sst.port}"
        )
        server.console.settings = server.console.client.settings
        assert "gardee.jpg" in photos(server.atelier), "le serveur n'a pas su qu'elle était supprimée"
        win.pair(server)
        wait("photo tardive -> PC", lambda: "tardive.jpg" in photos(win.atelier), 120)
        in_phase(win, server)
        assert photos(win.atelier) == {"tardive.jpg"} == photos(server.atelier), photos(win.atelier)
        no_conflict(win.atelier, server.atelier)
        print(
            "OK délié sans le serveur (après avertissement), puis relié : la suppression qu'il n'avait pas reçue tient,"
        )
        print("   la photo qu'il avait reçue entre-temps arrive")
    except BaseException:
        print("--- journal du serveur ---\n" + server.tail())
        raise
    finally:
        if win is not None:
            win.close()
        server.stop()


class Phone:
    """L'application d'authentification du propriétaire (RFC 6238) ; ne rend jamais deux fois le même code."""

    def __init__(self, secret: str) -> None:
        self.secret, self.used = secret, 0

    def code(self) -> str:
        from app.auth.totp import PERIOD, code_at

        wait("code suivant", lambda: int(time.time()) // PERIOD > self.used, 60)
        self.used = int(time.time()) // PERIOD
        return code_at(self.secret, self.used)


def with_a_code(tmp: Path) -> None:
    """Le propriétaire a la double authentification (homelab#419) : code demandé avant de lancer Syncthing, session
    gardée pour remplacer un PC, puis fermée ; ni mot de passe ni code écrits."""
    server = Server(tmp)
    server.env["GALADRIEL_TOTP_KEY"] = "5a" * 32
    links: list[Link] = []
    try:
        server.start()
        owner = server.owner
        sessions = len(owner.ok("GET", "/api/account/sessions"))
        phone = Phone(owner.ok("POST", "/api/account/totp/setup", {"password": PASSWORD})["secret"])
        recovery = owner.ok("POST", "/api/account/totp/enable", {"code": phone.code()})["recovery_codes"]

        def new_pc(name: str) -> Link:
            home = tmp / name
            home.mkdir()
            (home / "config.json").write_text(json.dumps(pc_config(server)), encoding="utf-8")
            seed = Syncthing(home)  # sans réseau
            seed.start()
            seed.isolate(free_tcp())
            seed.stop()
            links.append(Link(home, Config.load(home), None))
            return links[-1]

        def opened() -> int:
            return len(owner.ok("GET", "/api/account/sessions"))

        pc = new_pc("pc")
        asked = pc.pair(server.base, "proprietaire", PASSWORD)
        assert (asked["ok"], asked["code"]) == (False, "code_required"), asked
        assert pc.st is None and not station.Pairing.load(pc.home), "rien ne tourne pendant l'attente du code"
        wrong = pc.pair(server.base, "proprietaire", PASSWORD, False, "000000")
        assert wrong["code"] == "code_required" and "incorrect" in wrong["message"], wrong
        done = pc.pair(server.base, "proprietaire", PASSWORD, False, phone.code())
        assert done["ok"] and pc.status()["paired"], done
        assert pc._session is None and opened() == sessions, "session fermée au succès"
        print("OK appairage avec un code : demandé avant de lancer Syncthing, code faux dit, session fermée ensuite")

        token = station.load_token(pc.home)
        assert station.refresh(pc.home, pc.cfg, pc.st.my_id()) is not None, "le jeton de poste ne demande aucun code"

        other = new_pc("pc2")
        other.pair(server.base, "proprietaire", PASSWORD)
        exists = other.pair(server.base, "proprietaire", PASSWORD, False, recovery[0])  # un code de secours
        assert exists["code"] == "station_exists" and other._session is not None, exists
        bad = other.pair(server.base, "proprietaire", "mauvais mot de passe", True)
        assert bad["code"] == "invalid_password", bad
        done = other.pair(server.base, "proprietaire", PASSWORD, True)
        assert done["ok"] and other._session is None and opened() == sessions, done
        assert station.load_token(pc.home) == token
        try:
            station.refresh(pc.home, pc.cfg, pc.st.my_id())
            raise AssertionError("l'ancien jeton doit être révoqué")
        except station.Revoked:
            pass
        print("OK remplacement d'un PC sur la même session : mot de passe redonné, aucun second code")

        # abandon, puis expiration de la session en attente
        last = new_pc("pc3")
        last.pair(server.base, "proprietaire", PASSWORD, True)
        waiting = last._session
        assert last.cancel_pair()["ok"] and last._session is None
        assert waiting.call("POST", "/api/auth/totp", {"code": recovery[1]})[0] == 401, "fermée sur le serveur aussi"
        real, station.OwnerSession.LIFETIME = station.OwnerSession.LIFETIME, 1.0
        try:
            last.pair(server.base, "proprietaire", PASSWORD)
            early = last._expiry
            early.cancel()
            last._expire(last._session)  # minuteur en avance, comme sous Windows : la fermeture reste prévue
            assert last._session is not None and last._expiry is not early
            forgotten = last._session
            wait("session en attente expirée", lambda: last._session is None, 20)
            wrong = {"code": "000000"}
            wait("fermée sur le serveur", lambda: forgotten.call("POST", "/api/auth/totp", wrong)[0] == 401, 20)
        finally:
            station.OwnerSession.LIFETIME = real
        late = last.pair(server.base, "proprietaire", PASSWORD, False, recovery[1])
        assert late["code"] == "login_expired" and not late["ok"], late
        for link in links:
            link.stop()  # Windows refuse de lire la base d'un Syncthing qui tourne
            no_password_on_disk(link.home)
        print("OK session en attente fermée à l'abandon et à l'expiration ; mot de passe écrit nulle part")
    except BaseException:
        print("--- journal du serveur ---\n" + server.tail())
        raise
    finally:
        for link in links:
            link.stop()
        server.stop()


def empty_server(tmp: Path) -> None:
    """Le serveur est perdu : on délie quand même, puis on relie le PC à un serveur vide (homelab#518)."""
    (tmp / "ancien").mkdir()
    (tmp / "nouveau").mkdir()
    server = Server(tmp / "ancien").start()
    fresh, win = None, None
    try:
        win = linked_pc(tmp, server)
        ready(win)
        archived = {p.name for p in server.archive.rglob("*.jpg")}
        assert len(archived) == 3, archived
        server.stop()
        mine = everything(win.atelier, win.library, win.engine.archive_dir())
        assert win.link.unlink()["code"] == "unverified"
        done = win.link.unlink(force=True)
        assert done["ok"], done
        assert mine == everything(win.atelier, win.library, win.engine.archive_dir())
        print("OK serveur perdu : délié après avertissement, aucune photo touchée sur le PC")

        fresh = Server(tmp / "nouveau").start()
        win.pair(fresh)
        in_phase(win, fresh)
        assert photos(fresh.atelier) == {"exportee.jpg", "supprimee.jpg", "gardee.jpg"} == photos(win.atelier)
        preview = win.api.ok("GET", "/api/library/publish")
        assert preview["pending"] and preview["first"] and preview["added"] == 3, preview
        win.publish()
        scanned(fresh.owner, 3)
        assert photos(fresh.library) == photos(win.library)
        ready(win)
        assert {p.name for p in fresh.archive.rglob("*.jpg")} == archived, "l'archive repart en entier"
        no_conflict(win.atelier, win.library, fresh.atelier, fresh.library)
        print("OK relié à un serveur vide : atelier, bibliothèque et archive envoyés en entier, rien de perdu")
    except BaseException:
        print("--- journal du serveur ---\n" + (fresh or server).tail())
        raise
    finally:
        if win is not None:
            win.close()
        for s in (server, fresh):
            if s is not None:
                s.stop()


def other_folders(tmp: Path) -> None:
    """Bibliothèque, atelier et archive changent de place, et l'archive passe sur le serveur seul (homelab#517)."""
    server = Server(tmp).start()
    win = None
    try:
        win = linked_pc(tmp, server)
        owner, home = server.owner, win.home
        folders = Folders(home, win.cfg, win.engine, win.local, win.publisher, win.link, win.services)
        old = folders.current()
        new = {k: str(tmp / "ailleurs" / k) for k in old}
        out = folders.save({**folders.status(), "atelier": new["atelier"]})
        assert not out["ok"] and "en cours dans l'atelier" in out["errors"]["atelier"], out
        win.export("Le reste", "exportee.jpg", "supprimee.jpg", "gardee.jpg")
        win.publish()
        scanned(owner, 6)
        ready(win)

        shutil.copytree(old["library"], new["library"], ignore=shutil.ignore_patterns(".stfolder", ".stignore"))
        shutil.copytree(old["archive"], new["archive"])
        values = {**new, "archive_mode": "remote"}
        out = folders.save(values)
        assert not out["ok"] and "retirés de ce PC" in out["confirm"][0], out
        assert win.cfg.archive_mode == "both" and folders.current() == old, "rien avant la confirmation"
        theirs = everything(server.atelier, server.library, server.archive)

        # échec au dernier moment, Syncthing connaissant déjà les nouveaux dossiers
        real, Config.save = Config.save, lambda *_: (_ for _ in ()).throw(OSError("disque plein simulé"))
        try:
            out = folders.save(values, confirmed=True)
        finally:
            Config.save = real
        assert not out["ok"] and "disque plein" in out["message"], out
        assert folders.current() == old and Config.load(home).archive_mode == "both"
        assert not any(Path(new["atelier"]).iterdir())
        in_phase(win, server)
        assert theirs == everything(server.atelier, server.library, server.archive)
        print("OK échec au dernier moment : anciens dossiers repris, le serveur n'a rien perdu")

        out = folders.save(values, confirmed=True)
        assert out["ok"] and "synchro" not in out["message"], out
        assert {k: str(v) for k, v in folders.current().items()} == new
        declared = {f["id"]: f for f in win.link.st.folders()}
        pairing = station.Pairing.load(home)
        assert Path(declared[pairing.folder_id]["path"]) == Path(new["atelier"])
        assert not declared[pairing.folder_id]["paused"] and declared[pairing.library_id]["paused"]
        assert Path(declared[pairing.library_id]["path"]) == Path(new["library"])
        win.atelier, win.library = Path(new["atelier"]), Path(new["library"])
        in_phase(win, server)
        assert theirs == everything(server.atelier, server.library, server.archive)
        assert win.api.ok("GET", "/api/library/publish")["pending"] is False, "rien de neuf à publier"
        print("OK dossiers changés sans relancer GalWin : le serveur n'a rien perdu, rien de neuf à publier")

        wait("archive retirée du PC", lambda: not photos(Path(new["archive"])), 150)
        assert len(photos(server.archive)) == 6 and len(photos(old["archive"])) == 6
        print("OK archive « Sur le serveur » : retirée du nouveau dossier après confirmation du serveur")

        # GalWin relancé, puis tout sert encore : photo d'un téléphone, suppression, publication
        win.close()
        win = Window(home)
        assert (win.atelier, win.library) == (Path(new["atelier"]), Path(new["library"]))
        server.phone("telephone.jpg")
        time.sleep(31)
        assert station.process_now(home, win.cfg)["ok"]
        wait("photo du téléphone -> nouvel atelier", lambda: photos(win.atelier) == {"telephone.jpg"}, 120)
        next(win.atelier.rglob("telephone.jpg")).unlink()
        wait("suppression -> serveur", lambda: not photos(server.atelier), 120)
        in_phase(win, server)
        uid = win.api.ok("GET", "/api/library/photos")["items"][0]["uid"]
        win.api.ok("POST", "/api/library/ops", {"kind": "delete_photos", "uids": [uid]})
        win.publish()
        scanned(owner, 5)
        assert photos(server.library) == photos(win.library)
        no_conflict(win.atelier, win.library, server.atelier, server.library)
        assert not photos(old["atelier"]) and len(photos(old["library"])) == 6, "l'ancien dossier ne bouge plus"
        print("OK ensuite : arrivée, suppression et publication passent par les nouveaux dossiers")
    except BaseException:
        print("--- journal du serveur ---\n" + server.tail())
        raise
    finally:
        if win is not None:
            win.close()
        server.stop()


def main() -> int:
    utf8_console()
    ap = argparse.ArgumentParser(description="Essai de bout en bout de GalWin et du serveur, dossiers temporaires.")
    ap.add_argument("--only", choices=list(SCENARIOS), help="un seul scénario (tous par défaut, l'un après l'autre)")
    only = ap.parse_args().only
    if not find_syncthing():
        print("Syncthing absent (python client/poc/fetch_tools.py) : essai ignoré.")
        return 0
    for name, scenario in SCENARIOS.items():
        if only in (None, name):
            print(f"\n== {name}")
            with tempfile.TemporaryDirectory(prefix="galwin-e2e-", ignore_cleanup_errors=True) as tmp:
                scenario(Path(tmp))
    print("\nGalWin et serveur, bout en bout : OK")
    return 0


def first_link(tmp: Path) -> None:
    """Appairage, atelier partagé, export, archive, publication, partages, sauvegarde, PC réinstallé."""
    server = Server(tmp)
    data, env, sst = server.data, server.env, server.sst
    launcher = None
    pcs2 = None
    pp, pp2 = free_tcp(), free_tcp()
    try:
        server.start()
        base, owner, console, server_id = server.base, server.owner, server.console, server.id
        print("OK serveur : instance, propriétaire, console reliée à Syncthing, synchro activée")

        # appairage du PC
        home = tmp / "pc"
        home.mkdir()
        conf = pc_config(server)
        (home / "config.json").write_text(json.dumps(conf), encoding="utf-8")
        cfg = Config.load(home)
        first, _, _ = start_launcher(home)  # premier lancement : l'instance locale et son propriétaire
        stop(first)
        pcs = Syncthing(home)
        pc_id = pcs.start()
        pcs.isolate(pp)
        # comme le bouton « Relier ce PC » de Paramètres › Serveur (link.py) : erreurs dites, puis appairage
        link = Link(home, cfg, pcs)
        assert not link.status()["paired"]
        bad = link.pair("pas une adresse", "proprietaire", PASSWORD)
        assert not bad["ok"] and "Adresse" in bad["message"], bad
        bad = link.pair(base, "proprietaire", "mauvais mot de passe")
        assert not bad["ok"] and "refusé" in bad["message"], bad
        assert not station.Pairing.load(home), "un appairage refusé n'écrit rien"
        answer = link.pair(base + "/", "proprietaire", PASSWORD)
        assert answer["ok"], answer
        assert link.status()["paired"] and Config.load(home).remote_url == base
        pairing = station.Pairing.load(home)
        assert pairing.server_device_id == server_id and pairing.folder_id == f"galadriel.{INSTANCE}.atelier"
        pcs.stop()
        first_token = station.load_token(home)
        assert first_token and first_token.startswith(f"galwin.{INSTANCE}.")
        console.run_once(full=True)
        folder = {f["id"]: f for f in sst.folders()}[pairing.folder_id]
        assert folder["type"] == "sendreceive" and folder["versioning"]["type"] == "trashcan"
        assert {d["deviceID"] for d in folder["devices"]} == {server_id, pc_id}
        print("OK appairage par Paramètres › Serveur : adresse et mot de passe refusés dits, ID du serveur reçu,")
        print("   dossier atelier en envoi-réception (corbeille 30 j), jeton gardé, adresse enregistrée")

        # les scans du téléphone, arrivés dans la boîte d'arrivée du serveur
        lot_in = data / "inbox" / INSTANCE / "proprietaire - Scans"
        jpeg(lot_in / "Été à Noël.jpg", 10)
        jpeg(lot_in / "b.jpg", 90)
        time.sleep(31)  # délai de stabilité, qui reste même avec « traiter maintenant »

        (home / "remote.secret").write_bytes(b"ancien mot de passe")  # d'avant le jeton de poste : à retirer
        launcher, local, out = start_launcher(home)
        pc_atelier = station.atelier_path(home, cfg)
        server_atelier = data / "inbox" / INSTANCE / ".atelier"
        wait("remote.secret retiré", lambda: not (home / "remote.secret").exists(), 60)
        time.sleep(3)  # ce que le lancement ferait encore ensuite
        seen = link.inbox()
        assert seen and seen["waiting"] == 2 and len(list(lot_in.glob("*.jpg"))) == 2, seen
        print("OK lancement : photos annoncées en attente sur le serveur, pas transférées ; remote.secret retiré")
        answer = station.process_now(home, cfg)  # le bouton de l'écran Lots
        assert answer["ok"], answer
        wait("arrivée -> atelier du PC", lambda: len(list(pc_atelier.glob("*/*.jpg"))) == 2, 180)
        (lot,) = [d for d in pc_atelier.iterdir() if not d.name.startswith(".")]
        assert lot.name.endswith(" - proprietaire - Scans") and (lot / "Été à Noël.jpg").is_file()
        assert not list(lot_in.glob("*.jpg")), "la boîte d'arrivée est vidée par le transfert"
        print(f"OK bouton « Traiter maintenant » : {answer['message']}")
        print(f"OK arrivée -> atelier du serveur -> PC ({lot.name}, accents compris)")

        # écran Lots : une photo qui vient d'arriver sur le serveur est annoncée, sans son nom (homelab#514)
        late = lot_in / "tardive.jpg"
        jpeg(late, 50)
        seen = link.inbox()
        assert seen and (seen["receiving"], seen["waiting"]) == (1, 0) and "tardive" not in json.dumps(seen), seen
        late.unlink()
        lot_in.rmdir()
        nowhere = dataclasses.replace(cfg, remote_url="http://127.0.0.1:9")
        away = station.server_inbox(home, nowhere)
        assert "injoignable" in away.pop("problem") and not any(away.values()), "serveur injoignable : dit, sans erreur"
        assert not seen["problem"]
        print("OK photos en attente sur le serveur : annoncées en nombres ; serveur injoignable : dit")

        # le PC travaille et exporte, avec son moteur local
        engine = Client(local)
        local_password = load_secret(home / "owner.secret")
        engine.ok("POST", "/api/auth/login", {"username": "proprietaire", "password": local_password})
        assert engine.ok("POST", "/api/atelier/arrivals") == {"placed": 2}  # rangées à leur date dans le plan
        (row,) = engine.ok("GET", "/api/atelier/lots")["lots"]
        pids = [p["id"] for p in engine.ok("GET", f"/api/atelier/lots/{row['id']}")["photos"]]
        for pid in pids:
            engine.ok("PATCH", f"/api/atelier/photos/{pid}", {"state": "checked"})
        engine.ok("POST", "/api/atelier/groups", {"date": "1987", "label": "Essai", "options": {}, "photos": pids})
        wait("plan du PC -> serveur", lambda: (server_atelier / "plan.json").is_file(), 120)
        print("OK le plan écrit par le PC remonte à l'atelier du serveur")

        engine.ok("POST", "/api/atelier/execute", {})
        wait("export", lambda: not engine.ok("GET", "/api/atelier/execute")["running"], 120)
        status = engine.ok("GET", "/api/atelier/execute")["status"]
        assert status["error"] is None and sum(len(g["exported"]) for g in status["groups"]) == 2, status
        assert not lot.exists(), "lot vidé et retiré de l'atelier du PC"
        wait("suppression -> serveur", lambda: not (server_atelier / lot.name).exists(), 120)
        kept = list((server_atelier / ".stversions").rglob("*.jpg"))
        assert len(kept) == 2, f"originaux dans la corbeille du serveur : {kept}"
        print("OK export : la suppression se propage à l'atelier du serveur, originaux gardés dans .stversions")

        archive = data / "instances" / INSTANCE / "archive" / lot.name
        wait("archive -> serveur", lambda: len(list(archive.glob("*/*.jpg"))) == 2, 240)
        (run_dir,) = archive.iterdir()
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}h\d{2}m\d{2}", run_dir.name), run_dir.name
        print(f"OK archive : envoyée au serveur avec le jeton du poste, dans {lot.name}/{run_dir.name}/")

        stop(launcher)
        launcher = None
        no_password_on_disk(home)
        print("OK aucun mot de passe du serveur sur le disque du PC")

        # G4 : publication de la bibliothèque (homelab#508), vers un serveur qui n'a encore rien
        lid = f"galadriel.{INSTANCE}.library"
        assert station.Pairing.load(home).library_id == lid  # type: ignore[union-attr]
        folder = {f["id"]: f for f in sst.folders()}[lid]
        assert folder["type"] == "receiveonly" and {d["deviceID"] for d in folder["devices"]} == {server_id, pc_id}
        srv_library = data / "instances" / INSTANCE / "library"
        assert owner.ok("GET", "/api/library/summary")["total"] == 0
        said = publish_now(home)
        scanned(owner, 2)
        assert list(srv_library.rglob(".galadriel.json")), "l'identité des dossiers est publiée"
        assert not (srv_library / ".galadriel").exists(), "la corbeille du moteur reste sur le PC"
        pcs = Syncthing(home)
        pcs.start()
        paused = {f["id"]: f for f in pcs.folders()}[lid]
        pcs.stop()
        assert paused["paused"] is True and paused["type"] == "sendonly", paused
        print(f"OK première publication : 2 photos sur le serveur, dossier du PC en pause ({said})")

        # un dossier partagé sur le serveur, renommé dans GalWin, puis republié : le partage tient
        group = next(f for f in owner.ok("GET", "/api/library/folders") if f["rel_path"].endswith("Essai"))
        share = owner.ok("POST", "/api/shares", {"name": "Essai", "folders": [group["id"]]})
        launcher, local, _ = start_launcher(home)
        engine = Client(local)
        engine.ok("POST", "/api/auth/login", {"username": "proprietaire", "password": local_password})
        mine = next(f for f in engine.ok("GET", "/api/library/folders") if f["rel_path"].endswith("Essai"))
        engine.ok("POST", "/api/library/ops", {"kind": "rename_folder", "folder": mine["id"], "name": "Essai à Noël"})
        preview = engine.ok("GET", "/api/library/publish")
        assert [r["to"].rsplit("/", 1)[-1] for r in preview["renamed"]] == ["Essai à Noël"], preview
        # les photos nommées d'après le dossier sont renommées avec lui : ni ajoutées ni supprimées
        assert (preview["added"], preview["deleted"], preview["moved"]) == (0, 0, 2), preview
        stop(launcher)
        launcher = None
        publish_now(home)
        wait(
            "renommage vu par le serveur",
            lambda: owner.ok("GET", f"/api/shares/{share['id']}")["folders"][0]["rel_path"].endswith("Essai à Noël"),
            180,
        )
        scanned(owner, 2)
        seen = owner.ok("GET", f"/api/shared/{share['id']}/photos")["items"]
        assert len(seen) == 2, seen
        print("OK dossier partagé renommé dans GalWin et republié : le partage du serveur le suit (accents compris)")

        # l'écran Partages de GalWin (homelab#519) : les partages du serveur, avec le jeton du poste
        shares_from_the_window(tmp, home, cfg, link, owner, base, share["id"])

        # sauvegarde du serveur en cours : la publication est reportée, rien ne part
        console_command(env, "backup-prepare", "--instance", INSTANCE, "--wait", "60")
        try:
            said = publish_now(home, ok=False)
            assert "sauvegarde" in said, said
        finally:
            console_command(env, "backup-release", "--instance", INSTANCE)
        print(f"OK sauvegarde en cours : {said}")

        # PC réinstallé : nouveau Syncthing, nouvel identifiant
        home2 = tmp / "pc-reinstalle"
        home2.mkdir()
        (home2 / "config.json").write_text(json.dumps(conf), encoding="utf-8")
        cfg2 = Config.load(home2)
        first, _, _ = start_launcher(home2)
        stop(first)
        pcs2 = Syncthing(home2)
        pc2_id = pcs2.start()
        pcs2.isolate(pp2)
        assert pc2_id != pc_id
        try:
            station.pair(home2, cfg2, pc2_id, name="PC réinstallé", replace=False, password=PASSWORD)
            raise AssertionError("un autre PC ne doit pas remplacer le poste sans demande explicite")
        except station.Refused as e:
            assert e.code == "station_exists", e
        pairing2 = station.pair(home2, cfg2, pc2_id, name="PC réinstallé", replace=True, password=PASSWORD)
        station.configure(pcs2, home2, cfg2, pairing2)
        console.run_once(full=True)
        wait("atelier -> PC réinstallé", lambda: (station.atelier_path(home2, cfg2) / "plan.json").is_file(), 180)
        print("OK PC réinstallé : refusé sans --replace, accepté avec le mot de passe ; il retrouve l'atelier")
        try:
            station.StationApi(base, first_token).get("/api/sync/station")
            raise AssertionError("l'ancien jeton doit être révoqué")
        except station.Revoked:
            pass
        assert station.StationApi(base, station.load_token(home2)).get("/api/sync/station")["station"]["device_id"]
        print("OK jeton révoqué : l'ancien PC n'a plus accès, le nouveau oui")
    except BaseException:
        print("--- journal du serveur ---\n" + server.tail())
        raise
    finally:
        if launcher is not None:
            stop(launcher)
        if pcs2 is not None:
            pcs2.stop()
        server.stop()


SCENARIOS = {"base": first_link, "code": with_a_code, "relier": same_server, "vide": empty_server, "dossiers": other_folders}


if __name__ == "__main__":
    sys.exit(main())
