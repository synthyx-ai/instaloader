$ErrorActionPreference = 'Stop'
$python = Join-Path $PSScriptRoot '.venv-desktop\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) { & (Join-Path $PSScriptRoot 'setup.ps1') }
& $python (Join-Path $PSScriptRoot 'desktop.py')
if ($LASTEXITCODE) { throw "InstaVault exited with code $LASTEXITCODE." }
