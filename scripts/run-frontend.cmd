@echo off
title Taha Clinic Web
cd /d "%~dp0..\frontend"
set NEXT_TELEMETRY_DISABLED=1
if not exist "node_modules\next" (
  echo Installing frontend packages...
  call npm install || goto :error
)
if not exist ".next\BUILD_ID" (
  echo Building the frontend for the first time...
  node node_modules\next\dist\bin\next build || goto :error
)
echo.
echo  Taha Clinic running on http://localhost:3000
echo  Close this window or run "clinic stop" to stop.
echo.
node node_modules\next\dist\bin\next start -p 3000
goto :eof
:error
echo.
echo  Frontend failed to start. See the messages above.
if /i not "%~1"=="bg" pause
