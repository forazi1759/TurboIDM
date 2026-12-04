@echo off
title TurboIDM - Classic Internet Download Manager
cd /d "%~dp0"

if not exist ".venv" (
    echo [TurboIDM] Creating Python virtual environment...
    python -m venv .venv
)

call .venv\Scripts\activate.bat
echo [TurboIDM] Installing/verifying dependencies...
pip install -q -r requirements.txt

echo [TurboIDM] Launching TurboIDM...
start "" pythonw main.py
