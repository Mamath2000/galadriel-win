# Test de compatibilité Windows : écrit selftest-report.json dans le dossier courant.
$env:PYTHONUTF8 = "1"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$root = Split-Path -Parent $here
if (-not (Test-Path "$root\server\pyproject.toml")) { $root = Split-Path -Parent $root }
& "$root\.venv\Scripts\python.exe" "$here\selftest.py" @args
