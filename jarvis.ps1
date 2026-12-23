# Starts Jarvis. Options: --text, --sign-in, --connect-flow, --devices
Set-Location $PSScriptRoot
$line = Select-String -Path config.toml -Pattern '^\s*runtime_dir\s*=\s*"([^"]+)"' | Select-Object -First 1
if (-not $line) { throw "config.toml is missing. Run setup.ps1 first." }
& "$($line.Matches[0].Groups[1].Value)/venv/Scripts/python.exe" -m jarvis @args
