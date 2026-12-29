@echo off
rem Windows: double-click to connect this PC to your Linux computer
cd /d "%~dp0"
set PY=python
where py >nul 2>nul && set PY=py -3
%PY% client.py --name pc %*
echo.
echo The client stopped. If Python was not found, install it from python.org
echo and tick "Add python.exe to PATH", then run this file again.
pause
