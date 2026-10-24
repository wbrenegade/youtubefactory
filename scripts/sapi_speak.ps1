param(
    [Parameter(Mandatory = $true)]
    [string]$TextPath,

    [Parameter(Mandatory = $true)]
    [string]$OutputPath,

    [string]$VoiceName = "",

    [int]$Rate = 0,

    [int]$Volume = 100
)

$ErrorActionPreference = "Stop"
$synth = $null

try {
    Add-Type -AssemblyName System.Speech

    if (-not (Test-Path -LiteralPath $TextPath)) {
        throw "Narration text file does not exist: $TextPath"
    }

    $outputDirectory = Split-Path -Parent $OutputPath
    if ($outputDirectory -and -not (Test-Path -LiteralPath $outputDirectory)) {
        New-Item -ItemType Directory -Path $outputDirectory | Out-Null
    }

    if (Test-Path -LiteralPath $OutputPath) {
        Remove-Item -LiteralPath $OutputPath -Force
    }

    $text = Get-Content -LiteralPath $TextPath -Raw -Encoding UTF8
    if ([string]::IsNullOrWhiteSpace($text)) {
        throw "Narration text is empty: $TextPath"
    }

    $synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
    if (-not [string]::IsNullOrWhiteSpace($VoiceName)) {
        $synth.SelectVoice($VoiceName)
    }
    $synth.Rate = $Rate
    $synth.Volume = $Volume
    $synth.SetOutputToWaveFile($OutputPath)
    $synth.Speak($text)
    $synth.SetOutputToNull()
}
catch {
    Write-Error "PowerShell SAPI narration failed: $($_.Exception.Message)"
    exit 1
}
finally {
    if ($synth -ne $null) {
        $synth.Dispose()
    }
}
