@echo off
setlocal
cd /d "%~dp0.." || exit /b 1
call "scripts\run_sync.cmd"
set "sync_result=%ERRORLEVEL%"
if "%sync_result%"=="0" echo Synchronization completed successfully.
if "%sync_result%"=="75" echo Synchronization skipped: another run is active or lock ownership is uncertain.
if not "%sync_result%"=="0" if not "%sync_result%"=="75" echo Synchronization failed with exit code %sync_result%.
exit /b %sync_result%
