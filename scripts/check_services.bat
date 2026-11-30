@echo off
setlocal
cd /d "%~dp0.." || exit /b 1
if not exist ".venv\Scripts\python.exe" (echo Python virtual environment is missing. & exit /b 2)
".venv\Scripts\python.exe" "scripts\service_manager.py" status
exit /b %ERRORLEVEL%
