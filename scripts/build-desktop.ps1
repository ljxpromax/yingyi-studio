$ErrorActionPreference = 'Stop'
$taskRoot = Split-Path -Parent $PSScriptRoot
$taskVersion = '1.0.4258.31'
$taskCache = Join-Path $taskRoot 'desktop\packages'
$taskPackage = Join-Path $taskCache "microsoft.web.webview2.$taskVersion.nupkg"
$taskExtract = Join-Path $taskCache "webview2-$taskVersion"
$taskOutput = Join-Path $taskRoot 'desktop-app'
New-Item -ItemType Directory -Force -Path $taskCache,$taskOutput | Out-Null
if (-not (Test-Path -LiteralPath $taskPackage)) {
    Invoke-WebRequest -Uri "https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/$taskVersion/microsoft.web.webview2.$taskVersion.nupkg" -OutFile $taskPackage
}
$taskHash = (Get-FileHash -LiteralPath $taskPackage -Algorithm SHA256).Hash
if ($taskHash -ne '56F7F4B8BF9AEE4B8EFEFBBDD4F67D5F74EBD1B100ED0806DA71BF76AF481AA9') { throw 'WebView2 SDK package checksum did not match the verified release.' }
if (-not (Test-Path -LiteralPath $taskExtract)) {
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [IO.Compression.ZipFile]::ExtractToDirectory($taskPackage, $taskExtract)
}
$taskCompiler = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path -LiteralPath $taskCompiler)) { throw '.NET Framework 4.8 compiler is required to build the desktop shell.' }
$taskCore = Join-Path $taskOutput 'Microsoft.Web.WebView2.Core.dll'
$taskForms = Join-Path $taskOutput 'Microsoft.Web.WebView2.WinForms.dll'
Copy-Item -LiteralPath (Join-Path $taskExtract 'lib\net462\Microsoft.Web.WebView2.Core.dll') -Destination $taskCore -Force
Copy-Item -LiteralPath (Join-Path $taskExtract 'lib\net462\Microsoft.Web.WebView2.WinForms.dll') -Destination $taskForms -Force
Copy-Item -LiteralPath (Join-Path $taskExtract 'runtimes\win-x64\native\WebView2Loader.dll') -Destination (Join-Path $taskOutput 'WebView2Loader.dll') -Force
Copy-Item -LiteralPath (Join-Path $taskExtract 'LICENSE.txt') -Destination (Join-Path $taskOutput 'WebView2-LICENSE.txt') -Force
Copy-Item -LiteralPath (Join-Path $taskExtract 'NOTICE.txt') -Destination (Join-Path $taskOutput 'WebView2-NOTICE.txt') -Force
$taskExe = Join-Path $taskOutput '影译 Studio.exe'
$taskArgs = @('/nologo','/target:winexe','/platform:x64','/optimize+','/codepage:65001',
    "/out:$taskExe", "/win32icon:$(Join-Path $taskRoot 'desktop\yingyi.ico')",
    "/win32manifest:$(Join-Path $taskRoot 'desktop\app.manifest')",
    '/reference:System.dll','/reference:System.Core.dll','/reference:System.Drawing.dll',
    '/reference:System.Windows.Forms.dll','/reference:System.Net.Http.dll','/reference:System.Web.Extensions.dll',
    "/reference:$taskCore", "/reference:$taskForms", (Join-Path $taskRoot 'desktop\YingyiStudio.cs'))
& $taskCompiler @taskArgs
if ($LASTEXITCODE -ne 0) { throw 'Desktop compilation failed.' }
Copy-Item -LiteralPath (Join-Path $taskRoot 'desktop\app.config') -Destination "$taskExe.config" -Force
Write-Host "Built: $taskExe"
Get-Item -LiteralPath $taskExe | Select-Object FullName,Length
