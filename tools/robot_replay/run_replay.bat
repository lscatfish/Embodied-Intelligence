@echo off
REM ============================================================
REM  One-click replay (task2 pack4)
REM  Dry-runs the plan, then sends live after 6s.
REM  Change HOST to your VM IP.
REM ============================================================
cd /d "%~dp0\..\.."

set HOST=192.168.165.100
set TIMELINE=tests\data\pack4_task2\timeline.json
set DELAY=0.3

echo ============================================
echo  robot_replay one-click replay (task2 pack4)
echo  VM host : %HOST%
echo  timeline: %TIMELINE%
echo  delay   : %DELAY%s between commands
echo ============================================
echo.

echo [1/2] dry-run: printing command plan ...
python tools\robot_replay\main.py %TIMELINE%
echo.
echo [2/2] starting live replay in 6s -- START RECORDING NOW!
timeout /t 6 /nobreak >nul

python tools\robot_replay\main.py %TIMELINE% --send --host %HOST% --delay %DELAY%

echo.
echo ============================================
echo  Done. Press any key to close.
echo ============================================
pause >nul
