# Starts the backend (FastAPI on :8000) and frontend (Vite on :5173) together.
# First run also creates the Python venv and installs npm packages.
# Press Ctrl+C to stop both.
#
#   powershell -ExecutionPolicy Bypass -File .\run.ps1

$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$backend = Join-Path $root 'backend'
$frontend = Join-Path $root 'frontend'
$python = Join-Path $backend '.venv\Scripts\python.exe'

# --- one-time setup -------------------------------------------------------
if (-not (Test-Path $python)) {
    Write-Host '[setup] Creating Python virtual environment...' -ForegroundColor Cyan
    Push-Location $backend
    python -m venv .venv
    & $python -m pip install --upgrade pip
    & $python -m pip install -r requirements.txt
    Pop-Location
}
if (-not (Test-Path (Join-Path $frontend 'node_modules'))) {
    Write-Host '[setup] Installing frontend packages...' -ForegroundColor Cyan
    Push-Location $frontend
    npm install
    Pop-Location
}

# --- start backend in the background --------------------------------------
Write-Host '[backend]  http://127.0.0.1:8000  (API docs: /docs)' -ForegroundColor Green
$api = Start-Process -FilePath $python `
    -ArgumentList '-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', '8000', '--reload' `
    -WorkingDirectory $backend -NoNewWindow -PassThru

# --- start frontend in the foreground -------------------------------------
Write-Host '[frontend] http://localhost:5173' -ForegroundColor Green
try {
    Push-Location $frontend
    npm run dev
}
finally {
    Pop-Location
    Write-Host 'Stopping backend...' -ForegroundColor Yellow
    if ($api -and -not $api.HasExited) {
        # /T kills uvicorn's reload worker as well
        taskkill /PID $api.Id /T /F | Out-Null
    }
}
