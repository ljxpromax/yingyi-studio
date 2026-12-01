param(
    [Parameter(Mandatory = $true)]
    [string]$RequestPath
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$OutputEncoding = [Console]::OutputEncoding
$speechSynthesizer = $null

try {
    # All user content comes from a JSON file. Never interpret it as script.
    $requestText = [System.IO.File]::ReadAllText(
        [System.IO.Path]::GetFullPath($RequestPath),
        [System.Text.Encoding]::UTF8
    )
    $request = $requestText | ConvertFrom-Json
    Add-Type -AssemblyName System.Speech
    $speechSynthesizer = New-Object System.Speech.Synthesis.SpeechSynthesizer
    if ($request.action -eq "voices") {
        $voices = @($speechSynthesizer.GetInstalledVoices() | Where-Object { $_.Enabled } | ForEach-Object {
            @{
                id = $_.VoiceInfo.Name
                name = $_.VoiceInfo.Name
                language = $_.VoiceInfo.Culture.Name
            }
        })
        ConvertTo-Json -InputObject $voices -Compress
    }
    elseif ($request.action -eq "synthesize") {
        $voiceName = [string]$request.voice_id
        if ([string]::IsNullOrWhiteSpace($voiceName)) { throw "Voice is required." }
        $speechSynthesizer.SelectVoice($voiceName)
        $speechSynthesizer.Rate = [Math]::Max(-10, [Math]::Min(10, [int]$request.rate))
        $speechSynthesizer.Volume = 100
        $outputPath = [System.IO.Path]::GetFullPath([string]$request.output)
        $speechSynthesizer.SetOutputToWaveFile($outputPath)
        $speechSynthesizer.Speak([string]$request.text)
        $speechSynthesizer.SetOutputToNull()
        '{"ok":true}'
    }
    else {
        throw "Unknown speech action."
    }
}
catch {
    [Console]::Error.WriteLine("Windows speech synthesis failed: " + $_.Exception.Message)
    exit 1
}
finally {
    if ($null -ne $speechSynthesizer) { $speechSynthesizer.Dispose() }
}
