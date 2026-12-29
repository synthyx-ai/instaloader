$ErrorActionPreference = 'Stop'
$python = Join-Path $PSScriptRoot '.venv-desktop\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) { & (Join-Path $PSScriptRoot 'setup.ps1') }
Push-Location $PSScriptRoot
try {
    & $python -m PyInstaller --noconfirm --clean .\InstaVault.spec
    if ($LASTEXITCODE) { throw 'Packaging failed.' }
    Get-Item -LiteralPath '.\dist\Synthyx InstaVault\Synthyx InstaVault.exe'
}
finally {
    Pop-Location
}
