@echo off
title HOMR GUI (Ctrl+V paste / venv CPU)
cd /d "%~dp0"
".venv\Scripts\python.exe" "homr_gui_cpu.py"
echo.
echo (window kept open so you can read any error above)
pause
