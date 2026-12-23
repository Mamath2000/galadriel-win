"""Le serveur est un visualiseur (homelab#509) : sans réglage, aucune route qui modifie la bibliothèque ou l'atelier
n'est montée ; elles n'existent que dans le moteur local de GalWin (`GALADRIEL_ROLE=editor`)."""

import re

import pytest
from conftest import authed, make_instance, operations

from app.auth.policy import EDITOR_ONLY, ROUTES
from app.config import Settings
from app.main import create_app


@pytest.fixture
def viewer(tmp_path):
    settings = Settings(data=tmp_path / "data")
    make_instance(settings)
    return create_app(settings)


def concrete(pattern: str) -> str:
    return re.sub(r"\{(\w+)\}", "1", pattern)


def test_the_server_is_a_viewer_unless_told_otherwise(monkeypatch):
    monkeypatch.delenv("GALADRIEL_ROLE", raising=False)
    assert Settings.from_env().role == "viewer" and Settings(data=".").editor is False
    for value, role in (("editor", "editor"), (" Editor ", "editor"), ("viewer", "viewer"), ("admin", "viewer")):
        monkeypatch.setenv("GALADRIEL_ROLE", value)
        assert Settings.from_env().role == role


def test_editor_only_routes_are_classified_and_cover_every_write_of_the_library():
    assert EDITOR_ONLY <= set(ROUTES)
    atelier = {key for key in ROUTES if key[1].startswith("/api/atelier/")}
    assert atelier and atelier <= EDITOR_ONLY
    for key in (
        ("POST", "/api/library/ops"),
        ("POST", "/api/library/ops/{op_id}/undo"),
        ("PATCH", "/api/library/photos/{uid}"),
        ("PUT", "/api/library/photos/{uid}/favorite"),
        ("POST", "/api/library/tags/apply"),
        ("POST", "/api/library/edit"),
        ("GET", "/api/library/albums"),
        ("POST", "/api/library/albums"),
    ):
        assert key in EDITOR_ONLY, key
    # ce que garde le serveur : consultation, partages, comptes, synchro, archive, scan
    for key in (
        ("GET", "/api/library/photos"),
        ("GET", "/api/library/photos/{uid}/original"),
        ("POST", "/api/library/scan"),
        ("POST", "/api/shares"),
        ("POST", "/api/users"),
        ("PUT", "/api/archive/files"),
        ("POST", "/api/sync/station/process"),
        ("GET", "/api/shared/{share_id}/photos"),
    ):
        assert key not in EDITOR_ONLY, key


def test_a_viewer_mounts_every_route_but_the_editor_ones(viewer):
    assert operations(viewer) == set(ROUTES) - EDITOR_ONLY


@pytest.mark.parametrize("profile", ["owner", "operator", "reader"])
def test_no_editor_route_is_reachable_on_a_viewer(viewer, profile):
    """Ni le propriétaire ni personne : la route n'existe pas (404, ou 405 quand une lecture a la même adresse), et
    non 403, qui dirait qu'elle existe."""
    client = authed(viewer, profile)
    for method, pattern in sorted(EDITOR_ONLY):
        r = client.request(method, concrete(pattern), json={})
        assert r.status_code in (404, 405), (method, pattern, r.status_code)


def test_the_front_learns_the_role(viewer, settings):
    assert authed(viewer).get("/api/auth/status").json()["editor"] is False
    assert authed(create_app(settings)).get("/api/auth/status").json()["editor"] is True


def test_a_viewer_still_reads_shares_and_scans(viewer):
    owner = authed(viewer)
    assert owner.get("/api/library/summary").status_code == 200
    assert owner.get("/api/shares").status_code == 200
    assert owner.get("/api/library/scan").status_code == 200
    # le scan n'est plus qu'au propriétaire (ou au poste GalWin) : un opérateur n'a plus rien à modifier ici
    assert authed(viewer, "operator").post("/api/library/scan").status_code == 403
