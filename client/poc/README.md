# POC Windows de GalWin (homelab#505)

Objectif : vérifier, **avant d'écrire GalWin**, que le backend Galadriel actuel, une fenêtre WebView2 et Syncthing
fonctionnent sous Windows, donc qu'il n'y a pas à tout réécrire en .NET. Ce n'est pas un produit : le backend tourne
tel quel dans un processus local, l'interface est celle du site dans une fenêtre, sans connexion automatique.

## Ce qu'il y a

| Script | Rôle |
|---|---|
| `setup.ps1` | Crée l'environnement Python (`.venv`), installe le backend et `pywebview`, télécharge `exiftool` et Syncthing dans `tools/`. |
| `selftest.ps1` | Test de compatibilité : 16 vérifications, rapport dans `selftest-report.json`. |
| `run.ps1` | Lance le serveur sur `127.0.0.1` et ouvre la fenêtre. Au premier lancement, crée l'instance `galwin` et affiche le mot de passe temporaire du propriétaire. Options : `--syncthing` (démarre aussi Syncthing), `--browser` (navigateur au lieu de la fenêtre), `--data DOSSIER`. |

## Essai sous Windows

Prérequis : Windows 10 ou 11, **Python 3.12 ou 3.13** (avec le lanceur `py`), accès à Internet pour `setup.ps1`.
Le runtime WebView2 est déjà là avec Edge ; sinon : developer.microsoft.com/microsoft-edge/webview2.

```powershell
cd galadriel-win
powershell -ExecutionPolicy Bypass -File client\poc\setup.ps1
powershell -ExecutionPolicy Bypass -File client\poc\selftest.ps1
powershell -ExecutionPolicy Bypass -File client\poc\run.ps1 --syncthing
```

Le test écrit dans un dossier temporaire et ne touche ni à vos photos ni à vos dossiers. `selftest-report.json` est le
fichier à me renvoyer (il ne contient ni photo ni mot de passe).

`exiftool` et Syncthing sont téléchargés depuis exiftool.org (ou SourceForge) et GitHub ; l'empreinte SHA-256 de
Syncthing est vérifiée, la signature GPG et l'empreinte d'exiftool ne le sont pas. Les données vont dans
`%LOCALAPPDATA%\GalWin-dev`.

## Ce que le test vérifie

Paquets (Pillow, OpenCV, rawpy, imagecodecs…), import du backend, WebView2, `pywebview`, `exiftool`, lien dur
(`os.link(..., follow_symlinks=False)`, l'appel exact de `ops.py`), non-écrasement au renommage, noms accentués et
unicode, chemins de plus de 260 caractères, suppression d'un fichier ouvert, SQLite en mode WAL, création de deux
instances en parallèle (verrou de migration, voir plus bas), scan de 24 JPEG de 6 Mpx avec miniatures, démarrage du
serveur et de l'interface, démarrage de Syncthing et de son API.

## Changement fait dans le backend

`app/db/__init__.py` importait `fcntl` (Linux et macOS seulement) pour verrouiller la migration de la base commune.
Il passe maintenant par `msvcrt.locking` sous Windows : même comportement, inchangé ailleurs. C'était le seul appel
propre à Linux que j'aie trouvé dans le backend (recherche de `fcntl`, `os.getuid`, `fork`, signaux, `/proc`, `/tmp`,
`symlink`…).

## Ce qui n'a PAS été vérifié

Le POC a été écrit et testé **sous Linux** : serveur, création d'instance, interface servie, verrou, lanceur
(mode navigateur) et arrêt propre. Sous Windows, rien n'a tourné. Ni `exiftool` ni Syncthing n'étaient accessibles
depuis l'environnement de développement : le scan avec miniatures et le démarrage de Syncthing sont donc écrits
sans avoir jamais été exécutés (le test les marque `IGNORE` sans l'outil). La commande de Syncthing (`serve --home
… --gui-address …`, clé d'API par `STGUIAPIKEY`) suit sa documentation et reste à confirmer.

## Limites du POC

- Pas de connexion automatique : on tape le mot de passe temporaire une première fois, puis on le change.
- Pas de paquet `.exe` : lancé depuis les sources avec Python. La taille et la tenue d'un paquet (PyInstaller avec
  OpenCV, rawpy, imagecodecs) restent à mesurer.
- Syncthing démarre mais n'est pas configuré (ni appareil du serveur, ni dossiers).
- Une seule instance et aucun réglage du mode « propriétaire seul » ni de limitation du serveur.
