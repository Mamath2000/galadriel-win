"""Gestionnaires de la console : leurs comptes et leurs sessions, à part de ceux des instances.

Le premier se crée au premier démarrage, à l'écran (`create_first`) ou en ligne de commande
(`python -m app.console create-manager`). L'écran est ouvert à qui atteint la console tant qu'il n'y a aucun
gestionnaire : elle reste sur le réseau local.
"""

from __future__ import annotations

import threading

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from ..auth.passwords import hash_password, password_problem, temporary_password
from ..auth.service import clean_email
from ..auth.sessions import AuthError, SessionService
from ..db.core import Manager, ManagerSession

# Les cookies d'un navigateur ne dépendent pas du port : avec celui de Galadriel, se connecter à l'un déconnecterait
# l'autre sur le même serveur.
COOKIE = "galadriel_console"


class ManagerAuth(SessionService):
    Account = Manager
    Session = ManagerSession
    _first = threading.Lock()  # la console est un seul processus

    def create_first(self, username: str, password: str, name: str | None = None) -> Manager:
        """Premier gestionnaire, avec le mot de passe qu'il a choisi ; refusé dès qu'il en existe un."""
        username = self._clean_username(username)
        problem = password_problem(password, username)
        if problem:
            raise AuthError(problem, 422)
        with self._first:
            if self.count_accounts():
                raise AuthError("setup_done", 409)
            manager = Manager(
                username=username,
                name=(name or "").strip() or None,
                password_hash=hash_password(password),
                must_change_password=False,
            )
            with self.db.session() as s:
                s.add(manager)
        return manager

    def create(self, username: str, name: str | None = None) -> tuple[Manager, str]:
        """Crée un gestionnaire avec un mot de passe temporaire, à remplacer à la première connexion."""
        password = temporary_password()
        manager = Manager(
            username=self._clean_username(username),
            name=(name or "").strip() or None,
            password_hash=hash_password(password),
            must_change_password=True,
        )
        try:
            with self.db.session() as s:
                s.add(manager)
        except IntegrityError:
            raise AuthError("username_taken", 409) from None
        return manager, password

    def set_email(self, manager_id: int, email: str | None) -> Manager:
        """Adresse des alertes et de l'e-mail de test ; vide, elle est effacée."""
        address = clean_email(email)
        with self.db.session() as s:
            manager = self._mine(s, manager_id)
            manager.email = address
            return manager

    def find(self, username: str) -> Manager:
        with self.db.session() as s:
            found = s.scalar(select(Manager).where(Manager.username == username.strip().lower()))
        if found is None:
            raise AuthError("user_not_found", 404)
        return found


def manager_dto(manager: Manager) -> dict:
    return {
        "id": manager.id,
        "username": manager.username,
        "name": manager.name,
        "email": manager.email,
        "profile": "manager",  # l'interface partage ses écrans de compte avec Galadriel
        "must_change_password": bool(manager.must_change_password),
        "created_at": manager.created_at,
        "last_login_at": manager.last_login_at,
    }
