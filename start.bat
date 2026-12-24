@echo off
cd /d "%~dp0"
set "PY="
py -3 --version >nul 2>&1 && set "PY=py -3"
if not defined PY python --version >nul 2>&1 && set "PY=python"
if not defined PY goto nopython
%PY% app.py
goto end
:nopython
echo Python is not installed. Get it from python.org and tick "Add Python to PATH".
:end
pause
