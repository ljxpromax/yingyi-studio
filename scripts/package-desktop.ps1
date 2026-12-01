param(
    [string]$OutputPath = (Join-Path (Split-Path -Parent (Split-Path -Parent $PSScriptRoot)) 'YingyiStudio-Windows'),
    [switch]$CreateZip
)

$ErrorActionPreference = 'Stop'
$taskRoot = Split-Path -Parent $PSScriptRoot
$taskOutput = [IO.Path]::GetFullPath($OutputPath)
$taskParent = Split-Path -Parent $taskOutput
if (-not (Test-Path -LiteralPath $taskParent -PathType Container)) {
    throw "Package parent directory does not exist: $taskParent"
}
if (Test-Path -LiteralPath $taskOutput) {
    throw "Refusing to overwrite an existing package directory: $taskOutput"
}

& (Join-Path $PSScriptRoot 'build-desktop.ps1')
if ($LASTEXITCODE -and $LASTEXITCODE -ne 0) { throw 'Desktop shell build failed.' }
New-Item -ItemType Directory -Path $taskOutput | Out-Null

function Copy-Tree([string]$Source, [string]$Destination, [string[]]$ExcludeDirs = @()) {
    $taskRobocopyArgs = @($Source, $Destination, '/E', '/XJ', '/R:1', '/W:1', '/NFL', '/NDL', '/NJH', '/NJS', '/NP')
    if ($ExcludeDirs.Count -gt 0) { $taskRobocopyArgs += @('/XD') + $ExcludeDirs }
    & robocopy.exe @taskRobocopyArgs | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "Copy failed ($LASTEXITCODE): $Source" }
}

Copy-Tree (Join-Path $taskRoot 'app') (Join-Path $taskOutput 'app') @('__pycache__')
Copy-Tree (Join-Path $taskRoot 'scripts') (Join-Path $taskOutput 'scripts') @('__pycache__')

# Each installation creates its own data directory and Python environment.
$taskShell = Join-Path $taskRoot 'desktop-app'
foreach ($taskName in @('影译 Studio.exe', '影译 Studio.exe.config', 'Microsoft.Web.WebView2.Core.dll',
                        'Microsoft.Web.WebView2.WinForms.dll', 'WebView2Loader.dll',
                        'WebView2-LICENSE.txt', 'WebView2-NOTICE.txt')) {
    Copy-Item -LiteralPath (Join-Path $taskShell $taskName) -Destination $taskOutput
}
foreach ($taskName in @('LICENSE', 'README.md', 'DESKTOP.md', 'CONTRACT.md', 'THIRD_PARTY.md', 'VALIDATION.md',
                        'requirements.txt', 'requirements-local-translation.txt',
                        'install-local-asr.ps1', 'start.ps1', '启动影译.cmd')) {
    Copy-Item -LiteralPath (Join-Path $taskRoot $taskName) -Destination $taskOutput
}

Copy-Tree (Join-Path $taskRoot 'docs') (Join-Path $taskOutput 'docs')

Set-Content -LiteralPath (Join-Path $taskOutput '.yingyi-isolated-workspace') -Value 'This packaged copy uses its own data folder.' -Encoding UTF8
$desktopLauncher = @'
@echo off
chcp 65001 >nul
start "" "%~dp0影译 Studio.exe"
'@
[IO.File]::WriteAllText((Join-Path $taskOutput '启动影译 Studio.cmd'), $desktopLauncher, [Text.UTF8Encoding]::new($false))

Copy-Item -LiteralPath (Join-Path $taskRoot 'DESKTOP.md') -Destination (Join-Path $taskOutput '桌面版使用说明.md')
Copy-Item -LiteralPath (Join-Path $taskRoot 'PRODUCT_SUMMARY.md') -Destination (Join-Path $taskOutput '产品与实现摘要.md')

if ($CreateZip) {
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $taskZip = "$taskOutput.zip"
    [IO.Compression.ZipFile]::CreateFromDirectory(
        $taskOutput, $taskZip, [IO.Compression.CompressionLevel]::Fastest, $true)
}

Write-Host "Package directory: $taskOutput"
if ($CreateZip) { Write-Host "Package archive: $taskOutput.zip" }
