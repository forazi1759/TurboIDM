@echo off
title Build TurboIDM.exe
cd /d "%~dp0"

if not exist ".venv" (
    python -m venv .venv
)
call .venv\Scripts\activate.bat

echo [1/2] Installing runtime + PyInstaller dependencies...
pip install -r requirements.txt pyinstaller

echo [2/2] Building standalone TurboIDM.exe...
python build_exe.py

echo.
echo Done! Check the "dist\TurboIDM.exe" file.
pause
