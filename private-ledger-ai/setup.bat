@echo off
setlocal
cd /d "%~dp0"
rem Prefer the Python launcher (py.exe); fall back to python on PATH.
where py >NUL 2>NUL && (set "PY=py -3") || (set "PY=python")
if not exist .venv\Scripts\python.exe (
  %PY% -m venv .venv || goto :err
)
.venv\Scripts\python.exe -m pip install --upgrade pip || goto :err
.venv\Scripts\python.exe -m pip install -r requirements.txt || goto :err
echo.
echo Setup complete.
echo Next, pull the local models (one time, needs internet):
echo     ollama pull llama3.1:8b
echo     ollama pull nomic-embed-text
echo Then start the app with run.bat
exit /b 0
:err
echo Setup failed. See the messages above.
exit /b 1
