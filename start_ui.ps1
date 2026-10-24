$ErrorActionPreference = 'Stop'
$factoryRoot = $PSScriptRoot
$pythonExe = Join-Path $factoryRoot '.venv\Scripts\python.exe'
$uiRoot = Join-Path $factoryRoot 'ui'
$dataRoot = Join-Path $uiRoot 'backend\data'
$logPath = Join-Path $dataRoot 'server.log'
$errorPath = Join-Path $dataRoot 'server-error.log'
$localUrl = 'http://127.0.0.1:8765'

if (-not (Test-Path -LiteralPath $pythonExe)) {
    throw "YouTubeFactory Python environment was not found at $pythonExe"
}

$existing = $null
try { $existing = Invoke-RestMethod -Uri "$localUrl/api/health" -TimeoutSec 2 } catch { }
if ($existing -and $existing.app -eq 'YouTubeFactory') {
    Start-Process $localUrl
    exit 0
}

try {
    & $pythonExe -c 'import fastapi, uvicorn, tzdata' 2>$null
    if ($LASTEXITCODE -ne 0) { throw 'missing' }
} catch {
    throw "The local UI Python packages are missing. Install them with: .\.venv\Scripts\python.exe -m pip install -r ui\backend\requirements.txt"
}

New-Item -ItemType Directory -Force -Path $dataRoot | Out-Null
$arguments = @('-m', 'uvicorn', 'ui.backend.app:app', '--host', '127.0.0.1', '--port', '8765', '--no-access-log')
$server = Start-Process -FilePath $pythonExe -ArgumentList $arguments -WorkingDirectory $factoryRoot -WindowStyle Hidden -PassThru -RedirectStandardOutput $logPath -RedirectStandardError $errorPath

$ready = $false
for ($attempt = 0; $attempt -lt 60; $attempt++) {
    Start-Sleep -Milliseconds 500
    try {
        $health = Invoke-RestMethod -Uri "$localUrl/api/health" -TimeoutSec 2
        if ($health.app -eq 'YouTubeFactory' -and $health.ok) { $ready = $true; break }
    } catch { }
    if ($server.HasExited) { break }
}

if (-not $ready) {
    $details = if (Test-Path -LiteralPath $errorPath) { Get-Content -LiteralPath $errorPath -Raw } else { '' }
    throw "YouTubeFactory UI did not start. Check $errorPath`n$details"
}

Start-Process $localUrl
