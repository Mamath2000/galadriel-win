"""Réception de l'archive de GalWin (homelab#507) : ajout seulement, empreinte vérifiée, propriétaire ou son poste."""

import hashlib
import sys
from urllib.parse import urlencode

import pytest
from conftest import authed, inst, make_instance
from fastapi.testclient import TestClient

from app.auth.sessions import utcnow
from app.db.core import SyncStation, User
from app.main import create_app
from app.sync.device_id import from_bytes
from app.sync.requests import station_token, token_hash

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


def test_the_galwin_station_sends_with_its_token(app, owner, archive):
    """Le PC GalWin (homelab#507) envoie avec son jeton de poste, sans session ; un jeton faux n'envoie rien."""
    token = station_token("test")
    with app.state.core.session() as s:
        owner_id = s.query(User.id).filter(User.username == "test-owner").scalar()
        s.add(
            SyncStation(
                instance_id="test",
                device_id=from_bytes(bytes(range(32))),
                user_id=owner_id,
                name="PC",
                added_at=utcnow(),
                token_hash=token_hash(token),
            )
        )
    pc = TestClient(app, headers={"Authorization": f"Bearer {token}"})
    assert put(pc).status_code == 201
    assert check(pc, (REL, DATA)).json() == {"missing": [], "conflict": []}
    forged = TestClient(app, headers={"Authorization": f"Bearer {token[:-4]}abcd"})
    assert put(forged, "lot/b.jpg").status_code == 401
    assert files(archive) == [REL]
