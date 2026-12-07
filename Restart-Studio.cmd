@echo off
setlocal
set "STUDIO_LAUNCH_PORT="
for /f "tokens=1" %%P in ('powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\restart-studio-server.ps1" -ResolvePort') do set "STUDIO_LAUNCH_PORT=%%P"
if not defined STUDIO_LAUNCH_PORT (
  pause
  exit /b 1
)
set "STUDIO_PORT=%STUDIO_LAUNCH_PORT%"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\restart-studio-server.ps1"
if errorlevel 1 (
  pause
  exit /b 1
)
call "%~dp0Start-Studio.cmd" %*
exit /b %errorlevel%
