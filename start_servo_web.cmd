@echo off
setlocal
set "SCRIPT=%~dp0tools\start_servo_web.pyw"
where pythonw.exe >nul 2>nul
if not errorlevel 1 (
    start "" pythonw.exe -X utf8 -u "%SCRIPT%"
    exit /b 0
)
where python.exe >nul 2>nul
if not errorlevel 1 (
    start "" python.exe -X utf8 -u "%SCRIPT%"
    exit /b 0
)
echo Python 3 was not found. Install Python 3 or use the desktop shortcut.
pause
