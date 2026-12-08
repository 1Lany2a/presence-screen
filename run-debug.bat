@echo off
rem Debug launcher: shows a console with live logs. Close the window or press Ctrl+C to stop.
cd /d "%~dp0"
echo Starting presence-screen in console mode (Ctrl+C to quit)...
".venv\Scripts\python.exe" "src\main.py" --verbose %*
pause
