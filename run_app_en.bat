@echo off
setlocal
cd /d "%~dp0"

set "VENV_PY=%~dp0.venv\Scripts\pythonw.exe"
if exist "%VENV_PY%" (
    start "" "%VENV_PY%" "%~dp0app_en.py"
    exit /b 0
)

set "VENV_PY_CONSOLE=%~dp0.venv\Scripts\python.exe"
if exist "%VENV_PY_CONSOLE%" (
    start "" "%VENV_PY_CONSOLE%" "%~dp0app_en.py"
    exit /b 0
)

echo Virtual environment not found.
pause
