@echo off
setlocal
cd /d "%~dp0"

set "VENV_PY=%~dp0.venv\Scripts\pythonw.exe"
if exist "%VENV_PY%" (
    start "" "%VENV_PY%" "%~dp0app.py"
    exit /b 0
)

set "VENV_PY_CONSOLE=%~dp0.venv\Scripts\python.exe"
if exist "%VENV_PY_CONSOLE%" (
    start "" "%VENV_PY_CONSOLE%" "%~dp0app.py"
    exit /b 0
)

set "PY_GUI=C:\Users\user\AppData\Local\Programs\Python\Python314\pythonw.exe"
if exist "%PY_GUI%" (
    start "" "%PY_GUI%" "%~dp0app.py"
    exit /b 0
)

echo No se encontro el entorno virtual ni Python instalado.
pause
