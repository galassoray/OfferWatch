@echo off
setlocal
cd /d "%~dp0"
title Private Ledger AI
if not exist ".venv\Scripts\python.exe" goto no_setup
set PYTHONUTF8=1
echo.
echo  Private Ledger AI
echo  -----------------
".venv\Scripts\python.exe" -m private_ledger.doctor --startup
if errorlevel 3 goto already_running
if errorlevel 1 goto cannot_start
echo  Starting. Your browser opens by itself; if not, use the Address shown below.
echo  Keep this window open while you work. Close it, or press Ctrl+C, to stop the app.
echo.
".venv\Scripts\python.exe" -m private_ledger
if errorlevel 1 goto crashed
exit /b 0

:already_running
for /f "delims=" %%U in ('.venv\Scripts\python.exe -m private_ledger.doctor --url') do start "" "%%U"
echo  You can close this window.
timeout /t 6 >NUL
exit /b 0

:cannot_start
echo.
echo  The app cannot start until the problem above is fixed.
echo.
pause
exit /b 1

:no_setup
echo.
echo  Setup has not been run in this folder yet. Double-click setup.bat first.
echo.
pause
exit /b 1

:crashed
echo.
echo  The app stopped. Read the message above.
echo   - "Port ... is already in use": another program uses the port; see the message for the fix.
echo   - "Configuration error": an environment setting (PLA_...) is wrong; the message says which.
echo   - "Details were saved to ...": keep that file; run verify.bat, then run.bat again.
echo  Your client data is safe: every change is saved in a transaction.
echo.
pause
exit /b 1
