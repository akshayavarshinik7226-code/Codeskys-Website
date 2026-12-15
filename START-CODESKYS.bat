@echo off
setlocal
cd /d "%~dp0kova"
set "CTL=powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0kova\tools\local_ctl.ps1""

rem One server only: if Codeskys already answers, open it; if another program holds port 5000, say which.
%CTL% status
if %errorlevel%==0 (
  echo Codeskys is already running at http://127.0.0.1:5000
  start "" "http://127.0.0.1:5000/"
  exit /b 0
)
if %errorlevel%==2 (
  echo Codeskys was not started.
  pause
  exit /b 1
)

call "%~dp0SETUP-CODESKYS.bat"
if errorlevel 1 (
  echo Setup failed: see the messages above.
  pause
  exit /b 1
)

set "KOVA_ENV=local"
set "KOVA_HOST=127.0.0.1"
set "KOVA_PORT=5000"
set "KOVA_PUBLIC_URL=http://127.0.0.1:5000"
set "KOVA_INSTANCE_DIR=%CD%\instance-local"
set "KOVA_INLINE_WORKER=1"
set "KOVA_GIT_LOOKUPS=1"
set "KOVA_LOCAL_DOCKER=1"
set "KOVA_SITES_DOMAIN="
set "KOVA_STATIC_SITES_DOMAIN="
set "KOVA_MANAGED_DATABASES=0"
rem Sign-up codes are emailed (Brevo SMTP from instance-local\smtp.env, private and git-ignored).
set "KOVA_EMAIL_OTP=1"
if exist "%CD%\instance-local\smtp.env" (
  for /f "usebackq eol=# tokens=1,* delims==" %%A in ("%CD%\instance-local\smtp.env") do set "%%A=%%B"
  echo Email: verification codes are emailed with the settings in instance-local\smtp.env.
) else (
  echo Email: instance-local\smtp.env not found - verification codes are shown in the server window.
)

rem The server runs in its own window, independent of this one. cmd /k keeps that window open if the server
rem stops, so its error can be read. Close the window or run STOP-CODESKYS.bat to stop Codeskys.
start "Codeskys server - http://127.0.0.1:5000" cmd /k ""%CD%\.venv\Scripts\python.exe" tools\local_server.py"

echo Waiting for Codeskys to answer on http://127.0.0.1:5000 ...
%CTL% wait
if errorlevel 1 (
  pause
  exit /b 1
)
echo Codeskys is running at http://127.0.0.1:5000
start "" "http://127.0.0.1:5000/"
exit /b 0
