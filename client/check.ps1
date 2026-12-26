# Vérifications du poste Windows (pas de make ici) : ruff, tsc, build du front, pytest, selftest GalWin.
#   powershell -ExecutionPolicy Bypass -File client\check.ps1 [-All] [-SkipTests]
# Ne lance que ce que touchent les changements par rapport à origin/main (commités ou non) ; -All : tout.
# Prérequis : client\poc\setup.ps1 (venv racine, exiftool et Syncthing dans tools\), `npm ci` dans frontend\.
param([switch]$All, [switch]$SkipTests)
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

$base = git -C $root merge-base origin/main HEAD
if (-not $base) { $All = $true }
$files = @()
if (-not $All) {
    $files = @(git -C $root diff --no-renames --name-only $base) + @(git -C $root ls-files --others --exclude-standard)
}
$server = $All -or [bool]($files -match '^(server|tools)/')
$front = $All -or [bool]($files -match '^frontend/')
# GalWin et le code serveur que traversent ses essais de bout en bout (même liste dans .github/workflows/ci.yml)
$client = $All -or [bool]($files -match '^(client/|server/app/(sync|auth)/|server/app/(archive|backup|hub|instance|instance_app|registry|shares)\.py$|server/app/atelier/(execute|inbox|transfer)\.py$|server/app/library/(ops|ops_api|publish)\.py$|server/app/console/(__main__|hosting|syncthing)\.py$)')
Write-Host "À vérifier : serveur $server, front $front, client $client"
if (-not ($server -or $front -or $client)) { Write-Host "Rien à vérifier (-All pour tout lancer)."; exit 0 }

if ($server) {
    Push-Location "$root\server"
    try {
        Step "ruff format" { & $py -m ruff format --check app tests }
        Step "ruff check" { & $py -m ruff check app tests }
        if (-not $SkipTests) { Step "pytest" { & $py -m pytest -q -n auto --maxprocesses 8 --dist worksteal } }
    } finally { Pop-Location }
}

# npm run build lance tsc ; le client a besoin d'une interface construite
if ($front -or ($client -and -not (Test-Path "$root\frontend\dist\index.html"))) {
    Push-Location "$root\frontend"
    try { Step "build" { npm run build } } finally { Pop-Location }
}

if ($server -or $client) { Step "selftest GalWin" { & "$root\client\poc\selftest.ps1" } }
if ($client) {
    Step "smoke GalWin (G2)" { & $py "$root\client\galwin\smoke.py" }
    Step "installation GalWin" { & $py "$root\client\galwin\firstrun_selftest.py" }
    Step "mise à jour GalWin (G7)" { & $py "$root\client\galwin\update_selftest.py" }
    Step "archive GalWin (G3)" { & $py "$root\client\galwin\archive_selftest.py" }
    Step "Syncthing GalWin (G3)" { & $py "$root\client\galwin\syncthing_selftest.py" }
    Step "reprise GalWin (délier, relier)" { & $py "$root\client\galwin\relink_selftest.py" }
    Step "bout en bout GalWin (G3)" { & $py "$root\client\galwin\station_e2e.py" }
}
Write-Host "`nTout est passé." -ForegroundColor Green
