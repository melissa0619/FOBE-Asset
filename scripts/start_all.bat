@echo off
setlocal
cd /d "%~dp0.." || exit /b 1
if not exist "logs" mkdir "logs"
if not exist ".venv\Scripts\python.exe" (echo Python virtual environment is missing. & exit /b 2)
if not exist ".env" (echo Root .env is missing. & exit /b 2)
".venv\Scripts\python.exe" "scripts\service_manager.py" run
exit /b %ERRORLEVEL%
