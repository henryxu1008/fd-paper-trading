#requires -Version 7.2
# Host-only operator tools. Protect the independent archive key with Windows DPAPI.
[CmdletBinding()]
param([Parameter(Mandatory)][ValidateSet('create', 'verify', 'apply')][string]$Action, [string]$Backup, [switch]$PublicQuotes)
$ErrorActionPreference = 'Stop'
if (!$IsWindows) { throw 'Use the Windows account that owns this practice exchange.' }
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'
if (!(Test-Path -LiteralPath $python -PathType Leaf)) { throw 'Prepare the paper-exchange environment first.' }
$state = Join-Path $env:LOCALAPPDATA $(if ($PublicQuotes) { 'PaperTradingPublic' } else { 'PaperTradingExchange' })
$keyFile = Join-Path $state 'backup-key.xml'
$factorFile = Join-Path $state 'totp-key.xml'
if ($Action -eq 'create') {
  if (!(Test-Path -LiteralPath $state -PathType Container)) { throw 'Start this venue before its first backup.' }
  if (!(Test-Path -LiteralPath $keyFile)) {
    $key = [Convert]::ToBase64String([Security.Cryptography.RandomNumberGenerator]::GetBytes(32)).Replace('+','-').Replace('/','_')
    (ConvertTo-SecureString $key -AsPlainText -Force) | Export-Clixml -LiteralPath $keyFile -NoClobber
    $key = $null
  }
  if (!$Backup) {
    $directory = Join-Path $state 'Backups'
    New-Item -ItemType Directory -Path $directory -Force | Out-Null
    $Backup = Join-Path $directory ("exchange-" + [DateTime]::UtcNow.ToString("yyyyMMdd-HHmmss-fff") + ".fdbackup")
  }
}
if (!$Backup -or !(Test-Path -LiteralPath $keyFile -PathType Leaf)) { throw 'The archive and original local backup key are required.' }
$file = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Backup)
$arguments = @('-m','fd_paper_trading.paper_exchange.database_backup', $Action, $file)
if ($PublicQuotes) { $arguments += '--public' }
$previousKey = $env:PAPER_BACKUP_KEY
$previousFactor = $env:PAPER_TOTP_KEY
try {
  $env:PAPER_BACKUP_KEY = [System.Net.NetworkCredential]::new('', (Import-Clixml -LiteralPath $keyFile)).Password
  $env:PAPER_TOTP_KEY = $null
  if ($Action -ne 'create' -and (Test-Path -LiteralPath $factorFile -PathType Leaf)) {
    $env:PAPER_TOTP_KEY = [System.Net.NetworkCredential]::new('', (Import-Clixml -LiteralPath $factorFile)).Password
  }
  & $python @arguments
  if ($LASTEXITCODE) { throw 'Exchange archive operation failed. Check the error above.' }
} finally {
  $env:PAPER_BACKUP_KEY = $previousKey
  $env:PAPER_TOTP_KEY = $previousFactor
}
