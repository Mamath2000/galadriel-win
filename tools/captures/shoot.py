"""Captures d'écran de la documentation (`make captures`, homelab#383), sans aucune donnée réelle : voir `demo.py`.

python tools/captures/shoot.py [nom…] [--browser chrome|msedge] [--out docs/img]
"""

from __future__ import annotations

import argparse
import io
import json
import re
import sys
import tempfile
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from demo import PASSWORD, ROOT, Demo
from PIL import Image
from playwright.sync_api import Page, sync_playwright

SIZE = {"width": 1440, "height": 900}
VERSION = re.search(r'^version = "(.+)"', (ROOT / "server" / "pyproject.toml").read_text("utf-8"), re.M)[1]
FOLDERS = {
    "library": "D:\\Photos\\Bibliothèque",
    "inbox": "D:\\Photos\\À importer",
    "atelier": "D:\\Photos\\Atelier",
    "archive": "D:\\Photos\\Originaux",
    "archive_mode": "both",
}
NOTHING = {"library": "", "inbox": "", "atelier": "", "archive": "", "archive_mode": "local"}


# Rien à l'écran n'attend encore : polices, textes provisoires, images visibles.
READY = """() => document.fonts.status === 'loaded'
    && !/Chargement…|Mesure en cours/.test(document.body.innerText)
    && [...document.images].every(i => { const r = i.getBoundingClientRect();
        return r.bottom < 0 || r.top > innerHeight || !r.width || (i.complete && i.naturalWidth) })"""


def bridge(**changes: object) -> str:
    """Le pont de la fenêtre de GalWin (`hostWindow.ts`), qui répond toujours la même chose."""
    link = {"paired": True, "remote_url": "https://photos.example.org", "remote_user": "claire"}
    answers = {
        "setup_status": {**FOLDERS, "step": "done"},
        "setup_pick": "",
        "setup_save": None,
        "setup_finish": None,
        "sign_in": {"username": "proprietaire", "password": PASSWORD},
        "folders_status": {**FOLDERS, "paired": True},
        "folders_save": None,
        "server_status": {**link, "station_name": "PC du salon", "connected": True, "problem": ""},
        "server_pair": None,
        "server_unlink_check": None,
        "server_unlink": None,
        "server_inbox": {
            "receiving": 0,
            "waiting": 12,
            "unreadable": 0,
            "transfer_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 2400)),
            "transferring": False,
            "backup": False,
            "sending": 0,
        },
        "process_inbox": None,
        "publish": None,
        "publish_status": {"running": False, "step": "", "progress": None, "stuck": None, "ok": None, "message": ""},
        "update_status": {
            "current": VERSION,
            "latest": None,
            "page": None,
            "running": False,
            "progress": None,
            "message": "",
            "installable": True,
        },
        "update_check": None,
    }
    api = ",".join(f"{name}:async()=>({json.dumps(value)})" for name, value in (answers | changes).items())
    return f"window.pywebview={{api:{{{api}}}}}"


Step = Callable[[Page], None]


def click(role: str, name: str) -> Step:
    return lambda page: page.get_by_role(role, name=re.compile(name)).first.click()


def press(selector: str, *ranks: int) -> Step:
    """Clic sur les éléments de ces rangs."""

    def step(page: Page) -> None:
        for n in ranks or (0,):
            page.locator(selector).nth(n).click()

    return step


def captures(ids: dict[str, str]) -> dict[str, tuple[str, str, list[Step]]]:
    """nom du fichier -> (contexte, adresse, gestes avant la photo)."""
    return {
        # GalWin
        "galwin-installation": ("install", "", []),
        "galwin-etat": ("galwin", "#/etat", []),
        "galwin-publier": ("galwin", "#/publier", []),
        "galwin-dossiers": ("galwin", "#/parametres/dossiers", []),
        "galwin-serveur": ("galwin", "#/parametres/serveur", []),
        "atelier-lots": ("galwin", "#/atelier", []),
        "atelier-trier": ("galwin", f"#/atelier/lot/{ids['sort']}", [press(".at-sort-photos .at-tile", 1, 3)]),
        "atelier-options": ("galwin", f"#/atelier/retoucher/{ids['sort']}/{ids['to-start']}", []),
        "atelier-retoucher": ("galwin", f"#/atelier/retoucher/{ids['retouch']}/{ids['scans']}?n=0", []),
        "atelier-groupes": ("galwin", "#/atelier/groupes", []),
        "atelier-exporter": ("galwin", "#/atelier/groupes", [click("button", "^Exporter")]),
        "modifier-dossier": (
            "galwin",
            f"#/dossier/{ids['folder']}",
            [click("button", "^Modifier le dossier"), press(".fe-check", 0, 2)],
        ),
        "a-dater": ("galwin", "#/a-dater", [press(".ud-group")]),
        "historique": ("galwin", "#/historique", []),
        "corbeille": ("galwin", "#/corbeille", []),
        "doublons": ("galwin", "#/doublons", []),
        "personnes": ("galwin", f"#/personnes/{ids['person']}", []),
        "personnes-a-rattacher": ("galwin", "#/personnes/a-rattacher", []),
        "visionneuse": ("galwin", f"#/dossier/{ids['photo-folder']}?photo={ids['photo']}", []),
        # site
        "explorer": ("site", "#/explorer", []),
        "chronologie": ("site", "#/chronologie/1977", []),
        "dossiers": ("site", f"#/dossier/{ids['site-folder']}", []),
        "carte": ("site", "#/carte", [press(".map-mark")]),
        "recherche": ("site", "#/recherche?q=vacances", []),
        "partages": ("site", "#/partages", []),
        "partage": ("site", f"#/partages/{ids['share']}", []),
        "utilisateurs": ("site", "#/parametres/utilisateurs", []),
        "galerie": ("guest", f"#/partage/{ids['token']}", []),
        "galerie-telephone": ("phone", f"#/partage/{ids['token']}", []),
        # console
        "console-instances": ("console", "#/", []),
        "console-emails": ("console", "#/mails", []),
        "console-syncthing": ("console", "#/syncthing", []),
    }


class Shooter:
    def __init__(self, browser, demo: Demo, out: Path):
        self.browser, self.demo, self.out = browser, demo, out
        self.pages: dict[str, Page] = {}
        self.problems: list[str] = []
        self.name = ""
        self.loading: set = set()  # demandes en cours

    def page(self, where: str) -> Page:
        """Une page par contexte, connectée au premier usage."""
        if where in self.pages:
            return self.pages[where]
        options: dict = {"viewport": SIZE, "device_scale_factor": 1.5, "locale": "fr-FR", "timezone_id": "Europe/Paris"}
        if where in ("galwin", "install"):
            agent = self.browser.new_page()
            options["user_agent"] = agent.evaluate("navigator.userAgent").replace("Headless", "") + f" GalWin/{VERSION}"
            agent.close()
        if where == "phone":
            options |= {
                "viewport": {"width": 390, "height": 844},
                "device_scale_factor": 2,
                "is_mobile": True,
                "has_touch": True,
            }
        context = self.browser.new_context(**options, reduced_motion="reduce")
        if where in ("galwin", "install"):
            context.add_init_script(
                bridge(**({"setup_status": {**NOTHING, "step": "folders"}} if where == "install" else {}))
            )
        user = {"site": (self.demo.site, "claire"), "console": (self.demo.console, "gestionnaire")}.get(where)
        if user:
            login = {"username": user[1], "password": PASSWORD}
            assert context.request.post(f"{user[0]}/api/auth/login", data=login).ok, f"connexion refusée : {user[1]}"
        page = self.pages[where] = context.new_page()
        page.on("request", self.loading.add)
        page.on("requestfinished", self.loading.discard)
        page.on("requestfailed", self.loading.discard)
        page.on("pageerror", lambda e: self.problems.append(f"{self.name} : {e}"))
        page.on("response", lambda r: r.status >= 500 and self.problems.append(f"{self.name} : {r.status} {r.url}"))
        return page

    def settle(self, page: Page) -> None:
        """Attend la fin des chargements : plus de demande en cours, images affichées, aucune mesure en attente."""
        end, quiet = time.monotonic() + 15, 0
        while quiet < 5:
            page.wait_for_timeout(50)
            quiet = quiet + 1 if not self.loading and page.evaluate(READY) else 0
            if time.monotonic() > end:
                raise TimeoutError("l'écran n'a pas fini de se charger")

    def shoot(self, name: str, where: str, address: str, steps: list[Step]) -> None:
        self.name = name
        page = self.page(where)
        base = {"console": self.demo.console, "galwin": self.demo.galwin, "install": self.demo.galwin}.get(
            where, self.demo.site
        )
        page.goto("about:blank")  # même page, autre adresse : on repart d'un écran neuf
        self.loading.clear()
        page.goto(f"{base}/{address}")
        self.settle(page)
        for step in steps:
            step(page)
            self.settle(page)
        text = page.inner_text("body")
        if str(self.demo.root) in text or Path.home().name.lower() in text.lower():
            self.problems.append(f"{name} : un chemin ou un nom de cette machine est à l'écran")
        image = Image.open(io.BytesIO(page.screenshot(animations="disabled")))
        image.convert("RGB").save(self.out / f"{name}.webp", "WEBP", quality=82, method=4)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("names", nargs="*", help="captures à refaire (toutes par défaut)")
    ap.add_argument("--browser", help="navigateur déjà installé (chrome, msedge) au lieu du Chromium de Playwright")
    ap.add_argument("--out", type=Path, default=ROOT / "docs" / "img")
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    start = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="galadriel-captures-", ignore_cleanup_errors=True) as tmp:
        with Demo(Path(tmp).resolve()) as demo:
            print(f"Démonstration prête ({time.monotonic() - start:.0f} s)", flush=True)
            wanted = captures(demo.ids)
            if unknown := set(a.names) - wanted.keys():
                raise SystemExit(f"capture inconnue : {', '.join(sorted(unknown))}\nexistantes : {', '.join(wanted)}")
            names = a.names or list(wanted)

            def work(windows: bool) -> list[str]:
                """GalWin d'un côté, le site et la console de l'autre : un navigateur chacun."""
                mine = [n for n in names if (wanted[n][0] in ("galwin", "install")) == windows]
                if not mine:
                    return []
                with sync_playwright() as p:
                    browser = p.chromium.launch(channel=a.browser)
                    shooter = Shooter(browser, demo, a.out)
                    for name in mine:
                        try:
                            shooter.shoot(name, *wanted[name])
                            print(f"  {name}", flush=True)
                        except Exception as e:  # noqa: BLE001  (les autres captures restent utiles)
                            shooter.problems.append(f"{name} : {str(e).splitlines()[0]}")
                    browser.close()
                return shooter.problems

            with ThreadPoolExecutor(2) as pool:
                problems = [x for found in pool.map(work, (True, False)) for x in found]
    print(f"{time.monotonic() - start:.0f} s, dans {a.out}")
    for problem in problems:
        print("PROBLÈME", problem, file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
