# Start the Python backend sidecar for development
# Run this in a separate terminal if you want to dev the backend independently

$srcPython = Join-Path $PSScriptRoot "..\src-python"
$venvPython = Join-Path $srcPython ".venv\Scripts\python.exe"

if (Test-Path $venvPython) {
    Write-Host "Starting English Coach backend (FastAPI)..." -ForegroundColor Green
    Write-Host "URL: http://127.0.0.1:8741" -ForegroundColor Cyan
    Write-Host "Health: http://127.0.0.1:8741/health" -ForegroundColor Cyan
    Write-Host ""
    Set-Location $srcPython
    & $venvPython -m uvicorn main:app --host 127.0.0.1 --port 8741 --reload
} else {
    Write-Host "Python venv not found at: $venvPython" -ForegroundColor Red
    Write-Host "Run: cd src-python && python -m venv .venv && .venv\Scripts\pip install -e '.[dev]'" -ForegroundColor Yellow
}
