@echo off
setlocal
cd /d "%~dp0"
title Private Ledger AI
if not exist ".venv\Scripts\python.exe" goto no_setup
set PYTHONUTF8=1
if defined PLA_CHAT_MODEL (set "CHAT=%PLA_CHAT_MODEL%") else (set "CHAT=llama3.1:8b")
if defined PLA_EMBED_MODEL (set "EMBED=%PLA_EMBED_MODEL%") else (set "EMBED=nomic-embed-text")
echo.
echo  Private Ledger AI
echo  -----------------

rem ---- Local AI checks: explain problems, but still open the app ----
where ollama >NUL 2>NUL
if errorlevel 1 goto no_ollama
ollama list > "%TEMP%\pla_models.txt" 2>NUL
if errorlevel 1 goto ollama_stopped
set "MISSING="
findstr /i /c:"%CHAT%" "%TEMP%\pla_models.txt" >NUL || set "MISSING=%CHAT%"
findstr /i /c:"%EMBED%" "%TEMP%\pla_models.txt" >NUL || set "MISSING=%MISSING% %EMBED%"
del "%TEMP%\pla_models.txt" >NUL 2>NUL
if defined MISSING goto models_missing
echo  Local AI: ready.
goto start

:no_ollama
echo  WARNING: Ollama is not installed, so search, Ask and the AI drafter will not work yet.
echo  Install "Ollama for Windows" from https://ollama.com/download, then run:
echo      ollama pull %CHAT%
echo      ollama pull %EMBED%
echo  The app will still open: documents, journal entries and reviews work without it.
goto pause_then_start

:ollama_stopped
echo  WARNING: Ollama is installed but not running.
echo  Start "Ollama" from the Start menu (it appears in the system tray), then reload the browser page.
echo  The app will still open: documents, journal entries and reviews work without it.
goto pause_then_start

:models_missing
echo  WARNING: these local AI models are missing:%MISSING%
echo  Open a Command Prompt and run, once each:
for %%M in (%MISSING%) do echo      ollama pull %%M
goto pause_then_start

:pause_then_start
echo.
timeout /t 8 >NUL

:start
echo.
echo  Starting. Your browser will open at http://127.0.0.1:7860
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
echo The app stopped. Read the message above.
echo  - "Port ... is already in use": the app is already open in another window; use that browser tab.
echo  - "Configuration error": an environment setting (PLA_...) is wrong; the message says which.
echo  - Anything else: run setup.bat again (safe), then run.bat.
echo.
pause
exit /b 1
