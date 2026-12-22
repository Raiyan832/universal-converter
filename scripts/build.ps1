# Source build on Windows x64 with Python 3.12. Dependencies stay in this checkout.
[CmdletBinding()]
param(
    [string]$Python = "python",
    [string]$Environment = ".venv",
    [string]$Destination = "dist\UniversalConverter",
    [switch]$Download,
    [switch]$Office,
    [switch]$Voices,
    [switch]$Archives,
    [switch]$Zip,
    [switch]$Test
)
$ErrorActionPreference = "Stop"
function Invoke-ConverterStep([string]$Program, [string[]]$Arguments) {
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Build step failed with exit code $LASTEXITCODE" }
}
Push-Location (Join-Path $PSScriptRoot "..")
try {
    $venvPython = Join-Path $Environment "Scripts\python.exe"
    if (-not (Test-Path -LiteralPath $venvPython)) {
        if (-not $Download) { throw "No environment at $Environment. Specify -Download for first installation." }
        Invoke-ConverterStep $Python @("-m", "venv", $Environment)
    }
    Invoke-ConverterStep $venvPython @("-c", "import sys; assert sys.version_info[:2] == (3, 12) and sys.maxsize > 2**32, 'Requires Python 3.12 x64'")
    $native = @("-X", "utf8", "scripts\prepare_tools.py")
    $models = @("-X", "utf8", "scripts\prepare_models.py", "--neural", "diarization")
    $build = @("-X", "utf8", "scripts\build.py", "--output", $Destination)
    if ($Download) {
        Invoke-ConverterStep $venvPython @("-m", "pip", "install", "--disable-pip-version-check", "--only-binary=:all:", "--require-hashes", "-r", "requirements.lock", "-r", "requirements-dev.lock")
        $native += "--download"
    } else {
        $models = @("-X", "utf8", "scripts\prepare_models.py", "--offline", "--neural", "diarization")
    }
    if ($Office) {
        $native += "--office"
        $build += "--office"
    }
    if ($Voices) {
        $models += "kokoro"
        $build += "--voices"
    }
    if ($Archives) {
        $reader = @("-X", "utf8", "scripts\prepare_archive.py")
        if ($Download) { $reader += "--download" }
        Invoke-ConverterStep $venvPython $reader
        $build += "--archives"
    }
    if ($Zip) { $build += "--zip" }
    Invoke-ConverterStep $venvPython @("-m", "pip", "check")
    Invoke-ConverterStep $venvPython $native
    Invoke-ConverterStep $venvPython $models
    if ($Test) {
        Invoke-ConverterStep $venvPython @("-X", "utf8", "scripts\qa.py", "--label", "full")
    }
    Invoke-ConverterStep $venvPython $build
} finally {
    Pop-Location
}
