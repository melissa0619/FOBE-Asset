@echo off
setlocal

cd /d "%~dp0.." || exit /b 1

set "TASK_NAME=FOBE Asset Management"
set "LAUNCHER=%~dp0start_all.bat"

schtasks /create /tn "%TASK_NAME%" /tr "\"%LAUNCHER%\"" /sc ONLOGON /ru "%USERDOMAIN%\%USERNAME%" /it

if errorlevel 1 (
    echo ERROR: Failed to register scheduled task.
    exit /b 1
)

echo Scheduled task registered successfully.
exit /b 0