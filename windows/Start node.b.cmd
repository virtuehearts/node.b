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

echo node.b client - by darknet.ca Labs, Jero, High Commander
echo Data folder: %DATA%
echo identity.dat lives there and is never overwritten by this launcher.
echo Opening http://127.0.0.1:8742/ in your browser...
echo Keep this window open while testing. Ctrl+C stops the client.
echo.
%PY% -m nodeb --home "%DATA%" client --port 8742
if errorlevel 1 goto :failed
goto :eof
:nopython
echo.
echo Python was not found on this PC.
echo Install Python 3.10 or newer from https://www.python.org/downloads/
echo During install, tick "Add python.exe to PATH", then double-click
echo "Start node.b.cmd" again. No other installs are needed.
pause
exit /b 1
:oldpython
echo.
echo Your Python is too old. node.b needs Python 3.10 or newer.
echo Get it from https://www.python.org/downloads/ and tick
echo "Add python.exe to PATH" during install.
pause
exit /b 1
:failed
echo.
echo node.b client stopped with an error. If port 8742 is already in use,
echo close the other node.b window first, then try again.
pause
exit /b 1
