# Vérifications du poste Windows (pas de make ici) : ruff, tsc, build du front, pytest, selftest GalWin.
#   powershell -ExecutionPolicy Bypass -File client\check.ps1 [-SkipTests]
# Prérequis : client\poc\setup.ps1 (venv racine, exiftool et Syncthing dans tools\), `npm ci` dans frontend\.
param([switch]$SkipTests)
$ErrorActionPreference = "Stop"
$env:PYTHONUTF8 = "1"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$py = "$root\.venv\Scripts\python.exe"
$env:PATH = "$root\tools\exiftool;$env:PATH"
# openssl de Git for Windows, pour test_console_tls.py : en fin de PATH, ses outils Unix ne masquent pas ceux de Windows.
$git = Get-Command git -ErrorAction SilentlyContinue
if ($git) { $env:PATH += ";$(Split-Path (Split-Path $git.Source))\usr\bin" }

function Step($name, [scriptblock]$body) {
    Write-Host "`n== $name" -ForegroundColor Cyan
    & $body
    if ($LASTEXITCODE -ne 0) { throw "échec : $name" }
}

Push-Location "$root\server"
try {
    Step "ruff format" { & $py -m ruff format --check app tests }
    Step "ruff check" { & $py -m ruff check app tests }
    if (-not $SkipTests) { Step "pytest" { & $py -m pytest -q -n auto --maxprocesses 8 --dist worksteal } }
} finally { Pop-Location }

Push-Location "$root\frontend"
try {
    Step "tsc" { npx tsc --noEmit }
    Step "build" { npm run build }
} finally { Pop-Location }

Step "selftest GalWin" { & "$root\client\poc\selftest.ps1" }
Step "smoke GalWin (G2)" { & $py "$root\client\galwin\smoke.py" }
Step "installation GalWin" { & $py "$root\client\galwin\firstrun_selftest.py" }
Step "mise à jour GalWin (G7)" { & $py "$root\client\galwin\update_selftest.py" }
Step "archive GalWin (G3)" { & $py "$root\client\galwin\archive_selftest.py" }
Step "Syncthing GalWin (G3)" { & $py "$root\client\galwin\syncthing_selftest.py" }
Step "reprise GalWin (délier, relier)" { & $py "$root\client\galwin\relink_selftest.py" }
Step "bout en bout GalWin (G3)" { & $py "$root\client\galwin\station_e2e.py" }
Write-Host "`nTout est passé." -ForegroundColor Green
