# Installation du POC GalWin sous Windows (homelab#505) : environnement Python, dépendances, exiftool et Syncthing.
#   powershell -ExecutionPolicy Bypass -File poc\setup.ps1
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$root = Split-Path -Parent $here
if (-not (Test-Path "$root\server\pyproject.toml")) { $root = Split-Path -Parent $root }   # lancé depuis client\poc du dépôt

$py = $null
foreach ($v in "3.13", "3.12", "3.11") { & py "-$v" --version 2>$null | Out-Null; if ($LASTEXITCODE -eq 0) { $py = "-$v"; break } }
if (-not $py) { throw "Python 3.11 à 3.13 introuvable (py -0). Installer Python 3.12 ou 3.13 depuis python.org, avec le lanceur « py »." }
Write-Host "Python $py"

& py $py -m venv "$root\.venv"
$venv = "$root\.venv\Scripts\python.exe"
& $venv -m pip install --upgrade pip
& $venv -m pip install -e "$root\server" pywebview
& $venv "$here\fetch_tools.py"
Write-Host "`nTerminé. Test de compatibilité : poc\selftest.ps1   Lancement : poc\run.ps1"
