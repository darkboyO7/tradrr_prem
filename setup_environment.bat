@echo off
setlocal
title Environment Setup - Trading Intelligence Platform
cd /d "%~dp0"

echo ==============================================================================
echo Setting Up JARVIS Trading Intelligence Platform v2.2.0 Environment...
echo Architecture: Independent Standalone JARVIS (DualMind-Free)
echo ==============================================================================

if not exist ".venv" (
    echo [1/4] Creating virtual environment...
    python -m venv .venv
    if errorlevel 1 (
        echo [ERROR] Failed to create virtual environment. Ensure Python 3.12+ is installed.
        pause
        exit /b 1
    )
) else (
    echo [1/4] Virtual environment already exists at .venv
)

echo [2/4] Installing dependencies from requirements.txt...
.venv\Scripts\python.exe -m pip install --upgrade pip
.venv\Scripts\python.exe -m pip install -r requirements.txt
if errorlevel 1 (
    echo [ERROR] Failed to install dependencies.
    pause
    exit /b 1
)

echo [3/4] Installing editable project package...
.venv\Scripts\python.exe -m pip install -e . --no-deps
if errorlevel 1 (
    echo [ERROR] Failed to install package in editable mode.
    pause
    exit /b 1
)

echo [4/4] Ensuring writable runtime directories exist (preserving existing data)...
for %%D in ("data\ledger" "data\paper_trading" "data\learning\datasets" "data\learning\reports" "data\universe\quotex\candles" "logs" "models_store") do (
    if not exist "%%~D" mkdir "%%~D"
)

echo ==============================================================================
echo Setup Complete (v2.2.0 — Independent JARVIS, DualMind-Free)!
echo Paper/Research Only safety defaults preserved.
echo Run launch_app.bat or run_tests.bat
echo ==============================================================================
endlocal
