#requires -Version 7.2
# The default action verifies a disposable restore. Applying is always explicit.
[CmdletBinding(SupportsShouldProcess, ConfirmImpact='High')]
param([Parameter(Mandatory)][string]$Backup, [switch]$PublicQuotes, [switch]$Apply)
$ErrorActionPreference = 'Stop'
$action = 'verify'
if ($Apply) {
  $target = if ($PublicQuotes) { 'public practice database' } else { 'synthetic practice database' }
  if (!$PSCmdlet.ShouldProcess($target, 'Activate verified backup and retain the previous database under a new name')) { return }
  $action = 'apply'
}
& (Join-Path $PSScriptRoot 'paper-exchange-archive.ps1') -Action $action -Backup $Backup -PublicQuotes:$PublicQuotes
