@echo off
setlocal
cd /d "%~dp0"
echo ==============================================
echo OSINT Gemini Automation - Initial Setup
echo ==============================================
py -3 --version >nul 2>&1
if errorlevel 1 (
  echo Python Launcher bulunamadi. Python 3 kurun ve tekrar deneyin.
  echo https://www.python.org/downloads/windows/
  pause
  exit /b 1
)
if not exist ".venv\Scripts\python.exe" (
  echo Sanal Python ortami olusturuluyor...
  py -3 -m venv .venv
  if errorlevel 1 goto :error
)
echo Gerekli kutuphaneler kuruluyor...
".venv\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 goto :error
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto :error
if not exist ".env" (
  copy ".env.example" ".env" >nul
  echo automation\.env dosyasi olusturuldu.
)
echo.
echo Kurulum tamamlandi.
echo Simdi automation\.env dosyasina Gemini API anahtarinizi ekleyin.
echo API anahtarini kimseyle paylasmayin.
pause
exit /b 0
:error
echo Kurulum sirasinda hata olustu. Ekrandaki hata mesajini kontrol edin.
pause
exit /b 1
