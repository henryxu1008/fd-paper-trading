param(
  [switch]$Foreground, [switch]$Exchange, [switch]$PublicQuotes,
  [guid]$BinanceTestnetOwner = [guid]::Empty, [guid]$OkxDemoOwner = [guid]::Empty,
  [ValidateSet('global','us','eea')][string]$OkxDemoSite = $(if ($null -eq $env:FD_SANDBOX_OKX_SITE) { 'global' } else { $env:FD_SANDBOX_OKX_SITE }),
  [switch]$EnableSandboxOrders, [switch]$UseExchangeVault
)
if ($PublicQuotes -and !$Exchange) { throw 'Public quotes require the dedicated paper exchange.' }
if ($UseExchangeVault -and (!$Exchange -or $BinanceTestnetOwner -ne [guid]::Empty -or $OkxDemoOwner -ne [guid]::Empty)) {
  throw 'The vault is only for the dedicated exchange. Choose the owner and registered site in the local wizard.'
}
if (!$UseExchangeVault -and $EnableSandboxOrders -and $BinanceTestnetOwner -eq [guid]::Empty -and $OkxDemoOwner -eq [guid]::Empty) {
  throw 'Choose a testnet or demo account owner before enabling simulated orders.'
}
if (!$Exchange -and ($BinanceTestnetOwner -ne [guid]::Empty -or $OkxDemoOwner -ne [guid]::Empty)) {
  throw 'Test accounts require the dedicated paper exchange.'
}
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root '.venv\Scripts\python.exe'
$BuildMode = if ($Exchange) { 'paper-exchange' } else { 'local-paper' }
$Dist = Join-Path $Root "web\$(if ($Exchange) { 'dist-exchange' } else { 'dist' })\index.html"
$State = Join-Path $env:LOCALAPPDATA $(if ($PublicQuotes) { 'PaperTradingPublic' } elseif ($Exchange) { 'PaperTradingExchange' } else { 'PaperTradingMvp' })
$Stored = Join-Path $State 'pg-credential.xml'
$Container = if ($Exchange) { 'paper-trading-exchange-pg' } else { 'paper-trading-local-pg' }
$DbPort = if ($Exchange) { 38982 } else { 38582 }
$AppPort = if ($Exchange) { 38981 } else { 38581 }
if ($PublicQuotes) {
  $Container = 'paper-trading-public-pg'
  $DbPort = 39082
  $AppPort = 39081
}
$AppArgs = @('-m','fd_paper_trading.local_paper','--port', $AppPort)
if ($Exchange) { $AppArgs += '--exchange' }
if ($PublicQuotes) { $AppArgs += '--public-quotes' }
$Health = "http://127.0.0.1:$AppPort/health"
if (!(Test-Path -LiteralPath $Python) -or !(Test-Path -LiteralPath $Dist)) {
  throw "Install and build first: py -m uv sync --locked --python 3.12; cd web; npm ci --ignore-scripts; npm run build -- --mode $BuildMode"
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
  $previousPassword = $env:POSTGRES_PASSWORD
  $env:POSTGRES_PASSWORD = [System.Net.NetworkCredential]::new('', (Import-Clixml -LiteralPath $Stored)).Password
  try {
    docker run --pull never -d --name $Container --label com.paper-trading.local=1 --publish "127.0.0.1:$($DbPort):5432" -e POSTGRES_PASSWORD -e POSTGRES_DB=paper_trading_local postgres:17.2-alpine | Out-Null
    if ($LASTEXITCODE) { throw "Could not create the isolated PostgreSQL container. Verify the postgres:17.2-alpine image and local port $DbPort." }
  } finally {
    $env:POSTGRES_PASSWORD = $previousPassword
  }
}
for ($i=0; $i -lt 30; $i++) {
  docker exec $Container pg_isready -h 127.0.0.1 -U postgres -d paper_trading_local 2>$null | Out-Null
  if (!$LASTEXITCODE) { break }
  Start-Sleep -Seconds 1
}
if ($i -eq 30) { throw 'The simulator PostgreSQL did not become ready.' }
$existingApp = try { Invoke-RestMethod -TimeoutSec 2 -Uri $Health } catch { $null }
if ($existingApp.mode -eq 'local_paper' -and [bool]$existingApp.exchange -eq [bool]$Exchange) {
  if (($existingApp.quotes -eq 'public') -ne [bool]$PublicQuotes) { throw 'Quote source mismatch. The existing simulator was not changed.' }
  Write-Output "Simulator already running: http://127.0.0.1:$AppPort/"
  if ($Exchange) { Write-Output 'The existing service keeps its original demo site and credentials.' }
  return
}
if (Get-NetTCPConnection -LocalPort $AppPort -State Listen -ErrorAction SilentlyContinue) { throw "Local port $AppPort is already occupied." }
$previousFactorKey = $env:PAPER_TOTP_KEY
if ($Exchange) {
  # One persistent key per venue, separate from both PostgreSQL and the rotating JWT secret.
  $factorFile = Join-Path $State 'totp-key.xml'
  if (!(Test-Path -LiteralPath $factorFile)) {
    $table = docker exec $Container psql -U postgres -d paper_trading_local -Atc "SELECT to_regclass('public.exchange_authenticators') IS NOT NULL"
    if ($LASTEXITCODE -or $table -notin @('t', 'f')) { throw 'Cannot check the authenticator database.' }
    $enrolled = 'f'
    if ($table -eq 't') {
      $enrolled = docker exec $Container psql -U postgres -d paper_trading_local -Atc 'SELECT EXISTS (SELECT 1 FROM exchange_authenticators WHERE last_counter IS NOT NULL)'
      if ($LASTEXITCODE -or $enrolled -notin @('t', 'f')) { throw 'Cannot check authenticator enrollment.' }
    }
    if ($enrolled -eq 'f') {
      $key = [Convert]::ToBase64String([Security.Cryptography.RandomNumberGenerator]::GetBytes(32)).Replace('+','-').Replace('/','_')
      (ConvertTo-SecureString $key -AsPlainText -Force) | Export-Clixml -LiteralPath $factorFile -NoClobber
    }
  }
}
$sandboxPrevious = @{}
$password = [System.Net.NetworkCredential]::new('', (Import-Clixml -LiteralPath $Stored)).Password
$env:PAPER_DATABASE_URL = "postgresql+asyncpg://postgres:$password@127.0.0.1:$DbPort/paper_trading_local"
try {
  if ($Exchange) {
    $sandboxPrevious['FD_EXCHANGE_VAULT'] = $env:FD_EXCHANGE_VAULT
    if ($UseExchangeVault) {
      $env:FD_EXCHANGE_VAULT = if ($PublicQuotes) { 'public' } else { 'practice' }
      foreach ($venue in 'BINANCE','OKX') {
        $name = "FD_SANDBOX_${venue}_ENABLED"
        $sandboxPrevious[$name] = [Environment]::GetEnvironmentVariable($name)
        [Environment]::SetEnvironmentVariable($name, [string][int]$EnableSandboxOrders.IsPresent)
      }
    } elseif ($env:FD_EXCHANGE_VAULT) {
      throw 'Use -UseExchangeVault to select the system vault for this instance.'
    }
    $sandboxPrevious['FD_SANDBOX_OKX_SITE'] = $env:FD_SANDBOX_OKX_SITE
    $env:FD_SANDBOX_OKX_SITE = $OkxDemoSite.ToLowerInvariant()
    $env:PAPER_TOTP_KEY = $null
    if (Test-Path -LiteralPath $factorFile) {
      try {
        $env:PAPER_TOTP_KEY = [System.Net.NetworkCredential]::new('', (Import-Clixml -LiteralPath $factorFile)).Password
      } catch {
        Write-Warning 'Cannot unlock the local authenticator key with this Windows identity.'
      }
    }
    if (!$env:PAPER_TOTP_KEY) {
      Write-Warning 'Authenticator key missing. Restore the original totp-key.xml. Enrolled accounts still require a backup code.'
    }
  }
  # Prompt only after dependencies, Docker and the database are ready. Never
  # send these values to the frontend, a command line or the state directory.
  foreach ($venue in 'BINANCE','OKX') {
    $uid = if ($venue -eq 'OKX') { $OkxDemoOwner } else { $BinanceTestnetOwner }
    if ($uid -eq [guid]::Empty) { continue }
    $label = if ($venue -eq 'OKX') { "OKX Demo ($env:FD_SANDBOX_OKX_SITE)" } else { 'Binance Spot Testnet' }
    $fields = @('OWNER','ENABLED','KEY','SECRET')
    if ($venue -eq 'OKX') { $fields += 'PASSPHRASE' }
    foreach ($field in $fields) {
      $name = "FD_SANDBOX_${venue}_$field"
      $sandboxPrevious[$name] = [Environment]::GetEnvironmentVariable($name)
      if ($field -eq 'OWNER') {
        [Environment]::SetEnvironmentVariable($name, $uid.ToString())
      } elseif ($field -eq 'ENABLED') {
        [Environment]::SetEnvironmentVariable($name, [string][int]$EnableSandboxOrders.IsPresent)
      } else {
        $value = Read-Host "$label $field (simulation only)" -AsSecureString
        try {
          if (!$value.Length) { throw "Missing $label $field" }
          [Environment]::SetEnvironmentVariable($name, [System.Net.NetworkCredential]::new('', $value).Password)
        } finally { $value.Dispose() }
      }
    }
  }
  if ($Foreground) {
    Push-Location -LiteralPath $Root
    try { & $Python @AppArgs } finally { Pop-Location }
  } else {
    $process = Start-Process -FilePath $Python -ArgumentList $AppArgs -WorkingDirectory $Root -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $State 'app.stdout.log') -RedirectStandardError (Join-Path $State 'app.stderr.log')
    for ($i=0; $i -lt 45; $i++) {
      if ($process.HasExited) { throw 'The simulator process exited during startup. See app.stderr.log in the local simulator state folder.' }
      $h = try { Invoke-RestMethod -TimeoutSec 1 -Uri $Health } catch { $null }
      if ($h.mode -eq 'local_paper' -and [bool]$h.exchange -eq [bool]$Exchange) { Write-Output "Simulator ready: http://127.0.0.1:$AppPort/"; return }
      Start-Sleep -Seconds 1
    }
    throw 'The simulator did not report ready.'
  }
} finally {
  foreach ($name in $sandboxPrevious.Keys) {
    [Environment]::SetEnvironmentVariable($name, $sandboxPrevious[$name])
  }
  $env:PAPER_DATABASE_URL = $previous
  $env:PAPER_TOTP_KEY = $previousFactorKey
}
