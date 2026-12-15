@echo off
setlocal
cd /d "%~dp0kova"
echo Codeskys local setup - Bluehost and DNS are not used.

if not exist ".venv\Scripts\python.exe" (
  echo Creating the local Python environment...
  py -3 -m venv .venv
  if errorlevel 1 goto :failed
)

echo Checking Python dependencies...
.venv\Scripts\python.exe -m pip check >nul 2>&1
if errorlevel 1 (
  .venv\Scripts\python.exe -m pip install -r requirements.txt
  if errorlevel 1 goto :failed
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

.venv\Scripts\python.exe tools\local_setup.py
if errorlevel 1 goto :failed
echo.
echo Local setup complete.
exit /b 0

:failed
echo Local setup failed. Review the message above.
exit /b 1
