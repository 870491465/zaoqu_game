@echo off
setlocal
cd /d "%~dp0"
set "STUDIO_LAUNCH_PORT="
set "STUDIO_LAUNCH_STATE="
for /f "tokens=1,2" %%P in ('powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\restart-studio-server.ps1" -ResolvePort') do (
  set "STUDIO_LAUNCH_PORT=%%P"
  set "STUDIO_LAUNCH_STATE=%%Q"
)
if not defined STUDIO_LAUNCH_PORT goto fail
set "STUDIO_PORT=%STUDIO_LAUNCH_PORT%"
set "STUDIO_LAUNCH_URL=http://127.0.0.1:%STUDIO_PORT%/"
if not "%STUDIO_LAUNCH_STATE%"=="running" goto bootstrap
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\restart-studio-server.ps1" -IfOutdated
if errorlevel 1 echo Existing backend could not be replaced. Opening the current instance.
curl.exe --noproxy "*" --fail --silent --head --max-time 3 "%STUDIO_LAUNCH_URL%" >nul 2>nul
if errorlevel 1 goto bootstrap
echo Zaoqu Studio is already running. Opening the current instance.
if "%~1"=="--browser" (
  start "" "%STUDIO_LAUNCH_URL%"
) else if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" app.py --shell-only
) else (
  start "" "%STUDIO_LAUNCH_URL%"
)
exit /b 0
:bootstrap
where py >nul 2>nul
if errorlevel 1 (
  echo Python launcher not found. Install Python 3.11 or 3.12, then try again.
  pause
  exit /b 1
)
if not exist ".venv\Scripts\python.exe" (
  py -3 -m venv .venv
  if errorlevel 1 goto fail
)
if not exist ".venv\studio-ready" (
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt
  if errorlevel 1 goto fail
  ".venv\Scripts\python.exe" -m playwright install chromium
  if errorlevel 1 goto fail
  type nul > ".venv\studio-ready"
)
if defined STUDIO_CODEX goto codex_ready
for /f "delims=" %%I in ('where codex.cmd 2^>nul') do (
  set "STUDIO_CODEX=%%I"
  goto codex_ready
)
echo Codex CLI not found. Confirm that codex.cmd works in this CMD window.
pause
exit /b 1
:codex_ready
echo Using Codex: %STUDIO_CODEX%
echo Starting Zaoqu Studio at %STUDIO_LAUNCH_URL%
".venv\Scripts\python.exe" app.py %*
if errorlevel 1 goto fail
exit /b 0
:fail
echo Startup failed. See the error above.
pause
exit /b 1
