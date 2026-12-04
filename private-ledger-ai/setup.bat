@echo off
setlocal
cd /d "%~dp0"
title Private Ledger AI - setup
echo.
echo  Private Ledger AI - one-time setup
echo  ----------------------------------
echo.

if exist ".venv\Scripts\python.exe" goto have_venv

rem Find Python 3.12 / 3.11 / 3.13 / 3.10 via the Python launcher, then fall back to python on PATH.
set "PY="
for %%V in (3.12 3.11 3.13 3.10) do (
  if not defined PY (
    py -%%V -c "import sys" >NUL 2>NUL && set "PY=py -%%V"
  )
)
if not defined PY (
  python -c "import sys; sys.exit(0 if (3, 10) <= sys.version_info[:2] <= (3, 13) else 1)" >NUL 2>NUL && set "PY=python"
)
if not defined PY goto no_python
%PY% -c "import struct, sys; sys.exit(0 if struct.calcsize('P') == 8 else 1)" >NUL 2>NUL || goto not_64bit

echo Creating the private Python environment (.venv) with: %PY%
%PY% -m venv .venv || goto failed

:have_venv
.venv\Scripts\python.exe -c "import sys; print('Using Python', sys.version.split()[0])" || goto broken_venv
echo Installing components (this can take a few minutes the first time)...
.venv\Scripts\python.exe -m pip install --disable-pip-version-check --upgrade pip || goto failed
.venv\Scripts\python.exe -m pip install --disable-pip-version-check -r requirements.txt || goto failed
.venv\Scripts\python.exe -c "import gradio, chromadb, pypdf, httpx, openpyxl" || goto failed
echo.
echo Components installed.
echo.

where ollama >NUL 2>NUL || goto no_ollama
ollama list > "%TEMP%\pla_models.txt" 2>NUL
if errorlevel 1 goto ollama_stopped
set "MISSING="
findstr /i /c:"llama3.1:8b" "%TEMP%\pla_models.txt" >NUL || set "MISSING=llama3.1:8b"
findstr /i /c:"nomic-embed-text" "%TEMP%\pla_models.txt" >NUL || set "MISSING=%MISSING% nomic-embed-text"
del "%TEMP%\pla_models.txt" >NUL 2>NUL
if not defined MISSING (
  echo Ollama is installed and both models are present.
  goto done
)
echo Ollama is installed, but these models are missing:%MISSING%
echo Run these commands once (about 5 GB in total; needs internet):
for %%M in (%MISSING%) do echo     ollama pull %%M
goto done

:ollama_stopped
echo Ollama is installed but not running. Start "Ollama" from the Start menu,
echo then open a NEW Command Prompt and run these two commands once:
echo     ollama pull llama3.1:8b
echo     ollama pull nomic-embed-text
goto done

:no_ollama
echo Ollama was not found. Install "Ollama for Windows" from https://ollama.com/download
echo then open a NEW Command Prompt and run these two commands once:
echo     ollama pull llama3.1:8b
echo     ollama pull nomic-embed-text

:done
echo.
echo Setup complete. Start the app by double-clicking run.bat
echo.
pause
exit /b 0

:no_python
echo Could not find a 64-bit Python 3.10 to 3.13.
echo Install Python 3.12 from https://www.python.org/downloads/windows/
echo During install, tick "Add python.exe to PATH". Then run setup.bat again.
echo.
pause
exit /b 1

:not_64bit
echo The Python found (%PY%) is 32-bit. Install 64-bit Python 3.12 from python.org and run setup.bat again.
echo.
pause
exit /b 1

:broken_venv
echo The .venv folder is damaged. Delete the .venv folder and run setup.bat again.
echo.
pause
exit /b 1

:failed
echo.
echo Setup failed. Read the messages above. Common causes: no internet during setup,
echo or a company proxy. Fix the cause and run setup.bat again (it is safe to re-run).
echo.
pause
exit /b 1
