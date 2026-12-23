@echo off
cd /d "%~dp0"
where pythonw.exe >nul 2>nul
if %errorlevel%==0 (
  start "" pythonw.exe stop_server.py
) else (
  start "" python.exe stop_server.py
)
