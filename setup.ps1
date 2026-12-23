# Installs Jarvis on this PC. Safe to run again.
param([string]$RuntimeDir = "D:\JarvisRuntime")
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
New-Item -ItemType Directory -Force "$RuntimeDir\tmp" | Out-Null
$env:PIP_CACHE_DIR = "$RuntimeDir\pip-cache"
$env:TEMP = "$RuntimeDir\tmp"; $env:TMP = $env:TEMP
$python = "$RuntimeDir\venv\Scripts\python.exe"
if (-not (Test-Path $python)) { py -3.12 -m venv "$RuntimeDir\venv" }
& $python -m pip install --disable-pip-version-check -r requirements.txt
if ($LASTEXITCODE) { throw "Package install failed." }
if (-not (Test-Path config.toml)) {
    $text = (Get-Content config.example.toml -Raw -Encoding utf8).Replace('D:/JarvisRuntime', $RuntimeDir.Replace('\', '/'))
    [IO.File]::WriteAllText("$PSScriptRoot\config.toml", $text)
}
& $python -m jarvis.models
if ($LASTEXITCODE) { throw "Model download failed." }
Write-Host "Done. Next: .\jarvis.ps1 --sign-in, then .\jarvis.ps1"
