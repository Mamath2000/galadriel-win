# Lance GalWin (POC) : serveur local + fenêtre WebView2. Options : --syncthing, --browser, --data DOSSIER, --owner NOM
$env:PYTHONUTF8 = "1"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$root = Split-Path -Parent $here
if (-not (Test-Path "$root\server\pyproject.toml")) { $root = Split-Path -Parent $root }
& "$root\.venv\Scripts\python.exe" "$here\galwin_poc.py" @args
