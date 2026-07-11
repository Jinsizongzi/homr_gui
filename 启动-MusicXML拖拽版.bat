@echo off
title HOMR GUI (MusicXML drag only / venv CPU)
cd /d "%~dp0"
".venv\Scripts\python.exe" "homr_gui_cpu.py" --no-clipboard
echo.
echo (window kept open so you can read any error above)
pause
