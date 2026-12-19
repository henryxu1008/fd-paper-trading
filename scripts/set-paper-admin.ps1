#requires -Version 7.2
[CmdletBinding(SupportsShouldProcess)]
param(
  [Parameter(Mandatory)][string]$Email,
  [Parameter(Mandatory, ParameterSetName='Grant')][switch]$Grant,
  [Parameter(Mandatory, ParameterSetName='Revoke')][switch]$Revoke,
  [switch]$PublicQuotes
)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root '.venv\Scripts\python.exe'
$State = Join-Path $env:LOCALAPPDATA $(if ($PublicQuotes) { 'PaperTradingPublic' } else { 'PaperTradingExchange' })
$Stored = Join-Path $State 'pg-credential.xml'
$Container = if ($PublicQuotes) { 'paper-trading-public-pg' } else { 'paper-trading-exchange-pg' }
$DbPort = if ($PublicQuotes) { 39082 } else { 38982 }
if (!$Grant -and !$Revoke) { throw 'Choose -Grant or -Revoke.' }
if (!$PSCmdlet.ShouldProcess("$Container / $Email", "$($PSCmdlet.ParameterSetName) administrator access and revoke credentials")) { return }

$owner = docker inspect --format '{{ index .Config.Labels "com.paper-trading.local" }}' $Container
$bindings = (docker inspect --format '{{json .NetworkSettings.Ports}}' $Container | ConvertFrom-Json).'5432/tcp'
if ($owner -ne '1' -or $bindings.Count -ne 1 -or $bindings[0].HostIp -ne '127.0.0.1' -or $bindings[0].HostPort -ne [string]$DbPort) {
  throw 'Start the selected paper exchange before changing roles.'
}
$arguments = @('-m','fd_paper_trading.paper_exchange.admin_cli',"--email=$Email")
$arguments += if ($Grant) { '--grant' } else { '--revoke' }
if ($PublicQuotes) { $arguments += '--public-quotes' }
$previous = $env:PAPER_DATABASE_URL
Push-Location -LiteralPath $Root
try {
  $password = [System.Net.NetworkCredential]::new('', (Import-Clixml -LiteralPath $Stored)).Password
  $env:PAPER_DATABASE_URL = "postgresql+asyncpg://postgres:$password@127.0.0.1:$DbPort/paper_trading_local"
  & $Python @arguments
  if ($LASTEXITCODE) { throw 'Role change failed.' }
} finally {
  $env:PAPER_DATABASE_URL = $previous
  Pop-Location
}
