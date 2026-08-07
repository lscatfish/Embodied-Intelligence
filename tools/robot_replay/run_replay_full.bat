@echo off
REM ============================================================
REM  Full replay (task2 pack4) - real rhythm
REM  Sends all 132 cmds at original timeline intervals,
REM  waits each OK. Change HOST to your VM IP.
REM ============================================================
cd /d "%~dp0\..\.."

set HOST=192.168.165.100
set TIMELINE=tests\data\pack4_task2\timeline.json

echo ============================================
echo  Full replay (task2 pack4) - real rhythm
echo  VM host : %HOST%
echo  timeline: %TIMELINE%
echo  NOTE: sends all 132 cmds at original
echo        timeline intervals, waits each OK
echo ============================================
echo.

python tools\robot_replay\main.py %TIMELINE% --send --host %HOST%

echo.
echo ============================================
echo  Replay finished. Press any key to close.
echo ============================================
pause >nul
