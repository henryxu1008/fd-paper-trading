#requires -Version 7.2
[CmdletBinding()]
param([string]$Backup, [switch]$PublicQuotes)
$ErrorActionPreference = 'Stop'
& (Join-Path $PSScriptRoot 'paper-exchange-archive.ps1') -Action create -Backup $Backup -PublicQuotes:$PublicQuotes
