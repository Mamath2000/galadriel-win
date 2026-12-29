import os

# Avant l'import de cv2 : son moteur DNN avertit à chaque chargement des modèles de visages, sans conséquence.
os.environ["OPENCV_LOG_LEVEL"] = "ERROR"

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from app.atelier.groups import PRESETS
from app.auth.api import COOKIE
from app.auth.passwords import hash_password
from app.config import Settings
from app.db.core import User, UserProfile
from app.duplicates import engine as prints
from app.hub import Served
from app.instance import Instance, InstancePaths
from app.main import create_app
from app.registry import Registry, open_core

PASSWORD = "correct horse battery staple"


INSTANCE = "test"


def inst(app, instance_id: str = INSTANCE) -> Instance:
    """L'instance ouverte par l'application."""
    return served(app, instance_id).instance


def served(app, instance_id: str = INSTANCE) -> Served:
    found = app.state.hub.get(instance_id)
    assert found is not None, f"instance {instance_id} en panne ou inconnue"
    return found


def _operations(app) -> set[tuple[str, str]]:
    return {
        (method.upper(), path)
        for path, item in app.openapi()["paths"].items()
        for method in item
        if method.upper() != "HEAD"
    }


def front_operations(app) -> set[tuple[str, str]]:
    """Routes (méthode, motif) de l'application frontale."""
    return _operations(app)


def instance_operations(app, instance_id: str = INSTANCE) -> set[tuple[str, str]]:
    """Routes de l'application d'une instance."""
    return _operations(served(app, instance_id).app)


def operations(app, instance_id: str = INSTANCE) -> set[tuple[str, str]]:
    """Toutes les routes de l'API."""
    return front_operations(app) | instance_operations(app, instance_id)


def authed(app, profile: str = "owner", username: str | None = None, instance: str = INSTANCE) -> TestClient:
    """Client de test connecté : compte de l'instance créé dans la base commune (sans mot de passe temporaire),
    cookie de session posé."""
    username = username or f"test-{profile}"
    with app.state.core.session() as s:
        user = s.query(User).filter(User.username == username).one_or_none()
        if user is None:
            user = User(
                username=username,
                instance_id=instance,
                profile=UserProfile(profile),
                password_hash=hash_password(PASSWORD),
                must_change_password=False,
            )
            s.add(user)
            s.flush()
    client = TestClient(app)
    client.cookies.set(COOKIE, app.state.auth.open_session(user, "testclient", "pytest"))
    return client


def choose(client: TestClient, lid: str, preset: str = "phone") -> None:
    """Commence la retouche des groupes d'un lot avec un préréglage (homelab#487), sauf si elle l'est déjà."""
    body = {"options": PRESETS[preset].model_dump(), "preset": preset}
    for g in client.get(f"/api/atelier/lots/{lid}").json()["groups"]:
        if not g["started"]:
            r = client.post(f"/api/atelier/groups/{g['id']}/start", json=body)
            assert r.status_code == 200, r.text


def validate(client: TestClient, lid: str) -> int:
    """Valide toutes les photos des groupes d'un lot (homelab#490) ; rend leur nombre."""
    n = 0
    for g in client.get(f"/api/atelier/lots/{lid}").json()["groups"]:
        r = client.post(f"/api/atelier/groups/{g['id']}/check")
        assert r.status_code == 200 and not r.json()["failed"], r.text
        n += r.json()["updated"]
    return n


def open_lot(client: TestClient, lot: str, body: dict | None = None, timeout: float = 30) -> dict:
    """Analyse la boîte d'arrivée et attend la fin de la tâche de fond (homelab#475) : la tâche finie.
    `lot` : le dossier attendu ; `body["kind"]` : préréglage choisi ensuite pour leurs groupes (`choose`)."""
    import time

    r = client.post("/api/atelier/inbox/analyze")
    assert r.status_code == 202, r.text
    job_id = r.json()["id"]
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        job = next(j for j in client.get("/api/atelier/jobs").json()["jobs"] if j["id"] == job_id)
        if not job["running"]:
            if body:
                for lid in job["atelier_lots"]:
                    choose(client, lid, body["kind"])
            return job
        time.sleep(0.02)
    raise AssertionError(f"ouverture trop longue : {job}")


def make_instance(settings: Settings, instance_id: str = INSTANCE) -> InstancePaths:
    """Inscrit une instance au registre (comme la console) et renvoie son arborescence."""
    core = open_core(settings)
    try:
        registry = Registry(core, settings.roots)
        if registry.get(instance_id) is None:
            registry.create(instance_id, f"Instance {instance_id}")
        return registry.paths(instance_id)
    finally:
        core.dispose()


@pytest.fixture(autouse=True)
def _dispose_hubs(monkeypatch):
    """Ferme, après chaque test, les applications qu'il a créées : fils de fond arrêtés, bases fermées. Sans cela,
    chaque test garde ses connexions SQLite ouvertes et la suite dépasse `ulimit -n` (1024) sous Linux."""
    import app.hub

    created: list[app.hub.Hub] = []
    init = app.hub.Hub.__init__

    def record(self, *args, **kwargs):
        init(self, *args, **kwargs)
        created.append(self)

    monkeypatch.setattr(app.hub.Hub, "__init__", record)
    yield
    for hub in created:
        hub.dispose()
        hub.core.dispose()
        hub.geo.dispose()


class NoPrint:
    """Empreintes des doublons (homelab#515), calculées après chaque scan : aucune, et pas de modèle à télécharger."""

    def __init__(self, _models):
        pass

    def vector(self, path):
        return None


@pytest.fixture(autouse=True)
def _no_print_model(monkeypatch):
    monkeypatch.setattr(prints, "load", NoPrint)


@pytest.fixture(autouse=True)
def _no_geonames_download(monkeypatch, tmp_path):
    """Les lieux GeoNames ne sont jamais téléchargés par un test : seuls les fichiers déjà dans le cache servent."""
    monkeypatch.setattr("app.geo.geonames.BASE_URL", (tmp_path / "hors-ligne").as_uri() + "/")


@pytest.fixture
def settings(tmp_path):
    """Configuration d'une instance `test` déjà inscrite au registre, sous `tmp_path`. Rôle `editor` (moteur local de
    GalWin, homelab#509) : toutes les routes ; le serveur (`viewer`) a ses propres tests (`test_viewer.py`)."""
    s = Settings(data=tmp_path / "data", role="editor")
    make_instance(s)
    return s


@pytest.fixture
def paths(settings) -> InstancePaths:
    """Les dossiers de l'instance de test."""
    return InstancePaths.under(settings.roots, INSTANCE)


@pytest.fixture
def client(settings):
    return authed(create_app(settings))


def make_scan(path, size=(1200, 900)):
    """Photo claire inclinée posée sur fond sombre, avec un EXIF « téléphone » à effacer."""
    img = Image.new("RGB", size, (30, 30, 30))
    d = ImageDraw.Draw(img)
    d.polygon([(200, 150), (1000, 200), (950, 750), (150, 700)], fill=(220, 210, 190))
    exif = Image.Exif()
    exif[0x0110] = "Pixel 9"  # Model
    img.save(path, "JPEG", exif=exif)
    return path


def make_linear_dng(path, size=(160, 120)):
    """Petit DNG « Linear Raw » compressé en JPEG XL, comme ceux du Galaxy S25 (neutre de prise de vue bleuté)."""
    import tifffile

    w, h = size
    a = np.zeros((h, w, 3), np.uint16)
    a[...] = (2000, 4000, 2600)
    a[h // 6 : h - h // 6, w // 5 : w - w // 5] = (3000, 6000, 3900)
    tags = [
        (50728, 5, 3, (31, 64, 1, 1, 675, 1024), False),  # AsShotNeutral
        (
            50721,
            10,
            9,
            (871, 1024, -206, 1024, -143, 1024, -466, 1024, 1441, 1024, 24, 1024, -108, 1024, 313, 1024, 419, 1024),
            False,
        ),  # ColorMatrix1
        (50717, 3, 3, (16383,) * 3, False),  # WhiteLevel
        (50714, 3, 3, (0,) * 3, False),  # BlackLevel
    ]
    tifffile.imwrite(path, a, photometric=34892, planarconfig="contig", compression="jpegxl", extratags=tags)
    return path


def make_slide(path, size=(1200, 900), rect=(150, 110, 1050, 790)):
    """Diapositive : image claire (avec un bas sombre) dans un cadre noir."""
    img = Image.new("RGB", size, (18, 16, 18))
    d = ImageDraw.Draw(img)
    x0, y0, x1, y1 = rect
    d.rectangle(rect, fill=(200, 205, 215))
    d.rectangle((x0, y1 - 160, x1, y1), fill=(70, 65, 110))  # zone sombre en bas de l'image
    d.ellipse((500, 300, 700, 500), fill=(120, 90, 80))
    img.save(path, "JPEG", quality=92)
    return path
