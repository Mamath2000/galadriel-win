"""Essai de bout en bout de G3 (homelab#507) : le vrai serveur, sa console et deux vrais Syncthing, dans des dossiers
temporaires (jamais la vraie bibliothèque), sans réseau.

    python client/galwin/station_e2e.py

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

import dataclasses
import http.cookiejar
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

import station
from common import POPEN_GROUP, SERVER, env_with_tools, find_syncthing, free_port, stop, utf8_console
from config import Config
from credentials import load as load_secret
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


def main() -> int:
    utf8_console()
    if not find_syncthing():
        print("Syncthing absent (python client/poc/fetch_tools.py) : essai ignoré.")
        return 0
    with tempfile.TemporaryDirectory(prefix="galwin-e2e-", ignore_cleanup_errors=True) as tmp:
        return run(Path(tmp))


def run(tmp: Path) -> int:
    data = tmp / "serveur"
    env = env_with_tools({"GALADRIEL_DATA": str(data), "GALADRIEL_COOKIE_SECURE": "false"})
    made = subprocess.run(
        [sys.executable, "-m", "app.console", "create-instance", INSTANCE, "--owner", "proprietaire"],
        cwd=SERVER,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert made.returncode == 0, made.stderr
    temporary = re.search(r"^\s*Mot de passe\s*:\s*(\S+)", made.stdout, re.M).group(1)  # type: ignore[union-attr]

    port, ps, pp, pp2 = free_port(18900), free_tcp(), free_tcp(), free_tcp()
    base = f"http://127.0.0.1:{port}"
    log = (tmp / "serveur.log").open("ab")
    server = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:create_app", "--factory", "--host", "127.0.0.1"]
        + ["--port", str(port)],
        cwd=SERVER,
        env=env,
        stdout=log,
        stderr=subprocess.STDOUT,
        creationflags=POPEN_GROUP,
    )
    sst = Syncthing(tmp / "serveur-syncthing")
    launcher = None
    pcs2 = None
    core = None
    try:
        wait("serveur", lambda: urllib.request.urlopen(base + "/api/health", timeout=2).status == 200, 60)
        owner = Client(base)
        owner.ok("POST", "/api/auth/login", {"username": "proprietaire", "password": temporary})
        owner.ok("POST", "/api/account/password", {"current_password": temporary, "new_password": PASSWORD})

        # la console, dans ce processus, avec le Syncthing du serveur
        server_id = sst.start()
        sst.isolate(ps)
        os.environ.update(env)
        sys.path.insert(0, str(SERVER))
        from app.config import Settings
        from app.registry import open_core
        from app.sync.syncthing import SyncthingSettings
        from app.sync.worker import Reconciler

        settings = Settings.from_env()
        core = open_core(settings)
        console = Reconciler(
            core,
            settings.roots,
            SyncthingSettings(
                f"http://127.0.0.1:{sst.port}", sst.key, inbox=str(data / "inbox"), instances=str(data / "instances")
            ),
        )
        console._check_mount = lambda: None  # chemins Windows dans /rest/system/browse ; vérifié par test_sync.py
        console._library_seen = lambda _instance: True
        console.check()
        owner.ok("PUT", "/api/settings/sync", {"enabled": True})
        print("OK serveur : instance, propriétaire, console reliée à Syncthing, synchro activée")

        # appairage du PC
        home = tmp / "pc"
        home.mkdir()
        conf = {
            "remote_url": base,
            "remote_user": "proprietaire",
            "archive_mode": "both",
            "server_addresses": [f"tcp://127.0.0.1:{ps}"],
            "station_name": "PC d'essai",
        }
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
        assert not any(station.server_inbox(home, nowhere).values()), "serveur injoignable : rien, pas d'erreur"
        print("OK photos en attente sur le serveur : annoncées en nombres ; serveur injoignable : rien d'affiché")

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
        log.flush()
        text = (tmp / "serveur.log").read_text(encoding="utf-8", errors="replace")
        print("--- journal du serveur ---\n" + text[-3000:])
        raise
    finally:
        if launcher is not None:
            stop(launcher)
        if pcs2 is not None:
            pcs2.stop()
        sst.stop()
        stop(server)
        log.close()
        if core is not None:
            core.dispose()
    print("\nG3 et G4 bout en bout : OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
