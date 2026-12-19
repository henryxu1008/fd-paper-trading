#requires -Version 7.2
# Keep both the database container and the protected local credential for the next launch.
[CmdletBinding(SupportsShouldProcess)]
param([switch]$KeepDatabaseRunning, [switch]$PublicQuotes)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root '.venv\Scripts\python.exe'
$Container = if ($PublicQuotes) { 'paper-trading-public-pg' } else { 'paper-trading-exchange-pg' }
$AppPort = if ($PublicQuotes) { 39081 } else { 38981 }
$DbPort = if ($PublicQuotes) { 39082 } else { 38982 }
$Suffix = if ($PublicQuotes) { ' --public-quotes' } else { '' }
$Listener = Get-NetTCPConnection -State Listen -LocalPort $AppPort -LocalAddress 127.0.0.1 -ErrorAction SilentlyContinue
if ($Listener) {
  $OwnerId = $Listener.OwningProcess
  $Server = Get-CimInstance Win32_Process -Filter "ProcessId = $OwnerId"
  $Parent = Get-CimInstance Win32_Process -Filter "ProcessId = $($Server.ParentProcessId)"
  # Windows venv Python sometimes forwards to the base interpreter in a child process.
  if ($Server.CommandLine -notmatch "\s-m fd_paper_trading\.local_paper --port $AppPort --exchange$Suffix\s*$" -or
      ($Server.ExecutablePath -ne $Python -and $Parent.ExecutablePath -ne $Python)) {
    throw "Port $AppPort belongs to a different process or checkout. No service was stopped."
  }
  if ($PSCmdlet.ShouldProcess("FD Paper on 127.0.0.1:$AppPort (PID $OwnerId)", 'Stop local simulator')) {
    Stop-Process -Id $OwnerId
    Wait-Process -Id $OwnerId -Timeout 10 -ErrorAction SilentlyContinue
    # Windows may briefly report the old listener after Python has exited.
    # Never stop a replacement process if another service binds the same port.
    $Deadline = [DateTime]::UtcNow.AddSeconds(5)
    do {
      $Remaining = Get-NetTCPConnection -LocalPort $AppPort -State Listen -ErrorAction SilentlyContinue
      if (!$Remaining -or $Remaining.OwningProcess -ne $OwnerId) { break }
      Start-Sleep -Milliseconds 200
    } while ([DateTime]::UtcNow -lt $Deadline)
    if ($Remaining) {
      throw 'The port is still occupied. The database was left running.'
    }
  }
}
if (!$KeepDatabaseRunning) {
  $Running = docker container ls --filter "name=^/$($Container)$" --format '{{.Names}}'
  if ($LASTEXITCODE) { throw 'Could not check Docker. The database was left untouched.' }
  if ($Running -eq $Container) {
    $Owner = docker inspect --format '{{ index .Config.Labels "com.paper-trading.local" }}' $Container
    $Binding = docker port $Container 5432/tcp
    if ($Owner -ne '1' -or $Binding -ne "127.0.0.1:$DbPort") {
      throw 'Container identity mismatch. The database was left running.'
    }
    if ($PSCmdlet.ShouldProcess($Container, 'Stop local PostgreSQL and keep its data')) {
      docker stop --timeout 15 $Container | Out-Null
      if ($LASTEXITCODE) { throw 'Could not stop local simulator PostgreSQL.' }
    }
  }
}
if (!$WhatIfPreference) { Write-Output 'Local paper exchange stopped. Its saved data has been retained.' }
