# Setup Virtual Environment and Dependencies
Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ScriptDir

Write-Host "==============================================================================" -ForegroundColor Cyan
Write-Host "Setting Up JARVIS Trading Intelligence Platform v2.3.0 Environment..." -ForegroundColor Green
Write-Host "Architecture: Independent Standalone JARVIS (DualMind-Free)" -ForegroundColor Cyan
Write-Host "==============================================================================" -ForegroundColor Cyan

$VenvDir = Join-Path $ScriptDir ".venv"
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"

if (-not (Test-Path $VenvDir)) {
    Write-Host "[1/4] Creating virtual environment (.venv)..." -ForegroundColor Yellow
    python -m venv .venv
} else {
    Write-Host "[1/4] Virtual environment already exists at $VenvDir" -ForegroundColor Green
}

Write-Host "[2/4] Installing pinned dependencies from requirements.txt..." -ForegroundColor Yellow
& $VenvPython -m pip install --upgrade pip
& $VenvPython -m pip install -r requirements.txt

Write-Host "[3/4] Installing package in editable mode..." -ForegroundColor Yellow
& $VenvPython -m pip install -e . --no-deps

Write-Host "[4/4] Ensuring writable runtime directories exist (preserving existing data)..." -ForegroundColor Yellow
foreach ($rel in @("data\ledger", "data\paper_trading", "data\learning\datasets", "data\learning\reports", "data\universe\quotex\candles", "logs", "models_store")) {
    New-Item -ItemType Directory -Force -Path (Join-Path $ScriptDir $rel) | Out-Null
}

Write-Host "==============================================================================" -ForegroundColor Cyan
Write-Host "Setup Complete (v2.3.0 — Independent JARVIS, DualMind-Free)!" -ForegroundColor Green
Write-Host "Paper/Research Only safety defaults preserved." -ForegroundColor Yellow
Write-Host "Run .\launch_app.ps1 or .\run_tests.ps1" -ForegroundColor Green
Write-Host "==============================================================================" -ForegroundColor Cyan
