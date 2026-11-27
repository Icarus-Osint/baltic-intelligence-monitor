@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Once setup.bat dosyasini calistirin.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" "run_gemini_research.py"
echo.
echo Islem kodu: %ERRORLEVEL%
pause
