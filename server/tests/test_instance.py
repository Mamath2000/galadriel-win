"""Socle « Instance » (homelab#456) : chemins dérivés d'un seul endroit, un verrou d'écriture par bibliothèque."""

from __future__ import annotations

import threading

from PIL import Image

from app.config import Roots
from app.instance import Instance, InstancePaths
from app.library.ops import Request
from app.library.writer import write_lock
from app.main import create_app


def test_paths_live_under_instances_id(paths, settings):
    base = settings.data / "instances" / "test"
    assert paths.library == base / "library" and paths.inbox == settings.data / "inbox" / "test"
    assert paths.root == base
    assert paths.atelier == paths.inbox / ".atelier"  # dans la boîte d'arrivée, visible de Syncthing (homelab#507)
    assert paths.archive == base / "archive" and paths.state == base / "state"
    assert paths.thumbs == base / "state" / "thumbs"
    assert paths.library_previews == paths.state / "library-previews"
    assert paths.atelier_previews == paths.state / "atelier-previews"
    assert paths.recent_places == paths.state / "places.json"
    assert paths.database == paths.state / "galadriel.db"
    assert all(d.is_dir() for d in (paths.library, paths.inbox, paths.atelier, paths.archive, paths.state))


def test_the_app_opens_the_instances_of_the_registry(paths, settings):
    app = create_app(settings)
    (one,) = app.state.hub.all()
    assert one.instance.id == one.auth.instance == "test"
    assert one.instance.paths == paths and one.instance.write_lock is write_lock(paths.library)
    assert one.instance.db is not app.state.core


def test_one_lock_per_library(tmp_path):
    a, b = tmp_path / "a" / "library", tmp_path / "b" / "library"
    assert write_lock(a) is write_lock(a)
    assert write_lock(a) is write_lock(tmp_path / "a" / ".." / "a" / "library")  # même dossier, même verrou
    assert write_lock(a) is not write_lock(b)


def instance(root, name: str) -> Instance:
    inst = Instance.open(root, name)
    paths = inst.paths
    (paths.library / "2020").mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (32, 24), "gray").save(paths.library / "2020" / f"{name}.jpg", "JPEG")
    inst.scanner(make_thumbs=False).scan()
    return inst


def test_a_write_in_one_instance_does_not_block_another(paths, tmp_path):
    one, two = (instance(Roots(tmp_path / "instances", tmp_path / "inbox"), n) for n in ("one", "two"))
    assert one.write_lock is not two.write_lock
    with two.db.session() as s:
        from app.db.models import Folder

        root_id = s.query(Folder.id).filter(Folder.rel_path == "").scalar()
    held = threading.Event()
    release = threading.Event()

    def busy():
        with one.write_lock:  # une longue écriture dans la première instance
            held.set()
            release.wait(10)

    t = threading.Thread(target=busy)
    t.start()
    try:
        assert held.wait(5)
        op = two.ops.run(Request("create_folder", parent=root_id, name="Nouveau"), "bob")
        assert op["status"] == "done" and (two.paths.library / "Nouveau").is_dir()
        assert not (one.paths.library / "Nouveau").exists()
    finally:
        release.set()
        t.join()
    one.db.dispose()
    two.db.dispose()


def test_the_old_inbox_is_taken_over_without_overwriting(paths, settings):
    old = paths.root / "inbox"
    (old / "lot").mkdir(parents=True)
    (old / "lot" / "a.jpg").write_bytes(b"ancien")
    (old / "b.jpg").write_bytes(b"ancien")
    (paths.inbox / "b.jpg").write_bytes(b"nouveau")
    assert paths.migrate_inbox() == 2
    assert not old.exists()
    assert (paths.inbox / "lot" / "a.jpg").read_bytes() == b"ancien"
    assert (paths.inbox / "b.jpg").read_bytes() == b"nouveau"
    assert (paths.inbox / "b (2).jpg").read_bytes() == b"ancien"
    assert paths.migrate_inbox() == 0  # rejouable


def test_the_library_of_one_instance_can_be_redirected(settings, tmp_path, monkeypatch):
    """GALADRIEL_LIBRARY_<ID> (homelab#506) ne vaut que pour l'instance nommée : les autres gardent leur dossier."""
    elsewhere = tmp_path / "Nos Photos"
    monkeypatch.setenv("GALADRIEL_LIBRARY_MA_FAMILLE", str(elsewhere))
    mine = InstancePaths.under(settings.roots, "ma-famille")
    other = InstancePaths.under(settings.roots, "voisins")
    assert mine.library == elsewhere.resolve()
    assert other.library == settings.instances / "voisins" / "library"
    assert mine.atelier == settings.data / "inbox" / "ma-famille" / ".atelier"  # le reste ne bouge pas
    mine.create()
    assert elsewhere.is_dir()
    monkeypatch.setenv("GALADRIEL_LIBRARY_MA_FAMILLE", "  ")
    assert InstancePaths.under(settings.roots, "ma-famille").library == settings.instances / "ma-famille" / "library"


def test_the_atelier_of_one_instance_can_be_redirected(settings, tmp_path, monkeypatch):
    """GALADRIEL_ATELIER_<ID> (homelab#507) : le dossier que Syncthing partage, sur le PC ; les autres instances ne
    bougent pas."""
    elsewhere = tmp_path / "Atelier partagé"
    monkeypatch.setenv("GALADRIEL_ATELIER_MA_FAMILLE", str(elsewhere))
    assert InstancePaths.under(settings.roots, "ma-famille").atelier == elsewhere.resolve()
    other = InstancePaths.under(settings.roots, "voisins")
    assert other.atelier == settings.data / "inbox" / "voisins" / ".atelier"


def test_the_inbox_of_one_instance_can_be_redirected(settings, tmp_path, monkeypatch):
    """GALADRIEL_INBOX_<ID> : le dossier de dépôt choisi à l'installation de GalWin ; l'atelier par défaut le suit, les
    autres instances ne bougent pas."""
    elsewhere = tmp_path / "Photos à trier"
    monkeypatch.setenv("GALADRIEL_INBOX_MA_FAMILLE", str(elsewhere))
    mine = InstancePaths.under(settings.roots, "ma-famille")
    assert mine.inbox == elsewhere.resolve()
    assert mine.atelier == elsewhere.resolve() / ".atelier"
    assert InstancePaths.under(settings.roots, "voisins").inbox == settings.data / "inbox" / "voisins"


def test_the_archive_of_one_instance_can_be_redirected(settings, tmp_path, monkeypatch):
    """GALADRIEL_ARCHIVE_<ID> : le dossier d'archive choisi à l'installation de GalWin ; les autres instances ne
    bougent pas."""
    elsewhere = tmp_path / "Archive des originaux"
    monkeypatch.setenv("GALADRIEL_ARCHIVE_MA_FAMILLE", str(elsewhere))
    assert InstancePaths.under(settings.roots, "ma-famille").archive == elsewhere.resolve()
    assert InstancePaths.under(settings.roots, "voisins").archive == settings.instances / "voisins" / "archive"


def test_the_former_atelier_is_taken_over_whole_and_never_merged(settings, caplog):
    """L'atelier d'avant homelab#507 (`instances/<id>/atelier`) est renommé d'un bloc ; si le nouveau a déjà un
    contenu, rien ne bouge et l'ancien reste utilisé."""
    paths = InstancePaths.under(settings.roots, "reprise")
    old = paths.root / "atelier"
    (old / "lot").mkdir(parents=True)
    (old / "plan.json").write_text("{}", encoding="utf-8")
    (old / "lot" / "a.jpg").write_bytes(b"a")
    assert paths.migrate_atelier() == paths
    assert not old.exists() and (paths.atelier / "lot" / "a.jpg").read_bytes() == b"a"
    assert paths.migrate_atelier() == paths  # rejouable

    (old / "lot").mkdir(parents=True)
    (old / "lot" / "b.jpg").write_bytes(b"b")
    kept = paths.migrate_atelier()
    assert kept.atelier == old and (old / "lot" / "b.jpg").is_file() and (paths.atelier / "plan.json").is_file()
    assert "ont tous deux un contenu" in caplog.text
