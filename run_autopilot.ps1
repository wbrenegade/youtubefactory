# YouTubeFactory autopilot launcher (Windows).
# Always uses the project's virtual environment (.venv\Scripts\python.exe), never a bare `python`.
# Examples:
#   .\run_autopilot.ps1 --dry-run
#   .\run_autopilot.ps1 --allow-paid --budget-per-project 1.50
# Autopilot does one step and stops at every human gate (script review, video review, failures).
# It never approves scripts, accepts videos, raises budgets or publishes.

$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    Write-Error "Project virtual environment not found: $python`nCreate it with: python -m venv .venv; .venv\Scripts\python.exe -m pip install -r requirements.txt"
    exit 5
}
Push-Location $root
try {
    & $python (Join-Path $root "factory.py") autopilot @args
    $code = $LASTEXITCODE
} finally {
    Pop-Location
}
exit $code
