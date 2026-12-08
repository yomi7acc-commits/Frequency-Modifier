@echo off
rem Build IEMNoiseMonitor.exe (output: dist\IEMNoiseMonitor\IEMNoiseMonitor.exe)
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  py -3 -m venv .venv || exit /b 1
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt || exit /b 1
)
".venv\Scripts\python.exe" -m pip install pyinstaller || exit /b 1
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --windowed --name IEMNoiseMonitor app.py || exit /b 1
echo.
echo Done: dist\IEMNoiseMonitor\IEMNoiseMonitor.exe
pause
