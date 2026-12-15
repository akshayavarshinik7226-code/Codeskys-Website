@echo off
cd /d "%~dp0kova"
echo Codeskys local URL: http://127.0.0.1:5000/
curl.exe -fsS http://127.0.0.1:5000/ >nul
if errorlevel 1 (echo HTTP unavailable) else (echo HTTP 200 OK)
if exist "instance-local\kova.db" (echo Local database present) else (echo Local database missing)
docker version --format "Docker engine: {{.Server.Version}}" 2>nul || echo Docker engine unavailable
exit /b 0
