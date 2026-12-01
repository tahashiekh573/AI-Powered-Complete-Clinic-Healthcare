@echo off
title Taha Clinic API
cd /d "%~dp0..\backend"
if not exist ".venv\Scripts\python.exe" (
  echo Python environment not found. Creating it and installing requirements...
  python -m venv .venv || goto :error
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto :error
)
".venv\Scripts\python.exe" -m alembic upgrade head || goto :error
echo.
echo  Taha Clinic API running on http://127.0.0.1:8000  (docs: /api/docs)
echo  Close this window or run "clinic stop" to stop.
echo.
".venv\Scripts\python.exe" -m uvicorn app.main:app --host 127.0.0.1 --port 8000
goto :eof
:error
echo.
echo  Backend failed to start. See the messages above.
if /i not "%~1"=="bg" pause
