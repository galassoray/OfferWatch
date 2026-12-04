@echo off
setlocal
cd /d "%~dp0"
title Private Ledger AI
if not exist ".venv\Scripts\python.exe" goto no_setup
set PYTHONUTF8=1
echo.
echo  Private Ledger AI is starting. Your browser will open at http://127.0.0.1:7860
echo  Keep this window open while you work. Close it, or press Ctrl+C, to stop the app.
echo.
".venv\Scripts\python.exe" -m private_ledger
if errorlevel 1 goto crashed
exit /b 0

:no_setup
echo Setup has not been run yet. Double-click setup.bat first.
echo.
pause
exit /b 1

:crashed
echo.
echo The app stopped with an error (see the messages above).
echo If it says the port is in use, another copy is already running: use that browser tab,
echo or set a different port first, for example:  set PLA_PORT=7861
echo.
pause
exit /b 1
