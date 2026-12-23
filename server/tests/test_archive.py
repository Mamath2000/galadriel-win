"""Réception de l'archive de GalWin (homelab#507) : ajout seulement, empreinte vérifiée, propriétaire seul."""

import hashlib
import sys
from urllib.parse import urlencode

import pytest
from conftest import authed, inst, make_instance

from app.main import create_app

DATA = b"original" * 1000
REL = "2026-11 - Été à Noël/photo é.dng"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def put(client, path: str = REL, data: bytes = DATA, digest: str | None = None):
    headers = {"X-Sha256": sha(data) if digest is None else digest}
    return client.put("/api/archive/files?" + urlencode({"path": path}), content=data, headers=headers)


def check(client, *files: tuple[str, bytes]):
    body = [{"path": p, "size": len(d), "sha256": sha(d)} for p, d in files]
    return client.post("/api/archive/check", json={"files": body})


@pytest.fixture
def app(settings):
    return create_app(settings)


@pytest.fixture
def owner(app):
    return authed(app)


@pytest.fixture
def archive(app, owner):
    return inst(app).paths.archive


def files(root) -> list[str]:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())


def test_a_file_is_created_then_recognised(owner, archive):
    assert put(owner).status_code == 201
    assert (archive / REL).read_bytes() == DATA
    assert put(owner).status_code == 200
    assert files(archive) == [REL]  # aucun temporaire ne reste


def test_an_empty_file_is_accepted(owner, archive):
    assert put(owner, "lot/vide.json", b"").status_code == 201
    assert (archive / "lot" / "vide.json").read_bytes() == b""


def test_another_content_is_never_overwritten(owner, archive):
    assert put(owner).status_code == 201
    assert put(owner, data=b"autre").status_code == 409
    assert (archive / REL).read_bytes() == DATA
    assert files(archive) == [REL]


def test_a_file_in_place_of_a_folder_is_a_conflict(owner, archive):
    assert put(owner, "lot/a").status_code == 201
    assert put(owner, "lot/a/b.jpg").status_code == 409
    assert put(owner, "lot").status_code == 409
    assert files(archive) == ["lot/a"]


def test_a_wrong_digest_keeps_nothing(owner, archive):
    assert put(owner, digest=sha(b"autre")).status_code == 422
    assert files(archive) == []


@pytest.mark.parametrize("digest", ["", "abc", "z" * 64])
def test_the_digest_header_is_required(owner, archive, digest):
    assert put(owner, digest=digest).status_code == 400
    assert files(archive) == []


@pytest.mark.parametrize(
    "path",
    ["", "/etc/passwd", "../x", "lot/../../x", "lot/./x", "lot//x", "lot/", "lot\\x", "lot/\x00", "lot/" + "é" * 128],
)
def test_a_malicious_path_is_refused(owner, archive, path):
    assert put(owner, path).status_code == 400
    assert check(owner, (path, DATA)).status_code == 400
    assert files(archive) == []


def test_check_tells_missing_conflicting_and_present_files_apart(owner):
    assert put(owner, "lot/present.jpg").status_code == 201
    assert put(owner, "lot/other.jpg").status_code == 201
    assert put(owner, "lot/same-size.jpg").status_code == 201
    r = check(
        owner,
        ("lot/present.jpg", DATA),
        ("lot/absent.jpg", DATA),
        ("lot/other.jpg", b"court"),
        ("lot/same-size.jpg", DATA[::-1]),
    )
    assert r.status_code == 200
    assert r.json() == {"missing": ["lot/absent.jpg"], "conflict": ["lot/other.jpg", "lot/same-size.jpg"]}


@pytest.mark.skipif(sys.platform == "win32", reason="`:` interdit sous Windows (flux NTFS)")
def test_old_lot_names_with_a_colon_are_accepted(owner, archive):
    """Lots d'avant homelab#480 (`AAAA-MM-JJ HH:MM`) et forme portable `HHhMM`."""
    for lot in ("2026-11-28 14:05", "2026-11-28 14h05"):
        assert put(owner, f"{lot}/a.jpg").status_code == 201
        assert check(owner, (f"{lot}/a.jpg", DATA)).json() == {"missing": [], "conflict": []}


@pytest.mark.parametrize("role", ["reader", "operator"])
def test_only_the_owner_reaches_the_archive(app, archive, role):
    client = authed(app, role)
    assert put(client).status_code == 403
    assert check(client, (REL, DATA)).status_code == 403
    assert files(archive) == []


def test_a_backup_freezes_uploads_but_not_checks(app, owner, archive):
    inst(app).frozen = True
    r = put(owner)
    assert r.status_code == 503 and r.json()["detail"] == "backup_in_progress"
    assert check(owner, (REL, DATA)).json()["missing"] == [REL]
    assert files(archive) == []


def test_each_instance_has_its_own_archive(settings):
    make_instance(settings, "other")
    app = create_app(settings)
    one, two = authed(app), authed(app, "owner", "owner-other", instance="other")
    assert put(one).status_code == 201
    assert check(two, (REL, DATA)).json()["missing"] == [REL]
    assert put(two, data=b"autre").status_code == 201
    assert (inst(app).paths.archive / REL).read_bytes() == DATA
    assert (inst(app, "other").paths.archive / REL).read_bytes() == b"autre"


# --- purge de la boîte d'arrivée -------------------------------------------------------------------------------------

SOURCE = "test-op - Été/photo é.dng"


@pytest.fixture
def inbox(app, owner):
    return inst(app).paths.inbox


def drop(inbox, rel: str = SOURCE, data: bytes = DATA):
    path = inbox / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def release(client, source: str = SOURCE, copy: str = REL, data: bytes = DATA):
    item = {"path": source, "archive_path": copy, "size": len(data), "sha256": sha(data)}
    return client.post("/api/archive/release", json={"files": [item]})


def test_an_archived_file_leaves_the_inbox_but_not_its_folder(owner, inbox, archive):
    drop(inbox)
    assert put(owner).status_code == 201
    assert release(owner).json() == {"released": [SOURCE], "kept": []}
    assert files(inbox) == [] and (inbox / "test-op - Été").is_dir()
    assert (archive / REL).read_bytes() == DATA
    assert release(owner).json()["kept"] == [{"path": SOURCE, "reason": "not_in_inbox"}]


@pytest.mark.parametrize(
    ("archived", "asked", "reason"),
    [
        (None, DATA, "not_archived"),
        (DATA[::-1], DATA, "archive_differs"),
        (b"court", DATA, "archive_differs"),
        (DATA, DATA[::-1], "inbox_differs"),
    ],
)
def test_nothing_leaves_the_inbox_without_an_identical_copy(owner, inbox, archived, asked, reason):
    drop(inbox)
    if archived is not None:
        assert put(owner, data=archived).status_code == 201
    assert release(owner, data=asked).json() == {"released": [], "kept": [{"path": SOURCE, "reason": reason}]}
    assert files(inbox) == [SOURCE]


@pytest.mark.parametrize(
    "bad", ["../x", "/etc/passwd", "lot\\x", "lot//x", ".stfolder/marker", "lot/.syncthing.a.tmp", ""]
)
def test_a_bad_path_releases_nothing(owner, inbox, bad):
    drop(inbox)
    drop(inbox, ".stfolder/marker")
    assert put(owner).status_code == 201
    assert release(owner, source=bad).json()["kept"] == [{"path": bad, "reason": "invalid_path"}]
    assert release(owner, copy=bad).json()["kept"] == [{"path": SOURCE, "reason": "invalid_path"}]
    assert files(inbox) == [".stfolder/marker", SOURCE]


@pytest.mark.skipif(sys.platform == "win32", reason="lien symbolique")
def test_a_link_never_leads_out_of_the_inbox(owner, inbox, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "a.dng").write_bytes(DATA)
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / "lien").symlink_to(outside)
    assert put(owner).status_code == 201
    assert release(owner, source="lien/a.dng").json()["kept"][0]["reason"] == "invalid_path"
    assert (outside / "a.dng").exists()


@pytest.mark.parametrize("role", ["reader", "operator"])
def test_only_the_owner_releases(app, inbox, role):
    drop(inbox)
    assert release(authed(app, role)).status_code == 403
    assert files(inbox) == [SOURCE]


def test_a_backup_freezes_the_release(app, owner, inbox):
    drop(inbox)
    assert put(owner).status_code == 201
    inst(app).frozen = True
    assert release(owner).status_code == 503
    assert files(inbox) == [SOURCE]


def test_the_release_of_an_instance_only_sees_its_own_files(settings):
    make_instance(settings, "other")
    app = create_app(settings)
    one, two = authed(app), authed(app, "owner", "owner-other", instance="other")
    drop(inst(app).paths.inbox)
    assert put(one).status_code == 201
    assert release(two).json()["kept"][0]["reason"] == "not_in_inbox"
    assert files(inst(app).paths.inbox) == [SOURCE]
