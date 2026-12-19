#requires -Version 7.2
param([switch]$Browser)
# Use a disposable database for matching, concurrent wallet writes and settlement tests.
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root '.venv\Scripts\python.exe'
$Compute = if ($env:FD_QUANT_REPO) { $env:FD_QUANT_REPO } else { Join-Path (Split-Path -Parent $Root) 'fd-quant' }
if (!(Test-Path -LiteralPath $Python)) { throw 'Run py -m uv sync --locked --python 3.12 in the project first.' }
if (!(Test-Path -LiteralPath (Join-Path $Compute 'fd_quant\compute\server.py'))) {
  throw 'The shared test fixture needs a runnable fd-quant checkout. Set FD_QUANT_REPO as shown in README.local-paper.md.'
}
$Original = $env:FD_EXCHANGE_TEST_URL
$OriginalPassword = $env:POSTGRES_PASSWORD
$ContainerId = $null
Push-Location -LiteralPath $Root
try {
  $env:POSTGRES_PASSWORD = [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(24))
  $ContainerId = docker run --pull never --rm -d --publish '127.0.0.1::5432' --tmpfs /var/lib/postgresql/data -e POSTGRES_PASSWORD -e POSTGRES_DB=paper_trading_local postgres:17.2-alpine
  if ($LASTEXITCODE -or $ContainerId -notmatch '^[a-f0-9]{64}$') { throw 'Could not launch disposable PostgreSQL' }
  $Binding = docker port $ContainerId 5432/tcp
  if ($LASTEXITCODE -or $Binding -notmatch '^127\.0\.0\.1:(\d+)$') { throw 'Expected a loopback test port' }
  $env:FD_EXCHANGE_TEST_URL = "postgresql+asyncpg://postgres:$($env:POSTGRES_PASSWORD)@$Binding/paper_trading_local"
  $env:POSTGRES_PASSWORD = $OriginalPassword
  for ($i=0; $i -lt 30; $i++) {
    docker exec $ContainerId pg_isready -h 127.0.0.1 -U postgres -d paper_trading_local | Out-Null
    if (!$LASTEXITCODE) { break }
    Start-Sleep -Seconds 1
  }
  if ($i -eq 30) { throw 'Test database did not start' }
  & $Python -m pytest tests/test_paper_exchange.py tests/test_exchange_review.py tests/test_exchange_security.py `
    tests/test_exchange_authenticator.py tests/test_exchange_strategies.py tests/test_exchange_support.py `
    tests/test_exchange_community.py tests/test_exchange_risk.py tests/test_exchange_terminal.py tests/unit/test_exchange_market.py `
    tests/test_exchange_operations.py tests/test_exchange_bots.py tests/test_exchange_stress.py tests/test_exchange_workshop.py `
    tests/test_exchange_advanced.py tests/test_exchange_accounting.py tests/test_exchange_laboratory.py `
    tests/test_exchange_social.py tests/test_exchange_runtime.py `
    tests/test_exchange_assistant.py tests/test_exchange_governance.py `
    tests/test_exchange_developer.py tests/test_exchange_webhooks.py tests/test_exchange_sdk.py tests/test_exchange_receiver.py `
    tests/unit/test_exchange_feeds.py tests/unit/test_exchange_archive.py `
    tests/unit/test_exchange_research.py tests/unit/test_exchange_valuation.py --tb=short -ra
  if ($LASTEXITCODE) { throw 'Practice venue tests failed' }
  & $Python scripts/verify-paper-recovery.py
  if ($LASTEXITCODE) { throw 'Isolated archive and recovery checks failed' }
  & $Python scripts/check-exchange-load.py
  if ($LASTEXITCODE) { throw 'Market snapshot load check failed' }
  if ($Browser) {
    Push-Location -LiteralPath (Join-Path $Root 'web')
    try {
      npm run build:exchange
      if ($LASTEXITCODE) { throw 'Exchange build failed' }
      npx playwright test --config playwright.exchange.config.ts
      if ($LASTEXITCODE) { throw 'Practice venue browser checks failed' }
    } finally { Pop-Location }
  }
} finally {
  $env:POSTGRES_PASSWORD = $OriginalPassword
  $env:FD_EXCHANGE_TEST_URL = $Original
  if ($ContainerId -match '^[a-f0-9]{64}$') { docker stop --timeout 5 $ContainerId | Out-Null }
  Pop-Location
}
