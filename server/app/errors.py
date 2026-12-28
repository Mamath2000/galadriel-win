"""Messages d'erreur de validation lisibles : champ concerné et message en français."""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from .auth.sessions import AuthError

_MESSAGES = {
    "extra_forbidden": "champ inconnu",
    "missing": "valeur requise",
    "string_too_short": "valeur vide",
    "string_too_long": "texte trop long",
    "greater_than_equal": "valeur trop petite",
    "less_than_equal": "valeur trop grande",
}


def readable(err: dict) -> str:
    """Une erreur pydantic (`errors()[i]`) → « tags.0.count : champ inconnu » (sans le préfixe `body`)."""
    msg = _MESSAGES.get(err.get("type", ""), str(err.get("msg", "")).removeprefix("Value error, "))
    loc = [str(x) for x in err.get("loc", ()) if x != "body"]
    return f"{'.'.join(loc)} : {msg}" if loc else msg


def first_error(e: ValueError) -> str:
    """Message lisible de la première erreur d'une validation (ou le texte de l'exception)."""
    errors = getattr(e, "errors", None)
    if callable(errors):
        return readable(errors()[0])
    return str(e)


def install_validation_handler(app: FastAPI) -> None:
    """Requête invalide : 422 avec un message lisible (champ et raison), et la liste brute dans `errors`. Un refus des
    comptes (`AuthError`) qu'une route laisse passer donne son statut et son code."""

    @app.exception_handler(AuthError)
    async def refused(_: Request, exc: AuthError):
        headers = {"Retry-After": str(exc.retry_after)} if exc.retry_after else None
        return JSONResponse({"detail": exc.code}, status_code=exc.status, headers=headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, exc: RequestValidationError):
        errs = exc.errors()
        return JSONResponse(
            {"detail": readable(errs[0]) if errs else "requête invalide", "errors": [readable(e) for e in errs]},
            status_code=422,
        )
