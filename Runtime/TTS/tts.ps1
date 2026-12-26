param(
    [Parameter(Mandatory = $true, Position = 0)]
    [string]$Text,

    [string]$Output = "",

    # 允许覆盖已存在的输出文件
    [switch]$Force
)

$root = if ($env:LOCALAI_ROOT) { $env:LOCALAI_ROOT } else { Split-Path -Parent (Split-Path -Parent $PSScriptRoot) }
if (-not $Output) {
    $audio = if ($env:LOCALAI_AUDIO_DIR) { $env:LOCALAI_AUDIO_DIR } else { Join-Path $root "Audio" }
    $Output = Join-Path $audio "Output\speech.wav"
}

$piper = Join-Path $PSScriptRoot "TTS\Scripts\python.exe"
$model = Join-Path $root "Models\TTS\Piper\zh_CN-xiao_ya-medium.onnx"
$resources = Join-Path $root "Models\TTS\Piper\resources"

# --- 环境检查 ---------------------------------------------------------
if (-not (Test-Path -LiteralPath $piper)) {
    throw "Piper not found: $piper"
}

if (-not (Test-Path -LiteralPath $model)) {
    throw "TTS model not found: $model"
}

if (-not (Test-Path -LiteralPath (Join-Path $resources "g2pW\g2pw.onnx"))) {
    throw "Missing local g2pW model in $resources"
}

# --- 输出路径准备 -----------------------------------------------------
$outPath = [System.IO.Path]::GetFullPath($Output)
$outDir = Split-Path -Parent $outPath

if ($outDir -and -not (Test-Path -LiteralPath $outDir)) {
    New-Item -ItemType Directory -Force -Path $outDir | Out-Null
}

if ((Test-Path -LiteralPath $outPath) -and -not $Force) {
    throw "Output already exists: $outPath (use -Force to overwrite)"
}

# --- 合成 -------------------------------------------------------------
$temp = [System.IO.Path]::GetTempFileName()
$oldHub = $env:HF_HUB_OFFLINE
$oldTransformers = $env:TRANSFORMERS_OFFLINE

try {
    $env:HF_HUB_OFFLINE = "1"
    $env:TRANSFORMERS_OFFLINE = "1"
    [System.IO.File]::WriteAllText(
        $temp,
        $Text,
        [System.Text.UTF8Encoding]::new($false)
    )

    $sw = [System.Diagnostics.Stopwatch]::StartNew()

    & $piper -B -X utf8 -m piper_tts `
        -m $model `
        --extra-models-dir $resources `
        -i $temp `
        -f $outPath

    $sw.Stop()

    if ($LASTEXITCODE -ne 0) {
        throw "Piper synthesis failed (exit code $LASTEXITCODE)."
    }

    $size = (Get-Item -LiteralPath $outPath).Length
    Write-Host ("Speech generated: {0} ({1:N1} KB, {2:N2}s)" -f $outPath, ($size / 1KB), $sw.Elapsed.TotalSeconds)
}
finally {
    $env:HF_HUB_OFFLINE = $oldHub
    $env:TRANSFORMERS_OFFLINE = $oldTransformers
    Remove-Item -LiteralPath $temp -ErrorAction SilentlyContinue
}
