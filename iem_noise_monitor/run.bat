@echo off
rem IEM Noise Monitor - first run creates .venv and installs libraries
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Setting up Python environment...
  py -3 -m venv .venv
  if errorlevel 1 (
    echo Python 3 was not found. Install it from https://www.python.org/ and run this again.
    pause
    exit /b 1
  )
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt
  if errorlevel 1 (
    echo Failed to install libraries.
    pause
    exit /b 1
  )
)
start "" ".venv\Scripts\pythonw.exe" app.py
