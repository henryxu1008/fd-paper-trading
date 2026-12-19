param([switch]$Foreground)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root '.venv\Scripts\python.exe'
$Dist = Join-Path $Root 'web\dist\index.html'
$State = Join-Path $env:LOCALAPPDATA 'PaperTradingMvp'
$Stored = Join-Path $State 'pg-credential.xml'
$Container = 'paper-trading-local-pg'
$DbPort = 38582
$AppPort = 38581
$Health = "http://127.0.0.1:$AppPort/health"
if (!(Test-Path -LiteralPath $Python) -or !(Test-Path -LiteralPath $Dist)) {
  throw 'Install and build first: py -m uv sync --locked --python 3.12; cd web; npm ci --ignore-scripts; npm run build -- --mode local-paper'
}
$previous = $env:PAPER_DATABASE_URL
$existing = docker container ls -a --filter "name=^/$($Container)$" --format '{{.Names}}'
if ($LASTEXITCODE) { throw 'Docker is unavailable. Open Docker Desktop, then rerun.' }
if ($existing -eq $Container) {
  $owner = docker inspect --format '{{ index .Config.Labels "com.paper-trading.local" }}' $Container
  $bindings = (docker inspect --format '{{json .HostConfig.PortBindings}}' $Container | ConvertFrom-Json).'5432/tcp'
  if ($owner -ne '1' -or $bindings.Count -ne 1 -or $bindings[0].HostIp -ne '127.0.0.1' -or $bindings[0].HostPort -ne [string]$DbPort) {
    throw 'An unrelated container already uses the expected name. No existing container was changed.'
  }
  if (!(Test-Path -LiteralPath $Stored)) { throw 'Existing local database credential not found. No database was reset.' }
  docker start $Container | Out-Null
  if ($LASTEXITCODE) { throw 'Could not start the simulator database.' }
} else {
  New-Item -ItemType Directory -Force -Path $State | Out-Null
  if (!(Test-Path -LiteralPath $Stored)) {
    $password = [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(24))
    (ConvertTo-SecureString $password -AsPlainText -Force) | Export-Clixml -LiteralPath $Stored
  }
  $env:POSTGRES_PASSWORD = [System.Net.NetworkCredential]::new('', (Import-Clixml -LiteralPath $Stored)).Password
  try {
    docker run --pull never -d --name $Container --label com.paper-trading.local=1 --publish "127.0.0.1:$($DbPort):5432" -e POSTGRES_PASSWORD -e POSTGRES_DB=paper_trading_local postgres:17.2-alpine | Out-Null
    if ($LASTEXITCODE) { throw 'Could not create the isolated PostgreSQL container. Verify the postgres:17.2-alpine image and local port 38582.' }
  } finally {
    Remove-Item Env:POSTGRES_PASSWORD -ErrorAction SilentlyContinue
  }
}
for ($i=0; $i -lt 30; $i++) {
  docker exec $Container pg_isready -h 127.0.0.1 -U postgres -d paper_trading_local 2>$null | Out-Null
  if (!$LASTEXITCODE) { break }
  Start-Sleep -Seconds 1
}
if ($i -eq 30) { throw 'The simulator PostgreSQL did not become ready.' }
$existingApp = try { Invoke-RestMethod -TimeoutSec 2 -Uri $Health } catch { $null }
if ($existingApp.mode -eq 'local_paper') {
  Write-Output "Simulator already running: http://127.0.0.1:$AppPort/"
  return
}
if (Get-NetTCPConnection -LocalPort $AppPort -State Listen -ErrorAction SilentlyContinue) { throw 'Local port 38581 is already occupied.' }
$password = [System.Net.NetworkCredential]::new('', (Import-Clixml -LiteralPath $Stored)).Password
$env:PAPER_DATABASE_URL = "postgresql+asyncpg://postgres:$password@127.0.0.1:$DbPort/paper_trading_local"
try {
  if ($Foreground) {
    Push-Location -LiteralPath $Root
    try { & $Python -m fd_paper_trading.local_paper --port $AppPort } finally { Pop-Location }
  } else {
    $process = Start-Process -FilePath $Python -ArgumentList @('-m','fd_paper_trading.local_paper','--port', $AppPort) -WorkingDirectory $Root -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $State 'app.stdout.log') -RedirectStandardError (Join-Path $State 'app.stderr.log')
    for ($i=0; $i -lt 45; $i++) {
      if ($process.HasExited) { throw 'The simulator process exited during startup. See app.stderr.log in the local simulator state folder.' }
      $h = try { Invoke-RestMethod -TimeoutSec 1 -Uri $Health } catch { $null }
      if ($h.mode -eq 'local_paper') { Write-Output "Simulator ready: http://127.0.0.1:$AppPort/"; return }
      Start-Sleep -Seconds 1
    }
    throw 'The simulator did not report ready.'
  }
} finally {
  $env:PAPER_DATABASE_URL = $previous
}
