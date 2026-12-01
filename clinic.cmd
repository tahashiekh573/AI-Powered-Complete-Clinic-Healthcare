@echo off
rem  Taha Clinic Management System launcher
rem    clinic          start backend + frontend and open the browser
rem    clinic stop     stop both
rem    clinic build    rebuild the frontend (after code changes), then start
rem    clinic seed     reset the DEMO clinic data
setlocal
set "ROOT=F:\AI-Powered Complete Clinic & Healthcare"

if /i "%~1"=="stop" goto :stop
if /i "%~1"=="seed" goto :seed
if /i "%~1"=="build" (
  call :stop >nul 2>&1
  if exist "%ROOT%\frontend\.next\BUILD_ID" del /q "%ROOT%\frontend\.next\BUILD_ID"
)

powershell -NoProfile -Command "if (Test-NetConnection 127.0.0.1 -Port 3000 -InformationLevel Quiet -WarningAction SilentlyContinue) { exit 1 }" >nul 2>&1
if errorlevel 1 (
  echo Taha Clinic is already running. Opening http://localhost:3000
  start "" http://localhost:3000
  goto :eof
)

echo Starting Taha Clinic Management System...
rem /d sets the working folder; running the bare file name avoids cmd splitting the path at the "&".
start "Taha Clinic API" /min /d "%ROOT%\scripts" run-backend.cmd
start "Taha Clinic Web" /min /d "%ROOT%\scripts" run-frontend.cmd

echo Waiting for the app to be ready...
powershell -NoProfile -Command "$t=0; while($t -lt 600){ try { $r=Invoke-WebRequest -UseBasicParsing -TimeoutSec 2 http://127.0.0.1:3000/api/health; if($r.StatusCode -eq 200){ exit 0 } } catch {}; Start-Sleep 2; $t+=2 }; exit 1"
if errorlevel 1 (
  echo The app did not start. Check the "Taha Clinic API" and "Taha Clinic Web" windows for errors.
  goto :eof
)
echo Ready: http://localhost:3000
start "" http://localhost:3000
goto :eof

:stop
echo Stopping Taha Clinic...
taskkill /FI "WINDOWTITLE eq Taha Clinic API*" /T /F >nul 2>&1
taskkill /FI "WINDOWTITLE eq Taha Clinic Web*" /T /F >nul 2>&1
for %%P in (8000 3000) do for /f "tokens=5" %%I in ('netstat -ano ^| findstr /r /c:":%%P .*LISTENING"') do taskkill /PID %%I /T /F >nul 2>&1
echo Stopped.
goto :eof

:seed
cd /d "%ROOT%\backend"
".venv\Scripts\python.exe" seed.py --reset
goto :eof
