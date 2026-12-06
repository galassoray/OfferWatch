@echo off
setlocal
cd /d "%~dp0"
title Private Ledger AI - verify installation
if not exist ".venv\Scripts\python.exe" goto no_setup
set PYTHONUTF8=1
".venv\Scripts\python.exe" -m private_ledger.doctor
echo.
echo  This check only reads: it never changes your data. Run it whenever something seems wrong.
echo.
pause
exit /b 0

:no_setup
echo.
echo  Setup has not been run in this folder yet. Double-click setup.bat first.
echo.
pause
exit /b 1
