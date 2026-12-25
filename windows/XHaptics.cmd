@echo off
setlocal
cd /d "%~dp0"
if not exist runtime\pythonw.exe goto console
start "" "runtime\pythonw.exe" -B -X utf8 win_web.py --tray
if not errorlevel 1 exit /b 0
:console
call Dashboard.cmd
