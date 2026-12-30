"""Opérations sur les fichiers de la bibliothèque (homelab#421, #422, #423) : dossiers, ordre, corbeille, annulation,
et ce qui se passe quand ça tourne mal (collision, panne au milieu, arrêt brutal, fichier modifié depuis)."""

import json
import os
from pathlib import Path

import pytest
from conftest import authed, inst
from PIL import Image
from sqlalchemy import select

from app.db.models import Favorite, Folder, LibraryOp, OpStatus, Photo
from app.library import Scanner, thumbs
from app.library import ops as ops_mod
from app.library.exiftool import run_once
from app.library.ops import TRASH, LibraryOps, OpBusy, OpError, Request, check_name
from app.library.writer import write_lock
from app.main import create_app
from app.metadata import exiftool_available

pytestmark = pytest.mark.skipif(not exiftool_available(), reason="exiftool absent")

PLAGE = "1987/1987-07-14 - Plage"
MONT = "1987/1987-08 - Montagne"
XMP = """<?xpacket begin='' id='W5M0MpCehiHzreSzNTczkc9d'?>
<x:xmpmeta xmlns:x='adobe:ns:meta/'><rdf:RDF xmlns:rdf='http://www.w3.org/1999/02/22-rdf-syntax-ns#'>
<rdf:Description rdf:about='' xmlns:dc='http://purl.org/dc/elements/1.1/'><dc:subject><rdf:Bag>
<rdf:li>plage</rdf:li></rdf:Bag></dc:subject></rdf:Description></rdf:RDF></x:xmpmeta><?xpacket end='w'?>"""


def jpeg(path: Path, color=(120, 90, 60)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 48), color).save(path, "JPEG")
    return path


@pytest.fixture
def lib(paths, settings):
    root = paths.library
    jpeg(root / PLAGE / "1987-07-14 - Plage - 001.jpg")
    (root / PLAGE / "1987-07-14 - Plage - 001.dng").write_bytes(b"raw")
    (root / PLAGE / "1987-07-14 - Plage - 001.xmp").write_text(XMP)
    jpeg(root / PLAGE / "1987-07-14 - Plage - 002.jpg", (10, 20, 30))
    jpeg(root / PLAGE / "IMG_9.jpg", (200, 10, 10))
    (root / PLAGE / "IMG_9.MOV").write_bytes(b"video")
    (root / PLAGE / "notes.txt").write_text("notes")
    jpeg(root / PLAGE / "Sous" / "s1.jpg")
    jpeg(root / MONT / "1987-08 - Montagne - 001.jpg")
    jpeg(root / "vrac" / "a.jpg")
    app = create_app(settings)
    Scanner(inst(app).db, root, paths.thumbs).scan()
    with inst(app).db.session() as s:
        first = s.scalar(select(Photo).where(Photo.rel_path == f"{PLAGE}/1987-07-14 - Plage - 001.jpg"))
        s.add(Favorite(photo_id=first.id))
    return app


def files(root: Path) -> set[str]:
    """Tous les fichiers sous la bibliothèque (corbeille comprise), relatifs, sans le `.ppignore` de `.galadriel`."""
    return {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()} - {".galadriel/.ppignore"}


def index(app) -> dict[str, str]:
    with inst(app).db.session() as s:
        return {p.rel_path: p.uid for p in s.scalars(select(Photo))}


def folder_id(app, rel: str) -> int:
    with inst(app).db.session() as s:
        return s.scalar(select(Folder.id).where(Folder.rel_path == rel))


def uid(app, rel: str) -> str:
    return index(app)[rel]


def fav_paths(app) -> set[str]:
    with inst(app).db.session() as s:
        return set(s.scalars(select(Photo.rel_path).join(Favorite, Favorite.photo_id == Photo.id)))


def ops(app) -> LibraryOps:
    return inst(app).ops


def snapshot(app, paths):
    return files(paths.library), index(app), fav_paths(app)


# --- noms -------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("bad", ["", " ", ".cache", "a/b", "a\\b", "x:y", 'q"', "fin.", "a" * 201, "nul\x00x"])
def test_folder_names_are_checked(bad):
    with pytest.raises(OpError):
        check_name(bad)


def test_folder_name_spaces_are_normalized():
    assert check_name("  Été   1987 ") == "Été 1987"


# --- renommer un dossier (#421) --------------------------------------------------------------------------------


def test_rename_folder_renames_its_photos_and_keeps_favorites_tags_and_thumbs(paths, lib, settings):
    root = paths.library
    before = snapshot(lib, paths)
    old_uid = uid(lib, f"{PLAGE}/1987-07-14 - Plage - 001.jpg")
    req = Request("rename_folder", folder=folder_id(lib, PLAGE), name="1987-07-14 - Plage de Quiberon")
    preview = ops(lib).preview(req)
    assert preview["ok"] and preview["renamed"] == 2 and preview["files"] == 4  # 2 JPEG, le RAW, le XMP
    assert before == snapshot(lib, paths)  # l'aperçu ne touche à rien

    op = ops(lib).run(req, "alice")
    new = "1987/1987-07-14 - Plage de Quiberon"
    on_disk = files(root)
    assert {
        f"{new}/1987-07-14 - Plage de Quiberon - 001.jpg",
        f"{new}/1987-07-14 - Plage de Quiberon - 001.dng",
        f"{new}/1987-07-14 - Plage de Quiberon - 001.xmp",
        f"{new}/1987-07-14 - Plage de Quiberon - 002.jpg",
        f"{new}/IMG_9.jpg",  # hors convention : nom gardé
        f"{new}/IMG_9.MOV",
        f"{new}/notes.txt",
        f"{new}/Sous/s1.jpg",
    } <= on_disk
    assert not any(f.startswith(PLAGE + "/") for f in on_disk)

    idx = index(lib)
    rel = f"{new}/1987-07-14 - Plage de Quiberon - 001.jpg"
    assert rel in idx and f"{new}/Sous/s1.jpg" in idx and f"{PLAGE}/IMG_9.jpg" not in idx
    with inst(lib).db.session() as s:
        p = s.scalar(select(Photo).where(Photo.rel_path == rel))
        assert p.raw_path == f"{new}/1987-07-14 - Plage de Quiberon - 001.dng"
        assert [t.name for t in p.tags] == ["plage"]  # le XMP annexe a suivi
        assert "quiberon" in p.search_text
        assert s.scalar(select(Folder.name).where(Folder.rel_path == new)) == "1987-07-14 - Plage de Quiberon"
        assert s.scalar(select(Folder.id).where(Folder.rel_path == PLAGE)) is None
    assert fav_paths(lib) == {rel}  # le favori a suivi
    assert thumbs.has_thumbs(paths.thumbs, idx[rel]) and not thumbs.has_thumbs(paths.thumbs, old_uid)
    assert op["status"] == "done" and op["user"] == "alice" and op["undoable"]


def test_undo_of_a_rename_restores_files_index_and_thumbs(paths, lib, settings):
    before = snapshot(lib, paths)
    op = ops(lib).run(Request("rename_folder", folder=folder_id(lib, PLAGE), name="Autre nom"), "alice")
    assert ops(lib).undo_preview(op["id"])["ok"]
    undo = ops(lib).undo(op["id"], "alice")
    assert undo["kind"] == "undo" and undo["undo_of"] == op["id"]
    assert snapshot(lib, paths) == before
    for u in before[1].values():
        assert thumbs.has_thumbs(paths.thumbs, u)
    with inst(lib).db.session() as s:
        assert s.get(LibraryOp, op["id"]).status is OpStatus.UNDONE
    again = ops(lib).undo_preview(op["id"])
    assert not again["ok"] and "déjà annulée" in again["problems"][0]
    assert not ops(lib).undo_preview(undo["id"])["ok"]  # une annulation ne s'annule pas


def test_rename_to_an_existing_name_is_refused_and_changes_nothing(paths, lib, settings):
    before = snapshot(lib, paths)
    req = Request("rename_folder", folder=folder_id(lib, PLAGE), name="1987-08 - montagne")  # casse différente
    preview = ops(lib).preview(req)
    assert not preview["ok"] and "existe déjà" in preview["errors"][0]
    with pytest.raises(OpError):
        ops(lib).run(req, "alice")
    assert snapshot(lib, paths) == before
    with inst(lib).db.session() as s:
        assert s.scalar(select(LibraryOp)) is None  # refusée avant d'être journalisée


def test_the_root_cannot_be_renamed_moved_or_deleted(lib):
    root = folder_id(lib, "")
    for req in (
        Request("rename_folder", folder=root, name="x"),
        Request("move_folder", folder=root, parent=folder_id(lib, "vrac")),
        Request("delete_folder", folder=root),
    ):
        with pytest.raises(OpError):
            ops(lib).preview(req)


# --- déplacer et fusionner ------------------------------------------------------------------------------------


def test_move_folder_and_refuse_moving_into_itself(lib, settings):
    bad = ops(lib).preview(Request("move_folder", folder=folder_id(lib, "1987"), parent=folder_id(lib, PLAGE)))
    assert not bad["ok"]
    op = ops(lib).run(Request("move_folder", folder=folder_id(lib, PLAGE), parent=folder_id(lib, "vrac")), None)
    moved = "vrac/1987-07-14 - Plage"
    assert op["target"] == moved
    assert f"{moved}/1987-07-14 - Plage - 001.jpg" in index(lib)  # nom du dossier inchangé : photos aussi
    assert f"{moved}/Sous/s1.jpg" in index(lib)
    with inst(lib).db.session() as s:
        f = s.scalar(select(Folder).where(Folder.rel_path == moved))
        assert f.parent_id == folder_id(lib, "vrac")


def test_merge_renumbers_moves_everything_and_removes_the_source(paths, lib, settings):
    before = snapshot(lib, paths)
    req = Request("merge_folders", folder=folder_id(lib, MONT), into=folder_id(lib, PLAGE))
    assert ops(lib).preview(req)["ok"]
    op = ops(lib).run(req, "alice")
    assert f"{PLAGE}/1987-07-14 - Plage - 003.jpg" in index(lib)  # après le 002
    assert not (paths.library / MONT).exists() and folder_id(lib, MONT) is None
    ops(lib).undo(op["id"], "alice")
    assert snapshot(lib, paths) == before
    assert folder_id(lib, MONT) is not None


def test_merge_refuses_a_subfolder_collision(paths, lib, settings):
    jpeg(paths.library / MONT / "Sous" / "x.jpg")
    Scanner(inst(lib).db, paths.library, paths.thumbs).scan()
    preview = ops(lib).preview(Request("merge_folders", folder=folder_id(lib, MONT), into=folder_id(lib, PLAGE)))
    assert not preview["ok"] and "Sous" in preview["errors"][0]


def test_move_photos_into_another_folder(paths, lib, settings):
    u = uid(lib, f"{PLAGE}/1987-07-14 - Plage - 002.jpg")
    i9 = uid(lib, f"{PLAGE}/IMG_9.jpg")
    ops(lib).run(Request("move_photos", uids=[u, i9], into=folder_id(lib, MONT)), "alice")
    idx = index(lib)
    assert f"{MONT}/1987-08 - Montagne - 002.jpg" in idx and f"{MONT}/IMG_9.jpg" in idx
    assert (paths.library / MONT / "IMG_9.MOV").is_file()  # la vidéo du même nom a suivi


# --- corbeille et restauration (#423) --------------------------------------------------------------------------------


def test_delete_folder_goes_to_the_trash_and_undo_restores_with_favorites(paths, lib, settings):
    before = snapshot(lib, paths)
    op = ops(lib).run(Request("delete_folder", folder=folder_id(lib, PLAGE)), "alice")
    assert not (paths.library / PLAGE).exists()
    trashed = [f for f in files(paths.library) if f.startswith(TRASH + "/")]
    assert (paths.library / ".galadriel" / ".ppignore").read_text() == "*\n"  # PhotoPrism ignore la corbeille
    assert any(f.endswith("1987-07-14 - Plage - 001.dng") for f in trashed)
    assert not any(r.startswith(PLAGE) for r in index(lib)) and fav_paths(lib) == set()
    assert op["trash_until"] is None and op["photos"] == 4  # 001, 002, IMG_9 et Sous/s1
    # le scan ne voit pas la corbeille
    Scanner(inst(lib).db, paths.library, paths.thumbs).scan()
    assert not any(TRASH in r for r in index(lib))

    ops(lib).undo(op["id"], "alice")
    files_after, idx_after, favs_after = snapshot(lib, paths)
    assert {f for f in files_after if not f.startswith(TRASH)} == before[0]
    assert idx_after == before[1] and favs_after == before[2]


def test_delete_photos_and_restore(paths, lib, settings):
    rel = f"{PLAGE}/1987-07-14 - Plage - 001.jpg"
    op = ops(lib).run(Request("delete_photos", uids=[uid(lib, rel)]), "alice")
    assert rel not in index(lib)
    assert not (paths.library / PLAGE / "1987-07-14 - Plage - 001.dng").exists()  # le RAW part avec
    ops(lib).undo(op["id"], "alice")
    assert rel in index(lib) and fav_paths(lib) == {rel}


def test_expired_trash_is_emptied_and_the_deletion_can_no_longer_be_undone(paths, lib, settings):
    op = ops(lib).run(Request("delete_folder", folder=folder_id(lib, "vrac")), "alice")
    inst(lib).ops.trash_days = 0
    with inst(lib).db.session() as s:
        s.get(LibraryOp, op["id"]).created_at = ops_mod.now().replace(year=2000)
    assert ops(lib).purge() == 1
    assert not any(f.startswith(TRASH) for f in files(paths.library))
    check = ops(lib).undo_preview(op["id"])
    assert not check["ok"] and "corbeille vidée" in check["problems"][0]


# --- ordre des photos (#422) ----------------------------------------------------------------------------------------


def test_reorder_renumbers_in_the_given_order_and_undo_restores_the_names(paths, lib, settings):
    before = snapshot(lib, paths)
    direct = [
        uid(lib, f"{PLAGE}/IMG_9.jpg"),
        uid(lib, f"{PLAGE}/1987-07-14 - Plage - 002.jpg"),
        uid(lib, f"{PLAGE}/1987-07-14 - Plage - 001.jpg"),
    ]
    preview = ops(lib).preview(Request("reorder", folder=folder_id(lib, PLAGE), uids=direct))
    assert preview["files"] == 5  # IMG_9 et sa vidéo, 001 avec son RAW et son XMP : une fois chacun
    op = ops(lib).run(Request("reorder", folder=folder_id(lib, PLAGE), uids=direct), "alice")
    assert op["files"] == 5
    on_disk = files(paths.library)
    assert {
        f"{PLAGE}/1987-07-14 - Plage - 001.jpg",
        f"{PLAGE}/1987-07-14 - Plage - 001.MOV",  # ex IMG_9 et sa vidéo
        f"{PLAGE}/1987-07-14 - Plage - 002.jpg",
        f"{PLAGE}/1987-07-14 - Plage - 003.jpg",
        f"{PLAGE}/1987-07-14 - Plage - 003.dng",  # ex 001 avec son RAW et son XMP
        f"{PLAGE}/1987-07-14 - Plage - 003.xmp",
    } <= on_disk
    assert not any(".galadriel-ordre" in f for f in on_disk)
    assert fav_paths(lib) == {f"{PLAGE}/1987-07-14 - Plage - 003.jpg"}
    ops(lib).undo(op["id"], "alice")
    assert snapshot(lib, paths) == before


def test_swapping_two_names_and_undoing_it(paths, lib, settings):
    """001 et 002 échangent leur nom : l'annulation doit passer par des noms libérés au fil de l'eau."""
    root = paths.library
    jpeg(root / "swap" / "swap - 001.jpg", (1, 1, 1))
    jpeg(root / "swap" / "swap - 002.jpg", (250, 250, 250))
    Scanner(inst(lib).db, root, paths.thumbs).scan()
    before = snapshot(lib, paths)
    first, second = uid(lib, "swap/swap - 001.jpg"), uid(lib, "swap/swap - 002.jpg")
    op = ops(lib).run(Request("reorder", folder=folder_id(lib, "swap"), uids=[second, first]), "alice")
    with Image.open(root / "swap" / "swap - 001.jpg") as im:
        assert im.getpixel((0, 0))[0] > 200  # l'ancienne 002 est devenue 001
    assert ops(lib).undo_preview(op["id"])["ok"]
    ops(lib).undo(op["id"], "alice")
    assert snapshot(lib, paths) == before


def test_thumbnails_follow_photos_that_swap_names(paths, lib, settings):
    """Même adresse, autre photo : aucune miniature perdue ni attribuée à l'autre, et plus d'image préparée périmée."""
    root = paths.library
    jpeg(root / "swap" / "swap - 001.jpg", (1, 1, 1))
    jpeg(root / "swap" / "swap - 002.jpg", (250, 250, 250))
    Scanner(inst(lib).db, root, paths.thumbs).scan()
    first, second = uid(lib, "swap/swap - 001.jpg"), uid(lib, "swap/swap - 002.jpg")
    stale = ops(lib).previews / first[:2] / f"{first}-sans-gps.jpg"
    jpeg(stale)

    def bright(photo: str) -> list[bool]:
        out = []
        for size in thumbs.SIZES:
            with Image.open(thumbs.thumb_path(paths.thumbs, photo, size)) as im:
                out.append(im.convert("L").getpixel((0, 0)) > 128)
        return out

    assert bright(first) == [False, False] and bright(second) == [True, True]
    op = ops(lib).run(Request("reorder", folder=folder_id(lib, "swap"), uids=[second, first]), "alice")
    assert bright(first) == [True, True] and bright(second) == [False, False]
    assert not stale.exists()
    ops(lib).undo(op["id"], "alice")
    assert bright(first) == [False, False] and bright(second) == [True, True]


def test_chained_operations_are_undone_in_reverse_order(paths, lib, settings):
    before = snapshot(lib, paths)
    a = ops(lib).run(Request("rename_folder", folder=folder_id(lib, MONT), name="Alpes"), "alice")
    b = ops(lib).run(Request("rename_folder", folder=folder_id(lib, "1987/Alpes"), name="Pyrénées"), "alice")
    blocked = ops(lib).undo_preview(a["id"])
    assert not blocked["ok"] and "n'existe plus" in blocked["problems"][0]  # annuler d'abord la suivante
    ops(lib).undo(b["id"], "alice")
    ops(lib).undo(a["id"], "alice")
    assert snapshot(lib, paths) == before


def test_reorder_needs_every_photo_of_the_folder_once(lib):
    one = uid(lib, f"{PLAGE}/IMG_9.jpg")
    assert not ops(lib).preview(Request("reorder", folder=folder_id(lib, PLAGE), uids=[one]))["ok"]
    assert not ops(lib).preview(Request("reorder", folder=folder_id(lib, PLAGE), uids=[one, one, one]))["ok"]


# --- quand ça tourne mal ------------------------------------------------------------------------------------------


def test_a_failure_in_the_middle_puts_every_file_back(paths, lib, settings, monkeypatch):
    before = snapshot(lib, paths)
    real = ops_mod.Executor.do
    calls = {"n": 0}

    def flaky(self, kind, src, dst):
        calls["n"] += 1
        if calls["n"] == 3:
            raise OSError("disque plein")
        return real(self, kind, src, dst)

    monkeypatch.setattr(ops_mod.Executor, "do", flaky)
    with pytest.raises(OpError, match="disque plein"):
        ops(lib).run(Request("rename_folder", folder=folder_id(lib, PLAGE), name="Nouveau"), "alice")
    assert snapshot(lib, paths) == before
    with inst(lib).db.session() as s:
        op = s.scalar(select(LibraryOp))
        assert op.status is OpStatus.FAILED and "disque plein" in op.error


def test_an_index_failure_puts_every_file_back(paths, lib, settings, monkeypatch):
    before = snapshot(lib, paths)

    def broken(self, idx, reverse):
        raise RuntimeError("base verrouillée")

    monkeypatch.setattr(ops_mod.Index, "apply", broken)
    with pytest.raises(OpError, match="base verrouillée"):
        ops(lib).run(Request("merge_folders", folder=folder_id(lib, MONT), into=folder_id(lib, PLAGE)), "alice")
    assert snapshot(lib, paths) == before


def test_an_interrupted_operation_is_undone_at_the_next_start(paths, lib, settings, monkeypatch):
    before = snapshot(lib, paths)

    def crash(self, idx, reverse):
        raise KeyboardInterrupt  # arrêt brutal : ni retour en arrière ni statut « échouée »

    monkeypatch.setattr(ops_mod.Index, "apply", crash)
    with pytest.raises(KeyboardInterrupt):
        ops(lib).run(Request("rename_folder", folder=folder_id(lib, PLAGE), name="Coupé"), "alice")
    lock = write_lock(paths.library)
    lock.release() if lock.locked() else None
    assert (paths.library / "1987" / "Coupé").is_dir()  # à moitié fait
    monkeypatch.undo()
    restarted = create_app(settings)  # au démarrage : reprise
    assert snapshot(restarted, paths) == before
    with inst(restarted).db.session() as s:
        op = s.scalar(select(LibraryOp))
        assert op.status is OpStatus.FAILED and "interrompue" in op.error


def test_undo_is_refused_when_a_file_changed_since(paths, lib, settings):
    op = ops(lib).run(Request("rename_folder", folder=folder_id(lib, MONT), name="Alpes"), "alice")
    target = paths.library / "1987" / "Alpes" / "Alpes - 001.jpg"
    target.write_bytes(target.read_bytes() + b"\0")  # modifié après l'opération
    os.utime(target, ns=(1, 1))
    check = ops(lib).undo_preview(op["id"])
    assert not check["ok"] and "modifié depuis" in check["problems"][0]
    with pytest.raises(OpError):
        ops(lib).undo(op["id"], "alice")
    assert target.is_file()


def test_undo_is_refused_when_the_old_name_is_taken_again(paths, lib, settings):
    op = ops(lib).run(Request("rename_folder", folder=folder_id(lib, MONT), name="Alpes"), "alice")
    (paths.library / MONT).mkdir()
    assert not ops(lib).undo_preview(op["id"])["ok"]


def test_one_operation_at_a_time(paths, lib, settings):
    lock = write_lock(paths.library)
    lock.acquire()
    try:
        with pytest.raises(OpBusy):
            ops(lib).run(Request("create_folder", parent=folder_id(lib, ""), name="Nouveau"), "alice")
    finally:
        lock.release()


def test_a_created_folder_stays_in_the_index_after_a_scan_and_undo_removes_it(paths, lib, settings):
    op = ops(lib).run(Request("create_folder", parent=folder_id(lib, "1987"), name="1987-12 - Noël"), "alice")
    assert op["target"] == "1987/1987-12 - Noël"
    Scanner(inst(lib).db, paths.library, paths.thumbs).scan()
    assert folder_id(lib, "1987/1987-12 - Noël") is not None  # vide mais présent sur disque
    ops(lib).undo(op["id"], "alice")
    assert not (paths.library / "1987" / "1987-12 - Noël").exists()
    assert folder_id(lib, "1987/1987-12 - Noël") is None


# --- API ------------------------------------------------------------------------------------------------------------


def test_api_preview_run_history_and_undo(lib, settings):
    c = authed(lib)
    body = {"kind": "rename_folder", "folder": folder_id(lib, MONT), "name": "Alpes"}
    assert c.post("/api/library/ops/preview", json=body).json()["ok"]
    op = c.post("/api/library/ops", json=body).json()
    assert op["status"] == "done" and op["user"] == "test-owner" and op["target_id"] == folder_id(lib, "1987/Alpes")
    hist = c.get("/api/library/ops", params={"folder": folder_id(lib, "1987/Alpes")}).json()
    assert [h["id"] for h in hist] == [op["id"]]
    assert c.get("/api/library/ops", params={"folder": folder_id(lib, "vrac")}).json() == []
    p = uid(lib, "1987/Alpes/Alpes - 001.jpg")
    assert [h["id"] for h in c.get("/api/library/ops", params={"photo": p}).json()] == [op["id"]]
    assert c.post(f"/api/library/ops/{op['id']}/undo/preview").json()["ok"]
    assert c.post(f"/api/library/ops/{op['id']}/undo").json()["kind"] == "undo"
    bad = c.post("/api/library/ops", json={**body, "folder": folder_id(lib, PLAGE), "name": "1987-08 - Montagne"})
    assert bad.status_code == 422 and "existe déjà" in bad.json()["detail"]
    assert c.post("/api/library/ops", json={"kind": "nimporte"}).status_code == 422


def test_api_direct_photos_of_a_folder(lib):
    c = authed(lib)
    got = c.get("/api/library/photos", params={"folder": folder_id(lib, PLAGE), "direct": True, "sort": "name"})
    want = [
        uid(lib, f"{PLAGE}/{n}") for n in ("1987-07-14 - Plage - 001.jpg", "1987-07-14 - Plage - 002.jpg", "IMG_9.jpg")
    ]
    assert [i["uid"] for i in got.json()["items"]] == want  # sans Sous/s1.jpg


def test_an_operator_bins_and_restores(lib):
    operator = authed(lib, "operator")
    target = folder_id(lib, "vrac")
    r = operator.post("/api/library/ops", json={"kind": "delete_folder", "folder": target})
    assert r.status_code == 200, r.text
    assert operator.get("/api/library/ops").json()
    assert operator.post(f"/api/library/ops/{r.json()['id']}/undo").status_code == 200
    assert folder_id(lib, "vrac")


def test_history_is_not_for_readers(lib):
    viewer = authed(lib, "reader")
    assert viewer.get("/api/library/ops").status_code == 403
    assert viewer.post("/api/library/ops/preview", json={"kind": "delete_folder", "folder": 1}).status_code == 403


def test_journal_data_keeps_what_undo_needs(lib):
    op = ops(lib).run(Request("delete_folder", folder=folder_id(lib, "vrac")), "alice")
    with inst(lib).db.session() as s:
        data = json.loads(s.get(LibraryOp, op["id"]).data)
    assert data["deleted"]["photos"] == ["vrac/a.jpg"] and data["deleted"]["trash"]


# --- modifications de métadonnées (#423) ------------------------------------------------------------------------------


def read(path: Path, *tags: str) -> dict:

    out = run_once(["-j", "-G1", *(f"-{t}" for t in tags), str(path)])
    row = json.loads(out.decode("utf-8"))[0]
    row.pop("SourceFile")
    return row


def test_editing_date_place_and_description_is_journaled_and_undone_in_the_file(paths, lib, settings):
    c = authed(lib)
    rel = f"{PLAGE}/1987-07-14 - Plage - 002.jpg"
    u = uid(lib, rel)
    path = paths.library / rel
    before_file = read(path, "XMP:all", "EXIF:all")
    before = c.get(f"/api/library/photos/{u}").json()

    r = c.patch(f"/api/library/photos/{u}", json={"date": "1990-05", "place": "Quiberon", "description": "Le port"})
    assert r.status_code == 200 and r.json()["place"] == "Quiberon"
    op = c.get("/api/library/ops", params={"photo": u}).json()[0]
    assert op["kind"] == "edit" and op["undoable"] and "la date, le lieu, la description" in op["summary"]

    assert c.post(f"/api/library/ops/{op['id']}/undo").status_code == 200
    after = c.get(f"/api/library/photos/{u}").json()
    for key in ("taken_at", "precision", "date_source", "place", "description"):
        assert after[key] == before[key], key
    assert read(path, "XMP:all", "EXIF:all") == before_file  # le fichier lui-même est revenu


def test_adding_tags_into_a_sidecar_and_undoing(paths, lib, settings):
    c = authed(lib)
    rel = f"{PLAGE}/1987-07-14 - Plage - 001.jpg"
    u = uid(lib, rel)
    side = paths.library / PLAGE / "1987-07-14 - Plage - 001.xmp"
    r = c.post("/api/library/tags/apply", json={"uids": [u], "add": [{"name": "Soleil", "category": "theme"}]})
    assert r.json()["updated"] == 1
    assert read(side, "XMP-dc:Subject")["XMP-dc:Subject"] == ["plage", "Soleil"]
    op = c.get("/api/library/ops", params={"photo": u}).json()[0]
    assert op["kind"] == "edit" and "+Soleil" in op["summary"]
    c.post(f"/api/library/ops/{op['id']}/undo")
    assert read(side, "XMP-dc:Subject")["XMP-dc:Subject"] == "plage"
    assert [t["name"] for t in c.get(f"/api/library/photos/{u}").json()["tags"]] == ["plage"]


def test_undoing_a_tag_removal_puts_the_tag_back(paths, lib, settings):
    c = authed(lib)
    u = uid(lib, "vrac/a.jpg")
    tag = [{"name": "été", "category": "theme"}]
    c.post("/api/library/tags/apply", json={"uids": [u], "add": tag})
    c.post("/api/library/tags/apply", json={"uids": [u], "remove": tag})
    op = c.get("/api/library/ops").json()[0]
    assert c.post(f"/api/library/ops/{op['id']}/undo").status_code == 200
    assert read(paths.library / "vrac/a.jpg", "XMP-dc:Subject")["XMP-dc:Subject"] == "été"
    assert [t["name"] for t in c.get(f"/api/library/photos/{u}").json()["tags"]] == ["été"]


def test_an_old_tag_removal_without_its_values_is_not_undone(lib, settings):
    """Avant la correction, un retrait était noté sous `XMP-dc:Subject-`, sans valeur : l'annuler ne ferait rien."""
    c = authed(lib)
    u = uid(lib, "vrac/a.jpg")
    tag = [{"name": "été", "category": "theme"}]
    c.post("/api/library/tags/apply", json={"uids": [u], "add": tag})
    c.post("/api/library/tags/apply", json={"uids": [u], "remove": tag})
    op = c.get("/api/library/ops").json()[0]
    with inst(lib).db.session() as s:
        row = s.get(LibraryOp, op["id"])
        data = json.loads(row.data)
        snap = data["edit"]["vrac/a.jpg"]
        snap.update(tags=[f"{t}-" for t in snap["tags"]], values={}, after={})
        row.data = json.dumps(data)
    check = c.post(f"/api/library/ops/{op['id']}/undo/preview").json()
    assert not check["ok"] and "à remettre à la main" in check["problems"][0]
    assert c.post(f"/api/library/ops/{op['id']}/undo").status_code == 422
    assert c.get("/api/library/ops").json()[0]["status"] == "done"  # pas marquée annulée


def test_folder_tags_are_journaled_as_one_operation(lib):
    c = authed(lib)
    c.post(
        "/api/library/tags/apply", json={"folder": folder_id(lib, PLAGE), "add": [{"name": "été", "category": "theme"}]}
    )
    op = c.get("/api/library/ops").json()[0]
    assert op["kind"] == "edit" and op["photos"] == 4 and "du dossier" in op["summary"]
    assert c.post(f"/api/library/ops/{op['id']}/undo").status_code == 200
    with inst(lib).db.session() as s:
        assert "été" not in {t.name for p in s.scalars(select(Photo)) for t in p.tags}


def test_an_edit_is_undone_only_while_its_fields_keep_their_value(lib, settings):
    c = authed(lib)
    u = uid(lib, "vrac/a.jpg")
    c.patch(f"/api/library/photos/{u}", json={"place": "Brest"})
    first = c.get("/api/library/ops").json()[0]
    c.patch(f"/api/library/photos/{u}", json={"place": "Morlaix"})
    check = c.post(f"/api/library/ops/{first['id']}/undo/preview").json()
    assert not check["ok"] and "modifié depuis" in check["problems"][0]
    second = c.get("/api/library/ops").json()[0]
    assert c.post(f"/api/library/ops/{second['id']}/undo").status_code == 200
    # les champs ont retrouvé la valeur que leur avait donnée la première : elle s'annule à son tour
    assert c.post(f"/api/library/ops/{first['id']}/undo").status_code == 200
    assert c.get(f"/api/library/photos/{u}").json()["place"] is None


def test_an_edit_follows_a_later_rename_only_by_refusing(lib, settings):
    """Une modification puis un renommage du dossier : la modification ne s'annule plus (le fichier a bougé) tant que
    le renommage n'est pas annulé."""
    c = authed(lib)
    u = uid(lib, f"{MONT}/1987-08 - Montagne - 001.jpg")
    c.patch(f"/api/library/photos/{u}", json={"place": "Chamonix"})
    edit = c.get("/api/library/ops").json()[0]
    rename = ops(lib).run(Request("rename_folder", folder=folder_id(lib, MONT), name="Alpes"), "alice")
    assert not ops(lib).undo_preview(edit["id"])["ok"]
    ops(lib).undo(rename["id"], "alice")
    assert ops(lib).undo_preview(edit["id"])["ok"]


def test_rotate_and_mirror_write_the_orientation_only_and_remake_thumbs(paths, lib, settings):
    """Éditeur de photo (maquette 13) : rotation et miroir par l'orientation EXIF, pixels intacts, miniatures refaites,
    annulables depuis l'historique."""
    c = authed(lib)
    rel = f"{PLAGE}/1987-07-14 - Plage - 002.jpg"
    u = uid(lib, rel)
    path = paths.library / rel
    pixels = path.read_bytes()
    assert (c.get(f"/api/library/photos/{u}").json()["width"], c.get(f"/api/library/photos/{u}").json()["height"]) == (
        64,
        48,
    )

    d = c.patch(f"/api/library/photos/{u}", json={"rotate": 90}).json()
    assert read(path, "Orientation") == {"IFD0:Orientation": "Rotate 90 CW"}
    assert (d["width"], d["height"]) == (48, 64)  # dimensions affichées
    with Image.open(thumbs.thumb_path(paths.thumbs, u, min(thumbs.SIZES))) as t:
        assert t.height > t.width  # miniature refaite, portrait
    assert path.read_bytes() != pixels  # seul le EXIF a changé : les pixels restent à 64 × 48
    with Image.open(path) as im:
        assert im.size == (64, 48)

    # relatif à l'état actuel : un miroir seul ne rajoute pas de rotation
    c.patch(f"/api/library/photos/{u}", json={"flip": True})
    op = c.get("/api/library/ops", params={"photo": u}).json()[0]
    assert "l'orientation" in op["summary"]
    assert c.post(f"/api/library/ops/{op['id']}/undo").status_code == 200
    d = c.get(f"/api/library/photos/{u}").json()
    assert (d["width"], d["height"]) == (48, 64)
    first = c.get("/api/library/ops", params={"photo": u}).json()
    rot = [o for o in first if o["kind"] == "edit" and o["undoable"]][0]
    assert c.post(f"/api/library/ops/{rot['id']}/undo").status_code == 200
    d = c.get(f"/api/library/photos/{u}").json()
    assert (d["width"], d["height"]) == (64, 48)
    with Image.open(thumbs.thumb_path(paths.thumbs, u, min(thumbs.SIZES))) as t:
        assert t.width > t.height  # miniature remise d'équerre par l'annulation


def test_rotation_is_refused_for_a_photo_with_a_sidecar_and_gps_can_be_set(lib, settings):
    c = authed(lib)
    u = uid(lib, f"{PLAGE}/1987-07-14 - Plage - 001.jpg")  # a un XMP annexe : écrit dans l'annexe
    r = c.patch(f"/api/library/photos/{u}", json={"rotate": 90})
    assert r.status_code == 422 and "annexe" in r.json()["detail"]

    v = uid(lib, "vrac/a.jpg")
    # le GPS n'est repris par l'index que si l'EXIF est celui de la prise (une date EXIF écrite) : les deux ensemble
    d = c.patch(f"/api/library/photos/{v}", json={"date": "1987-07-14", "lat": 47.4837, "lon": -3.1219}).json()
    assert (round(d["lat"], 4), round(d["lon"], 4)) == (47.4837, -3.1219)
    assert c.patch(f"/api/library/photos/{v}", json={"lat": 47.0}).status_code == 422  # l'un sans l'autre
    d = c.patch(f"/api/library/photos/{v}", json={"lat": None, "lon": None}).json()
    assert d["lat"] is None and d["lon"] is None
