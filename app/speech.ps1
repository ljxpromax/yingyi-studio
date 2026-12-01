$ErrorActionPreference = "Stop"
$utf8 = New-Object System.Text.UTF8Encoding($false)
[Console]::InputEncoding = $utf8
[Console]::OutputEncoding = $utf8

Add-Type -AssemblyName System.Speech
$speechSynthesizer = New-Object System.Speech.Synthesis.SpeechSynthesizer
try {
    # Read one JSON request per line. Speech content is data throughout.
    while ($null -ne ($line = [Console]::ReadLine())) {
        try {
            $request = ConvertFrom-Json -InputObject $line
            $value = $null
            if ($request.action -eq "voices") {
                $value = @($speechSynthesizer.GetInstalledVoices() | Where-Object { $_.Enabled } | ForEach-Object {
                    @{
                        id = $_.VoiceInfo.Name
                        name = $_.VoiceInfo.Name
                        language = $_.VoiceInfo.Culture.Name
                    }
                })
            }
            elseif ($request.action -eq "synthesize") {
                $voiceName = [string]$request.voice_id
                if ([string]::IsNullOrWhiteSpace($voiceName)) { throw "Voice is required." }
                $speechSynthesizer.SelectVoice($voiceName)
                $speechSynthesizer.Rate = [Math]::Max(-10, [Math]::Min(10, [int]$request.rate))
                $speechSynthesizer.Volume = 100
                $outputPath = [System.IO.Path]::GetFullPath([string]$request.output)
                $speechSynthesizer.SetOutputToWaveFile($outputPath)
                try {
                    $speechSynthesizer.Speak([string]$request.text)
                }
                finally {
                    $speechSynthesizer.SetOutputToNull()
                }
            }
            else {
                throw "Unknown speech action."
            }
            [Console]::WriteLine((ConvertTo-Json -InputObject @{ ok = $true; value = $value } -Compress))
        }
        catch {
            [Console]::WriteLine('{"ok":false}')
        }
    }
}
finally {
    $speechSynthesizer.Dispose()
}
