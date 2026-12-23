# Lance GalWin (homelab#506). Options : --library DOSSIER (enregistré dans config.json), --browser, --home DOSSIER
$env:PYTHONUTF8 = "1"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$root = Split-Path -Parent (Split-Path -Parent $here)
& "$root\.venv\Scripts\python.exe" "$here\launcher.py" @args
