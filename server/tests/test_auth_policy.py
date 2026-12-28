"""Droits : toute route de l'API est classée (tout le reste est refusé), et chaque profil voit ce qu'il doit."""

import re

import pytest
from conftest import authed, front_operations, instance_operations, operations

from app.auth.policy import ROUTES, authorize, level_of
from app.main import create_app

# Valeur factice pour chaque paramètre de chemin : on teste la garde, pas la route.
PARAMS = {"{size}": "320", "{year}": "1990", "{user_id}": "99999"}  # jamais le compte testé


# Fermerait la session du compte testé, donc toutes les requêtes suivantes seraient refusées.
LOGOUT = ("POST", "/api/auth/logout")


def concrete(pattern: str) -> str:
    return re.sub(r"\{(\w+)\}", lambda m: PARAMS.get(m.group(0), "1"), pattern)


@pytest.fixture
def app(settings):
    return create_app(settings)


def test_every_route_is_classified_and_every_classified_route_exists(app):
    """Une nouvelle route doit recevoir un niveau ; une faute de frappe dans la table se voit aussi."""
    ops = operations(app)
    assert ops - set(ROUTES) == set(), "routes non classées dans auth/policy.py"
    assert set(ROUTES) - ops == set(), "routes classées qui n'existent pas"


def test_the_front_app_has_no_route_of_an_instance(app):
    """L'application frontale ne fait que connecter et ouvrir un lien secret : tout le reste est dans une instance,
    qui ne connaît que ses données (homelab#459)."""
    front = front_operations(app)
    assert front & instance_operations(app) == set()
    assert {path for _, path in front if not path.startswith(("/api/auth/", "/api/account/"))} == {
        "/api/health",
        "/api/shared/open",
    }


def test_unclassified_route_is_refused_to_everyone():
    assert level_of("GET", "/api/inconnue") is None
    for profile in ("owner", "operator", "reader", "admin"):
        assert authorize(profile, "GET", "/api/inconnue") is False


def test_head_follows_get():
    assert level_of("HEAD", "/api/library/summary") == level_of("GET", "/api/library/summary")


def test_anonymous_gets_401_everywhere_except_the_public_routes(app):
    from fastapi.testclient import TestClient

    anonymous = TestClient(app)
    for method, pattern in sorted(operations(app)):
        r = anonymous.request(method, concrete(pattern))
        if ROUTES[(method, pattern)] == "public":
            assert r.status_code != 401, (method, pattern)
        elif ROUTES[(method, pattern)] == "shared":
            # la garde du partage décide : sans accès, 401 (anonyme) ou 404 (partage inconnu), jamais 403 ni 200
            assert r.status_code in (401, 404), (method, pattern, r.status_code)
        else:
            assert r.status_code == 401, (method, pattern, r.status_code)


LEVELS = {
    "reader": ("public", "leaving", "session", "shared", "reader"),
    "operator": ("public", "leaving", "session", "shared", "reader", "operator"),
    "owner": ("public", "leaving", "session", "shared", "station", "reader", "operator", "owner"),
}


@pytest.mark.parametrize("role", LEVELS)
def test_each_role_reaches_its_routes_and_is_refused_the_others(app, role):
    client = authed(app, role)
    for method, pattern in sorted(operations(app) - {LOGOUT}):
        r = client.request(method, concrete(pattern))
        if ROUTES[(method, pattern)] in LEVELS[role]:
            assert r.status_code not in (401, 403), (method, pattern, r.status_code)
        else:
            assert r.status_code == 403, (method, pattern, r.status_code)  # dont les étapes de connexion (homelab#419)


def test_what_separates_the_three_roles():
    """Ce que dit docs/comptes.md, écrit en clair : une route mal classée se voit ici."""
    everyone, editors, owner = {"reader", "operator", "owner"}, {"operator", "owner"}, {"owner"}
    for who, method, pattern in (
        (everyone, "GET", "/api/library/photos/{uid}/image"),
        (everyone, "GET", "/api/library/albums"),
        (everyone, "GET", "/api/shares/mine"),
        (editors, "GET", "/api/library/photos/{uid}/original"),
        (editors, "PATCH", "/api/library/photos/{uid}"),
        (editors, "POST", "/api/library/albums"),
        (editors, "POST", "/api/library/ops"),  # dont la mise à la corbeille
        (editors, "POST", "/api/library/ops/{op_id}/undo"),  # dont la restauration
        (editors, "POST", "/api/atelier/execute"),
        (owner, "GET", "/api/users"),
        (owner, "PATCH", "/api/users/{user_id}"),
        (owner, "GET", "/api/shares"),
        (owner, "POST", "/api/shares"),
        (owner, "GET", "/api/shares/{share_id}/secret"),  # le lien réaffiché (homelab#520)
        # le PC GalWin (homelab#507) : son jeton, ou la session du propriétaire
        (owner, "POST", "/api/sync/station/pair"),
        (owner, "PUT", "/api/archive/files"),
        (owner, "DELETE", "/api/sync/station"),
        (owner, "GET", "/api/sync/station/files"),  # reprise après une coupure (homelab#518)
        (owner, "POST", "/api/sync/station/aside"),
        (owner, "POST", "/api/library/scan"),  # après une publication de GalWin (homelab#508)
    ):
        assert {r for r in LEVELS if authorize(r, method, pattern)} == who, (method, pattern)


def test_no_route_manages_instances(app):
    """La gestion des instances appartient à la console, une autre application : Galadriel n'en a aucune route."""
    assert not [p for _, p in operations(app) if "instance" in p or "console" in p]
    for unknown in ("superadmin", "admin", "viewer", "manager", ""):
        assert authorize(unknown, "GET", "/api/users") is False
        assert authorize(unknown, "GET", "/api/library/photos") is False


def test_originals_and_the_atelier_are_not_for_viewers(app):
    viewer = authed(app, "reader")
    assert viewer.get("/api/library/photos/abc/original").status_code == 403
    assert viewer.get("/api/atelier/lots").status_code == 403
    assert viewer.patch("/api/library/photos/abc", json={}).status_code == 403
    assert viewer.put("/api/library/photos/abc/favorite").status_code == 403
