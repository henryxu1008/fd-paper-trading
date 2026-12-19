#requires -Version 7.2
# The first launch prepares this checkout. Reuse the existing build for offline launches.
[CmdletBinding()]
param([switch]$Foreground, [switch]$Rebuild, [switch]$PublicQuotes)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root '.venv\Scripts\python.exe'

Push-Location -LiteralPath $Root
try {
  docker info --format '{{.ServerVersion}}' | Out-Null
  if ($LASTEXITCODE) { throw 'Open Docker Desktop and wait for the engine to start.' }
  $name = if ($PublicQuotes) { 'paper-trading-public-pg' } else { 'paper-trading-exchange-pg' }
  $container = docker container ls -a --filter "name=^/$($name)$" --format '{{.Names}}'
  if ($LASTEXITCODE) { throw 'Cannot check the simulator database.' }
  if (!$container) {
    docker image inspect --format '{{.Id}}' postgres:17.2-alpine 2>$null | Out-Null
    if ($LASTEXITCODE) { throw 'The database image is missing. Run docker pull postgres:17.2-alpine first.' }
  }

  $sync = !(Test-Path -LiteralPath $Python)
  if (!$sync) {
    & $Python -c 'import fd_paper_trading, asyncpg, numpy, uvicorn, websockets, yfinance, helpdesk, psycopg, cryptography.fernet, async_lru' 2>$null
    $sync = $LASTEXITCODE -ne 0
  }
  if ($sync -or $Rebuild) {
    if (Get-Command uv -ErrorAction SilentlyContinue) {
      uv sync --locked --inexact --group paper-exchange --python 3.12
    } else {
      py -m uv sync --locked --inexact --group paper-exchange --python 3.12
    }
    if ($LASTEXITCODE) { throw 'Python setup failed. Install uv with py -m pip install uv, then retry.' }
  }

  Push-Location -LiteralPath (Join-Path $Root 'web')
  try {
    $index = Get-Item -LiteralPath 'dist-exchange\index.html' -ErrorAction SilentlyContinue
    $inputs = Get-ChildItem -LiteralPath src, public -Recurse -File
    $inputs += Get-Item -LiteralPath 'index.html', 'package.json', 'package-lock.json', 'vite.config.ts', 'tsconfig.json'
    if ($Rebuild -or !$index -or ($inputs.LastWriteTimeUtc -gt $index.LastWriteTimeUtc)) {
      $modules = Get-Item -LiteralPath node_modules -ErrorAction SilentlyContinue
      $installed = Get-Item -LiteralPath 'node_modules\.package-lock.json' -ErrorAction SilentlyContinue
      if (!$installed -or $installed.LastWriteTimeUtc -lt (Get-Item 'package-lock.json').LastWriteTimeUtc) {
        if ($modules.LinkType) { throw 'web/node_modules is linked. Prepare the locked web dependencies in this checkout before building.' }
        npm ci --ignore-scripts --no-audit --no-fund
        if ($LASTEXITCODE) { throw 'Installing the locked web packages failed.' }
      }
      npm run build:exchange
      if ($LASTEXITCODE) { throw 'The paper exchange frontend failed to build.' }
    }
  } finally { Pop-Location }

  & (Join-Path $PSScriptRoot 'start-paper-local.ps1') -Exchange -PublicQuotes:$PublicQuotes -Foreground:$Foreground
} finally { Pop-Location }
