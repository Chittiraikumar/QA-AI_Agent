# Starts the Kiro bridge on this Windows machine (uses your own `kiro-cli` login).
# The Docker api container calls it on host.docker.internal:8765. Run from the project root.
$ErrorActionPreference = "Stop"
$line = Get-Content .env | Where-Object { $_ -match '^BRIDGE_TOKEN=' } | Select-Object -First 1
if (-not $line) { throw "BRIDGE_TOKEN is missing in .env" }
$env:BRIDGE_TOKEN = ($line -split '=', 2)[1].Trim()
if (Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue) { "Bridge already running on 8765"; return }
Start-Process -FilePath ".\.venv\Scripts\python.exe" `
  -ArgumentList "-m", "uvicorn", "kiro_bridge.main:app", "--host", "127.0.0.1", "--port", "8765" `
  -WindowStyle Hidden -WorkingDirectory (Get-Location)
Start-Sleep 3
"Bridge started. Check: http://localhost:8010/health (kiro.logged_in should be true)"
