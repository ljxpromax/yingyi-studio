param([int]$Port = 8767, [switch]$NoBrowser)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$runtime = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $runtime)) {
    python -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw 'Python virtual environment could not be created.' }
}
$dependenciesReady = $false
try {
    & $runtime -c "import fastapi, uvicorn, multipart, httpx, numpy, faster_whisper" 2>$null
    $dependenciesReady = $LASTEXITCODE -eq 0
} catch { }
if (-not $dependenciesReady) {
    & $runtime -m pip install -r requirements.txt
    if ($LASTEXITCODE -ne 0) { throw 'Dependencies could not be installed. Check your network and retry.' }
}
if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue) -or -not (Get-Command ffprobe -ErrorAction SilentlyContinue)) {
    throw 'FFmpeg is required. Install it and make ffmpeg and ffprobe available on PATH.'
}
$address = "http://127.0.0.1:$Port"
try {
    $existing = Invoke-RestMethod -Uri "$address/api/health" -TimeoutSec 2
    if ($existing.version -eq '0.1.0' -and $existing.ok) {
        if (-not $NoBrowser) { Start-Process $address }
        Write-Host "Yingyi Studio is already running: $address"
        exit 0
    }
} catch { }
if (-not $NoBrowser) {
    Start-Job -ArgumentList $address -ScriptBlock {
        param($url)
        for ($attempt = 0; $attempt -lt 30; $attempt++) {
            try {
                $health = Invoke-RestMethod -Uri "$url/api/health" -TimeoutSec 2
                if ($health.ok) { Start-Process $url; break }
            } catch { }
            Start-Sleep -Seconds 1
        }
    } | Out-Null
}
Write-Host "Yingyi Studio: $address (Ctrl+C to stop)"
& $runtime -m uvicorn app.main:app --host 127.0.0.1 --port $Port
