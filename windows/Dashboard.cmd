@echo off
setlocal
cd /d "%~dp0"
runtime\python.exe -B -X utf8 win_web.py
if errorlevel 1 pause
