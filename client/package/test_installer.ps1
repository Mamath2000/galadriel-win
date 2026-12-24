# Essai de l'installeur (homelab#511) : installation, smoke, mise à jour par-dessus un GalWin ouvert, désinstallation.
# Pour la CI seulement : il installe, ouvre et désinstalle le GalWin de l'utilisateur courant.
param([Parameter(Mandatory)][string]$Setup)
$ErrorActionPreference = "Stop"
if ($env:CI -ne "true") { throw "Réservé à la CI : ce script installerait puis supprimerait le GalWin de ce poste." }
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$app = "$env:LOCALAPPDATA\Programs\GalWin"
$data = "$env:LOCALAPPDATA\GalWin"
$log = "$env:RUNNER_TEMP\setup.log"

function Install([string[]]$more) {
    $p = Start-Process $Setup -ArgumentList (@("/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/LOG=$log") + $more) -PassThru
    if (-not $p.WaitForExit(300000)) { Get-Content $log -Tail 40; throw "l'installeur ne finit pas" }
    if ($p.ExitCode -ne 0) { Get-Content $log -Tail 40; throw "installeur : code $($p.ExitCode)" }
}
function Running { @(Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -like "$app\*" }) }
function WaitFor([string]$what, [scriptblock]$ok, [int]$seconds = 90) {
    foreach ($i in 1..($seconds * 2)) { if (& $ok) { return }; Start-Sleep -Milliseconds 500 }
    if (Test-Path "$data\launcher.log") { Get-Content "$data\launcher.log" -Tail 40 }
    throw "délai dépassé : $what"
}

Install
if (-not (Test-Path "$env:APPDATA\Microsoft\Windows\Start Menu\Programs\GalWin.lnk")) { throw "raccourci absent" }
python "$root\client\galwin\smoke.py" --app $app
if ($LASTEXITCODE -ne 0) { throw "smoke du GalWin installé" }
Write-Host "OK installation"

# mise à jour comme celle que GalWin lance : rien ne reste de l'ancienne version, GalWin est rouvert
New-Item "$app\server\app\ancien_module.py" | Out-Null
Install @("/RELAUNCH=1")
if (Test-Path "$app\server\app\ancien_module.py") { throw "fichier de l'ancienne version gardé" }
WaitFor "GalWin rouvert" { (Test-Path "$data\launcher.log") -and (Select-String -Quiet -Path "$data\launcher.log" -Pattern "GalWin : http://") }
Write-Host "OK mise à jour, GalWin rouvert"

# GalWin ouvert : l'installeur ne l'écrase pas en silence
$p = Start-Process $Setup -ArgumentList "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART" -PassThru
if (-not $p.WaitForExit(120000)) { throw "l'installeur attend sans fin" }
if ($p.ExitCode -eq 0) { throw "installé par-dessus un GalWin ouvert" }
if ((Running).Count -eq 0) { throw "GalWin a été fermé" }
Write-Host "OK GalWin ouvert : installation refusée"

Running | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
WaitFor "GalWin arrêté" { (Running).Count -eq 0 } 30
Start-Process "$app\unins000.exe" -ArgumentList "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART" -Wait
WaitFor "désinstallation" { -not (Test-Path "$app\python") } 60
if (-not (Test-Path $data)) { throw "les réglages ont été supprimés" }
Write-Host "OK désinstallation : programme retiré, réglages gardés"
