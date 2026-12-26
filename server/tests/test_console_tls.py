"""HTTPS de la console : certificat créé, gardé, renouvelé, et jamais remplacé s'il vient du gestionnaire."""

import os
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from app.console import tls

pytestmark = pytest.mark.skipif(shutil.which("openssl") is None, reason="openssl absent")


def foreign(folder: Path) -> None:
    """Un certificat fourni par le gestionnaire, presque expiré."""
    args = "req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=photos.example".split()
    out = ["-keyout", folder / "console.key", "-out", folder / "console.crt"]
    subprocess.run(["openssl", *args, *out], check=True, capture_output=True)


def content(folder: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in folder.iterdir()}


def test_created_once_then_kept(tmp_path):
    cert, key = tls.ensure(tmp_path)
    before = content(tmp_path)
    assert set(before) == {"console.crt", "console.key"}
    if os.name == "posix":
        assert key.stat().st_mode & 0o777 == 0o600
    assert "CA:FALSE" in tls._openssl("x509", "-in", cert, "-noout", "-text")
    tls.ensure(tmp_path)
    assert content(tmp_path) == before


def test_renewed_before_it_expires_with_the_same_key(tmp_path, monkeypatch):
    monkeypatch.setattr(tls, "DAYS", tls.RENEW_DAYS - 1)
    tls.ensure(tmp_path)
    before = content(tmp_path)
    monkeypatch.undo()
    cert, _ = tls.ensure(tmp_path)
    after = content(tmp_path)
    assert after["console.key"] == before["console.key"] and after["console.crt"] != before["console.crt"]
    assert not tls._expiring(cert)


@pytest.mark.parametrize("lost", ["console.crt", "console.key"])
def test_a_lost_half_of_our_certificate_is_repaired(tmp_path, lost):
    tls.ensure(tmp_path)
    (tmp_path / lost).unlink()
    assert tls._usable(*tls.ensure(tmp_path))


def test_a_provided_certificate_is_never_replaced(tmp_path):
    foreign(tmp_path)
    before = content(tmp_path)
    tls.ensure(tmp_path)
    assert content(tmp_path) == before
    (tmp_path / "console.key").unlink()
    with pytest.raises(tls.TlsError, match="console.key manque"):
        tls.ensure(tmp_path)
    assert content(tmp_path) == {"console.crt": before["console.crt"]}


@pytest.mark.parametrize("name", ["console.crt", "console.key"])
def test_an_unreadable_file_is_reported_and_kept(tmp_path, name):
    foreign(tmp_path)
    (tmp_path / name).write_text("abîmé", encoding="utf-8")
    before = content(tmp_path)
    with pytest.raises(tls.TlsError, match=name):
        tls.ensure(tmp_path)
    assert content(tmp_path) == before


def served(context: ssl.SSLContext) -> bytes:
    """Le certificat reçu par un client."""
    here, there = socket.socketpair()

    def answer():
        with context.wrap_socket(there, server_side=True) as s:
            s.recv(1)

    t = threading.Thread(target=answer)
    t.start()
    with ssl._create_unverified_context().wrap_socket(here) as c:
        der = c.getpeercert(binary_form=True)
        c.send(b"x")
        t.join()  # fermer avant la fin du serveur coupe la connexion sous Windows
    return der


def test_the_running_console_takes_the_new_certificate(tmp_path):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(*tls.ensure(tmp_path))
    first = served(context)
    (tmp_path / "console.crt").unlink()
    stop = threading.Event()
    t = threading.Thread(target=tls.watch, args=(context, tmp_path, stop, 0.05))
    t.start()
    try:
        deadline = time.monotonic() + 20
        while served(context) == first and time.monotonic() < deadline:
            time.sleep(0.05)
        assert served(context) != first
    finally:
        stop.set()
        t.join()


def test_serve_reports_a_bad_certificate(tmp_path):
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    foreign(secrets)
    (secrets / "console.key").unlink()
    env = {**os.environ, "GALADRIEL_DATA": "", "GALADRIEL_CONSOLE_SECRETS": str(secrets)}
    for name in ("CONSOLE_DATA", "INSTANCES", "INBOX", "ARCHIVES"):
        env[f"GALADRIEL_{name}"] = str(tmp_path / name.lower())
    r = subprocess.run(
        [sys.executable, "-m", "app.console", "serve"],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert r.returncode == 1 and "console.key manque" in r.stderr
