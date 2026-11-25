param(
  [Parameter(Mandatory)][string]$OutputPath
)
$ErrorActionPreference = 'Stop'
$project = Split-Path -Parent $PSScriptRoot
$destination = [System.IO.Path]::GetFullPath($OutputPath)
$parent = Split-Path -Parent $destination
New-Item -ItemType Directory -Force -Path $parent | Out-Null
# Explicit inputs avoid copying local backups, runtime state and test outputs.
python "$PSScriptRoot/package_b300_pi.py" $destination
if ($LASTEXITCODE -ne 0) { throw "Packaging failed: $LASTEXITCODE" }
$hash = (Get-FileHash -LiteralPath $destination -Algorithm SHA256).Hash.ToLowerInvariant()
"$hash  $([System.IO.Path]::GetFileName($destination))" | Set-Content -Encoding ascii -LiteralPath "$destination.sha256"
Write-Output "Package: $destination"
Write-Output "SHA256: $hash"
