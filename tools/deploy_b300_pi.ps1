param(
  [Parameter(Mandatory)][string]$PiHost,
  [string]$User = 'admin',
  [Parameter(Mandatory)][string]$UartPort,
  [ValidateSet('uart', 'rs485')][string]$Link,
  [string]$InstallRoot = '/opt/b300-gateway',
  [string]$WebBind = '0.0.0.0',
  [int]$WebPort = 8080
)
$ErrorActionPreference = 'Stop'

function Assert-NativeSuccess([string]$Step) {
  if ($LASTEXITCODE -ne 0) {
    throw "$Step failed with exit code $LASTEXITCODE"
  }
}

$stableUart = ($UartPort -eq '/dev/serial0') -or ($UartPort -like '/dev/serial/by-id/*')
if (-not $stableUart) { throw 'UartPort must be /dev/serial0 or /dev/serial/by-id/...' }
$project = Split-Path -Parent $PSScriptRoot
$archive = Join-Path $env:TEMP 'b300-gateway-deploy.tar.gz'
& "$PSScriptRoot/package_b300_pi.ps1" -OutputPath $archive
Assert-NativeSuccess 'Create deployment archive'
scp $archive "${User}@${PiHost}:/tmp/b300-gateway-deploy.tar.gz"
Assert-NativeSuccess 'Upload deployment archive'
$linkOption = if ($Link) { " --link $Link" } else { "" }
$remote = "sudo rm -rf /tmp/b300-gateway-stage && mkdir -p /tmp/b300-gateway-stage && tar --delay-directory-restore -xzf /tmp/b300-gateway-deploy.tar.gz -C /tmp/b300-gateway-stage && chmod -R u+rwX,go+rX /tmp/b300-gateway-stage && sudo bash /tmp/b300-gateway-stage/tools/install_pi_gateway.sh --source /tmp/b300-gateway-stage --user $User --uart $UartPort --root $InstallRoot --web-bind $WebBind --web-port ${WebPort}${linkOption}"
ssh -t "${User}@${PiHost}" $remote
Assert-NativeSuccess 'Install gateway on Raspberry Pi'
Remove-Item -LiteralPath $archive
