# Launch Trading Intelligence Desktop Application
Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ScriptDir

Write-Host "==============================================================================" -ForegroundColor Cyan
Write-Host "Launching JARVIS Trading Intelligence Desktop Application v2.3.0..." -ForegroundColor Green
Write-Host "Architecture: Independent Standalone JARVIS (DualMind-Free)" -ForegroundColor Cyan
Write-Host "Target Scope: NSE, BSE, Quotex Research, External FX/Crypto Research" -ForegroundColor Yellow
Write-Host "Safety Mode: Paper/Research Only (Live Trading Disabled)" -ForegroundColor Yellow
Write-Host "Platform: Native Windows 10/11" -ForegroundColor Yellow
Write-Host "==============================================================================" -ForegroundColor Cyan

$VenvPython = Join-Path $ScriptDir ".venv\Scripts\python.exe"
if (-not (Test-Path $VenvPython)) {
    Write-Error "Virtual environment not found at $VenvPython. Run setup_environment.ps1 first."
    exit 1
}

& $VenvPython -m desktop.app @args
