@echo off
cd /d "%~dp0"
title Spotify Discord bot
set "PY=py -3"
%PY% -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1 && goto run
set "PY=python"
%PY% -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1 && goto run
echo Python is missing. Installing it now...
winget install -e --id Python.Python.3.13 --accept-source-agreements --accept-package-agreements
if errorlevel 1 (
  echo That didn't work. Install Python from the page that opens and tick "Add to PATH".
  start "" https://www.python.org/downloads/
)
echo.
echo When Python is installed, close this window and double-click START-WINDOWS again.
pause
exit /b
:run
%PY% start.py
pause
