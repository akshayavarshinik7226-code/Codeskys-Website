@echo off
setlocal
rem Stops the Codeskys server started by START-CODESKYS.bat (its window, launcher and interpreter).
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0kova\tools\local_ctl.ps1" stop
exit /b %errorlevel%
