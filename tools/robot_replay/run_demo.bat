@echo off
REM ============================================================
REM  One-click demo replay (task2 pack4, good visual pacing)
REM  Sends motion commands at a fixed 0.8s cadence, skips IO
REM  (GRIP/RELEASE/LIGHT) since the VM has no real IO ports.
REM  Change HOST below to match your VM IP.
REM ============================================================
cd /d "%~dp0"

set HOST=192.168.165.100
set TIMELINE=tests\data\pack4_task2\timeline.json
set DELAY=0.8

echo ============================================
echo  Demo replay (task2 pack4)
echo  VM host : %HOST%
echo  delay   : %DELAY%s between commands (IO skipped)
echo ============================================
echo.

call "%USERPROFILE%\miniconda3\Scripts\activate.bat" base 2>nul
if errorlevel 1 call "%USERPROFILE%\anaconda3\Scripts\activate.bat" base 2>nul
if errorlevel 1 call "D:\ProgramData\anaconda3\Scripts\activate.bat" base 2>nul

python "%~dp0replay_demo.py" --timeline %TIMELINE% --host %HOST% --delay %DELAY%

echo.
echo ============================================
echo  Done. Press any key to close.
echo ============================================
pause >nul
