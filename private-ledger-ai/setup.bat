@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title Private Ledger AI - setup
if defined PLA_CHAT_MODEL (set "CHAT=%PLA_CHAT_MODEL%") else (set "CHAT=llama3.1:8b")
if defined PLA_EMBED_MODEL (set "EMBED=%PLA_EMBED_MODEL%") else (set "EMBED=nomic-embed-text")
echo.
echo  Private Ledger AI - one-time setup (safe to run again at any time)
echo  ------------------------------------------------------------------
echo.

rem ---- 1. A normal, writable folder (not a ZIP preview, not a protected folder) ----
echo "%~dp0" | findstr /i /l /c:".zip" >NUL && goto in_zip
type NUL > ".pla-write-test" 2>NUL
if not exist ".pla-write-test" goto not_writable
del ".pla-write-test" >NUL 2>NUL

rem ---- 2. Python 3.10 to 3.13, 64-bit ----
if exist ".venv\Scripts\python.exe" goto have_venv
set "PY="
for %%V in (3.12 3.11 3.13 3.10) do (
  if not defined PY (
    py -%%V -c "import sys" >NUL 2>NUL && set "PY=py -%%V"
  )
)
if defined PY goto check_bits
python -c "import sys; sys.exit(0 if (3, 10) <= sys.version_info[:2] <= (3, 13) else 1)" >NUL 2>NUL && set "PY=python"
if defined PY goto check_bits
rem Nothing usable: work out why, to say exactly what to do.
set "PYVER="
for /f "delims=" %%P in ('python -c "import sys; print(sys.version.split()[0])" 2^>NUL') do set "PYVER=%%P"
if not defined PYVER for /f "delims=" %%P in ('py -c "import sys; print(sys.version.split()[0])" 2^>NUL') do set "PYVER=%%P"
if defined PYVER goto wrong_version
set "PYPATH="
for /f "delims=" %%P in ('where python 2^>NUL') do if not defined PYPATH set "PYPATH=%%P"
if defined PYPATH echo %PYPATH% | findstr /i "WindowsApps" >NUL && goto store_stub
goto no_python

:check_bits
%PY% -c "import struct, sys; sys.exit(0 if struct.calcsize('P') == 8 else 1)" >NUL 2>NUL || goto not_64bit
echo  [1/4] Creating the private Python environment (.venv) with: %PY%
%PY% -m venv .venv || goto venv_failed

:have_venv
.venv\Scripts\python.exe -c "import struct, sys; sys.exit(0 if (3, 10) <= sys.version_info[:2] <= (3, 13) and struct.calcsize('P') == 8 else 1)" >NUL 2>NUL || goto broken_venv
for /f "delims=" %%P in ('.venv\Scripts\python.exe -c "import sys; print(sys.version.split()[0])"') do echo  [1/4] Using Python %%P in .venv
echo  [2/4] Installing components (a few minutes the first time; details in setup.log)...
.venv\Scripts\python.exe -m pip install --disable-pip-version-check --quiet --log setup.log --upgrade pip || goto pip_failed
.venv\Scripts\python.exe -m pip install --disable-pip-version-check --quiet --log setup.log -r requirements.txt || goto pip_failed
.venv\Scripts\python.exe -c "import gradio, chromadb, pypdf, httpx, openpyxl, fpdf" || goto pip_failed
echo        Components installed.

rem ---- 3. Local AI models (optional download) ----
echo  [3/4] Looking for Ollama (the local AI)...
set "OLLAMA="
for /f "delims=" %%O in ('where ollama 2^>NUL') do if not defined OLLAMA set "OLLAMA=%%O"
if not defined OLLAMA if exist "%LOCALAPPDATA%\Programs\Ollama\ollama.exe" set "OLLAMA=%LOCALAPPDATA%\Programs\Ollama\ollama.exe"
if not defined OLLAMA goto verify
"%OLLAMA%" list > "%TEMP%\pla_models.txt" 2>NUL
if errorlevel 1 goto verify
set "MISSING="
findstr /i /c:"%CHAT%" "%TEMP%\pla_models.txt" >NUL || set "MISSING=%CHAT%"
findstr /i /c:"%EMBED%" "%TEMP%\pla_models.txt" >NUL || set "MISSING=%MISSING% %EMBED%"
del "%TEMP%\pla_models.txt" >NUL 2>NUL
if not defined MISSING goto verify
echo        These AI models are not downloaded yet:%MISSING%
echo        They are about 5 GB in total and need internet once; after that everything runs offline.
choice /c YN /m "       Download them now"
if errorlevel 2 goto verify
for %%M in (%MISSING%) do "%OLLAMA%" pull %%M

:verify
echo  [4/4] Checking the installation...
.venv\Scripts\python.exe -m private_ledger.doctor
if errorlevel 1 goto verify_failed
echo  Setup complete. Start the app by double-clicking run.bat.
echo  Run verify.bat at any time to repeat this check.
echo.
pause
exit /b 0

:verify_failed
echo  Setup finished, but the check above found problems. Each has a "Fix:" line.
echo  Fix them, then double-click verify.bat to check again.
echo.
pause
exit /b 1

:in_zip
echo  You are running setup.bat from inside the ZIP file.
echo  Right-click the ZIP file, choose "Extract All...", pick a folder such as Documents,
echo  then open the extracted private-ledger-ai folder and run setup.bat there.
echo.
pause
exit /b 1

:not_writable
echo  This folder cannot be written to: %~dp0
echo  Move the private-ledger-ai folder somewhere you own, such as Documents or the Desktop
echo  (not C:\Program Files), then run setup.bat there.
echo.
pause
exit /b 1

:wrong_version
echo  Python %PYVER% is installed, but this app needs Python 3.10 to 3.13 (3.12 recommended).
echo  Install Python 3.12 (64-bit) from https://www.python.org/downloads/windows/
echo  (tick "Add python.exe to PATH"), then run setup.bat again. Other Python versions can stay.
echo.
pause
exit /b 1

:store_stub
echo  "python" here is only the Microsoft Store placeholder, not a real Python.
echo  Install Python 3.12 (64-bit) from https://www.python.org/downloads/windows/
echo  and tick "Add python.exe to PATH" during install. Then run setup.bat again.
echo.
pause
exit /b 1

:no_python
echo  Python was not found.
echo  Install Python 3.12 (64-bit) from https://www.python.org/downloads/windows/
echo  During install, tick "Add python.exe to PATH". Then run setup.bat again.
echo.
pause
exit /b 1

:not_64bit
echo  The Python found (%PY%) is 32-bit. This app needs 64-bit Python.
echo  Install 64-bit Python 3.12 from https://www.python.org/downloads/windows/ and run setup.bat again.
echo.
pause
exit /b 1

:venv_failed
echo  Could not create the .venv folder. Check that the disk is not full and that antivirus
echo  software is not blocking this folder, then run setup.bat again.
echo.
pause
exit /b 1

:broken_venv
echo  The .venv folder is damaged or was made with an unsupported Python.
echo  Delete the .venv folder (your client data is NOT in it), then run setup.bat again.
echo.
pause
exit /b 1

:pip_failed
echo.
echo  Installing the components failed. Details are in setup.log in this folder.
echo  Common causes and fixes:
echo   - No internet: connect, then run setup.bat again (it is safe to re-run).
echo   - Company proxy: in a Command Prompt run  set HTTPS_PROXY=http://your-proxy:port
echo     and then run setup.bat from that same window.
echo   - Antivirus blocking files in .venv: allow this folder, delete .venv, run setup.bat.
echo.
pause
exit /b 1
