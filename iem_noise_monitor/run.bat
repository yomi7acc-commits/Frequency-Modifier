@echo off
rem IEM Noise Monitor - start the app (first run sets up .venv)
cd /d "%~dp0"
rem --- Python environment (.venv) ---
if exist ".venv\Scripts\python.exe" goto :have_venv
set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY (
  where python >nul 2>nul && set "PY=python"
)
if not defined PY (
  echo [ERROR] Python 3 was not found.
  echo Install it from https://www.python.org/downloads/ and check "Add python.exe to PATH".
  goto :fail
)
echo Setting up Python environment (first time only)...
%PY% -m venv .venv || goto :fail
".venv\Scripts\python.exe" -m pip install --upgrade pip >nul
".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto :fail
:have_venv
start "" ".venv\Scripts\pythonw.exe" app.py
exit /b 0

:fail
echo.
echo Setup failed. See the messages above.
pause
exit /b 1
