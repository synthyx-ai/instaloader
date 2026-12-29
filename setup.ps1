[CmdletBinding()]
param([switch]$Shortcut)
$ErrorActionPreference = 'Stop'
$python = Join-Path $PSScriptRoot '.venv-desktop\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) {
    py -3.10 -m venv (Join-Path $PSScriptRoot '.venv-desktop')
    if ($LASTEXITCODE) { throw 'Could not create Python 3.10 virtual environment.' }
}
& $python -m pip install -r (Join-Path $PSScriptRoot 'requirements-desktop.txt')
if ($LASTEXITCODE) { throw 'Installing desktop requirements failed.' }
if ($Shortcut) {
    $linkPath = Join-Path ([Environment]::GetFolderPath('Desktop')) 'Synthyx InstaVault.lnk'
    if (Test-Path -LiteralPath $linkPath) { throw "Shortcut already exists at $linkPath" }
    $link = (New-Object -ComObject WScript.Shell).CreateShortcut($linkPath)
    $link.TargetPath = Join-Path $PSScriptRoot '.venv-desktop\Scripts\pythonw.exe'
    $link.Arguments = '"' + (Join-Path $PSScriptRoot 'desktop.py') + '"'
    $link.WorkingDirectory = $PSScriptRoot
    $link.IconLocation = Join-Path $PSScriptRoot 'instavault\resources\vault.ico'
    $link.Save()
}
Write-Output "Ready. Run .\run.ps1"
