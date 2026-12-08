@echo off
rem Build IEMNoiseMonitor.exe
rem   output: dist\IEMNoiseMonitor\IEMNoiseMonitor.exe  (copy the whole folder)
rem           dist\IEMNoiseMonitor.zip                  (same folder, zipped)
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
echo Installing PyInstaller...
".venv\Scripts\python.exe" -m pip install pyinstaller || goto :fail
echo Building exe (this takes a few minutes)...
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean --windowed --name IEMNoiseMonitor app.py || goto :fail
powershell -NoProfile -Command "Compress-Archive -Force -Path 'dist\IEMNoiseMonitor' -DestinationPath 'dist\IEMNoiseMonitor.zip'"
echo.
echo Done:
echo   %~dp0dist\IEMNoiseMonitor\IEMNoiseMonitor.exe
echo   %~dp0dist\IEMNoiseMonitor.zip
pause
exit /b 0

:fail
echo.
echo Build failed. See the messages above.
pause
exit /b 1
