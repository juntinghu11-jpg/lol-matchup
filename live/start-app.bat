@echo off
rem Starts the Laneview desktop app without a console window.
rem Options (optional): --port N  --demo  --local-data  --page FILE  --lockfile PATH
where pyw >nul 2>nul
if not errorlevel 1 (
  start "" pyw -3 "%~dp0app.py" %*
  exit /b 0
)
where pythonw >nul 2>nul
if not errorlevel 1 (
  start "" pythonw "%~dp0app.py" %*
  exit /b 0
)
echo Python 3 was not found. Install it from https://www.python.org/downloads/ and try again,
echo or download Laneview.exe from the project's Releases page (no Python needed).
pause
exit /b 1
