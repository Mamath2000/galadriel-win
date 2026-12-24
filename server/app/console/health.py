"""Sonde du conteneur : `python -m app.console.health`. À part de `__main__`, qui charge toute l'application."""

import ssl
import urllib.request

PORT = 8010

if __name__ == "__main__":
    # sur la boucle locale, et le certificat est auto-signé : rien à vérifier
    context = ssl._create_unverified_context()
    urllib.request.urlopen(f"https://127.0.0.1:{PORT}/api/health", timeout=4, context=context)
