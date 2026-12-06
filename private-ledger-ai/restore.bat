@echo off
setlocal
cd /d "%~dp0"
title Private Ledger AI - restore a client backup
if not exist ".venv\Scripts\python.exe" goto no_setup
set PYTHONUTF8=1
echo.
echo  Private Ledger AI - restore a client backup
echo  -------------------------------------------
if "%~1"=="" goto usage
echo  Backup file: %~1
echo.
echo  Close the app (its black run.bat window) before continuing.
echo  The backup is checked first: every file's checksum and the audit trail.
echo  Nothing is overwritten: if the client's folder still exists you are told how to move it aside.
echo.
choice /c YN /m " Restore this backup now"
if errorlevel 2 goto cancelled
".venv\Scripts\python.exe" -m private_ledger.backup restore "%~1"
echo.
pause
exit /b 0

:usage
echo  Drag a backup file (backup-....zip) onto restore.bat to restore it.
echo  Backups are in your data folder under backups\<client id>\, or wherever you copied them.
echo.
pause
exit /b 1

:cancelled
echo  Nothing was changed.
timeout /t 4 >NUL
exit /b 0

:no_setup
echo.
echo  Setup has not been run in this folder yet. Double-click setup.bat first.
echo.
pause
exit /b 1
