"""HTTPS de la console : `console.crt` et `console.key`, dans le dossier de ses secrets.

Absent, le certificat est créé (auto-signé) ; créé ici et bientôt expiré, il est refait avec la même clé. Un certificat
fourni par le gestionnaire n'est jamais remplacé : s'il est inutilisable, la console s'arrête en le nommant. `watch`
refait ce contrôle chaque jour et recharge le certificat sans redémarrage.

`openssl` en ligne de commande, présent dans l'image : la bibliothèque standard ne sait pas créer un certificat.
"""

from __future__ import annotations

import logging
import os
import ssl
import subprocess
import tempfile
import threading
from pathlib import Path

from .. import fsutil

log = logging.getLogger("galadriel.console")

DAYS = 825  # maximum admis par les appareils Apple
RENEW_DAYS = 60
CHECK_EVERY = 24 * 3600.0
SUBJECT = "CN=galadriel-console,O=Galadriel"  # RFC 2253 : reconnaît un certificat créé ici

# Pas une autorité : accepté ou importé dans un navigateur, il ne peut signer aucun autre site.
_CONFIG = """[req]
distinguished_name = dn
x509_extensions = ext
prompt = no
[dn]
O = Galadriel
CN = galadriel-console
[ext]
basicConstraints = critical, CA:FALSE
keyUsage = critical, digitalSignature
extendedKeyUsage = serverAuth
subjectAltName = DNS:galadriel-console, DNS:localhost, IP:127.0.0.1
"""


class TlsError(Exception):
    pass


def _openssl(*args: str | Path) -> str:
    try:
        r = subprocess.run(["openssl", *map(str, args)], capture_output=True, text=True, timeout=60, check=False)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise TlsError(f"openssl ne s'exécute pas : {e}") from None
    if r.returncode:
        raise TlsError(f"openssl {args[0]} : {(r.stderr.strip().splitlines() or ['échec'])[0]}")
    return r.stdout


def _write(path: Path, text: str, mode: int) -> None:
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.unlink(missing_ok=True)  # reste d'un arrêt brutal
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode), "w", encoding="ascii") as f:
        f.write(text)
    fsutil.replace(tmp, path)


def _ours(cert: Path) -> bool:
    try:
        out = _openssl("x509", "-in", cert, "-noout", "-subject", "-issuer", "-nameopt", "RFC2253")
    except TlsError as e:
        raise TlsError(f"{cert} est illisible ({e}) : le corriger, ou l'effacer pour qu'il soit recréé") from None
    return [line.split("=", 1)[1].strip() for line in out.splitlines()] == [SUBJECT, SUBJECT]


def _expiring(cert: Path) -> bool:
    try:
        _openssl("x509", "-in", cert, "-noout", "-checkend", str(RENEW_DAYS * 86400))
    except TlsError:
        return True
    return False


def _load(context: ssl.SSLContext, cert: Path, key: Path) -> None:
    try:
        context.load_cert_chain(cert, key, password=lambda: "")  # clé chiffrée : une erreur, pas une question
    except (OSError, ValueError) as e:  # ssl.SSLError compris
        raise TlsError(f"{cert} et {key} ne vont pas ensemble ou sont illisibles ({e})") from None


def _usable(cert: Path, key: Path) -> bool:
    try:
        _load(ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER), cert, key)
    except TlsError:
        return False
    return True


def _create(cert: Path, key: Path) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        config = Path(tmp) / "cert.cnf"
        config.write_text(_CONFIG, encoding="ascii")
        pem = _openssl("req", "-x509", "-new", "-sha256", "-days", str(DAYS), "-key", key, "-config", config)
    _write(cert, pem, 0o644)
    fingerprint = _openssl("x509", "-in", cert, "-noout", "-fingerprint", "-sha256").strip().split("=", 1)[1]
    log.warning("certificat de la console créé, à accepter dans le navigateur ; empreinte SHA-256 : %s", fingerprint)


def ensure(folder: Path) -> tuple[Path, Path]:
    """Le certificat et la clé à servir, créés ou renouvelés au besoin."""
    cert, key = folder / "console.crt", folder / "console.key"
    ours = not cert.exists() or _ours(cert)
    if not key.exists():
        if not ours:
            raise TlsError(f"{key} manque : le remettre, ou effacer {cert} pour qu'il soit recréé")
        _write(key, _openssl("genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:prime256v1"), 0o600)
    if ours and (not cert.exists() or _expiring(cert) or not _usable(cert, key)):
        _create(cert, key)
    _load(ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER), cert, key)
    return cert, key


def watch(context: ssl.SSLContext, folder: Path, stop: threading.Event, every: float = CHECK_EVERY) -> None:
    """Renouvelle et recharge : les connexions suivantes reçoivent le certificat en place."""
    while not stop.wait(every):
        try:
            _load(context, *ensure(folder))
        except (TlsError, OSError) as e:
            log.error("certificat de la console non rechargé : %s", e)
