@echo off
setlocal
cd /d "%~dp0.." || exit /b 1
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install_startup_task.ps1" %*
exit /b %ERRORLEVEL%
