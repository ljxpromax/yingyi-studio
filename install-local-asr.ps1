param([ValidateSet('tiny.en','base.en','small.en','medium.en','small','medium','large-v3')][string]$Model = 'base.en')
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$runtime = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $runtime)) {
    python -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw 'Python virtual environment creation failed.' }
}
& $runtime -m pip install -r requirements.txt
if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed.' }
& $runtime -c "import sys; from faster_whisper import WhisperModel; WhisperModel(sys.argv[1],device='cpu',compute_type='int8',download_root='data/models'); print('ASR model ready.')" $Model
if ($LASTEXITCODE -ne 0) { throw 'Model download failed; retry when the network is available.' }
