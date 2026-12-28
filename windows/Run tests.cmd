@echo off
setlocal
title node.b - by darknet.ca Labs
rem node.b (node dot b) by darknet.ca Labs - Jero, High Commander
rem CETI family. Compatible with ceti-node identity.dat.
rem SIMULATED sats only in this client. No mainnet.
set "ROOT=%~dp0.."
set "DATA=%ROOT%\nodeb-data"
cd /d "%ROOT%"
set "PY="
py -3 --version >nul 2>nul && set "PY=py -3"
if not defined PY python --version >nul 2>nul && set "PY=python"
if not defined PY goto :nopython
%PY% -c "import sys; raise SystemExit(0 if sys.version_info >= (3,10) else 1)" >nul 2>nul
if errorlevel 1 goto :oldpython
if not exist "%DATA%" mkdir "%DATA%"

echo Running node.b tests (stdlib only)...
%PY% -m unittest discover -s tests -v
echo.
pause
goto :eof
:nopython
echo Python was not found. Install Python 3.10+ from
echo https://www.python.org/downloads/ - tick "Add python.exe to PATH".
pause
exit /b 1
:oldpython
echo Python 3.10 or newer is required: https://www.python.org/downloads/
pause
exit /b 1
