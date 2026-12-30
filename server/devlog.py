"""Journal de `make dev` : les lectures réussies (miniatures, sondages, listes) n'y sont pas. Restent les écritures
et les demandes refusées ou en erreur. `make dev TRACE=1` montre tout."""

import logging


class Useful(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        # arguments d'une ligne d'accès d'uvicorn : client, méthode, adresse, version HTTP, code de réponse
        _, method, _, _, status = record.args
        return method not in ("GET", "HEAD") or status >= 400
