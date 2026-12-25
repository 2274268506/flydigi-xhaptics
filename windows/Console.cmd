@echo off
setlocal
cd /d "%~dp0"
:menu
echo ===== Flydigi XHaptics x64 =====
echo 1. Offline self-test
echo 2. Check controller
echo 3. Save device baseline
echo 4. Play PCM - grips only
echo 5. Play PCM - grips and triggers
echo 6. Play DSP - audio only
echo 7. Play DSP - audio and rumble with triggers
echo 8. Exit
if not exist Moonlight\Moonlight.exe echo Offline package: options 4-7 require custom Moonlight
choice /c 12345678 /n /m "Select [1-8]: "
if errorlevel 8 exit /b
if errorlevel 7 (set "mode=play --dsp game --mix overlay --triggers") else if errorlevel 6 (set "mode=play --dsp game") else if errorlevel 5 (set "mode=play --triggers") else if errorlevel 4 (set "mode=play") else if errorlevel 3 (set "mode=baseline") else if errorlevel 2 (set "mode=check") else (set "mode=selftest")
runtime\python.exe -X utf8 win_client.py %mode%
pause
goto menu
