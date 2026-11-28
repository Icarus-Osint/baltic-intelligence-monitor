@echo off
setlocal EnableExtensions
cd /d "%~dp0"
echo ==============================================
echo Baltic OSINT Monitor - Initial Setup (Mistral-only core profile)
echo ==============================================
echo Varsayilan kurulum: requirements-core.txt (Gemini SDK KURULMAZ).
echo Eski/arsiv Gemini adaptoru icin: setup.bat --with-gemini (requirements.txt).
echo.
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
set "REQ_FILE=requirements-core.txt"
if /I "%~1"=="--with-gemini" set "REQ_FILE=requirements.txt"
echo Gerekli kutuphaneler kuruluyor (%REQ_FILE%)...
".venv\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 goto :error
".venv\Scripts\python.exe" -m pip install -r "%REQ_FILE%"
if errorlevel 1 goto :error
if not exist ".env" (
  copy ".env.example" ".env" >nul
  echo automation\.env dosyasi olusturuldu.
)
echo.
echo Kurulum tamamlandi.
echo Simdi automation\.env dosyasina MISTRAL_API_KEY degerinizi ekleyin.
echo API anahtarini kimseyle paylasmayin ve asla Git'e eklemeyin.
echo Bu betik hicbir API istegi gondermez ve zamanlanmis gorev olusturmaz.
pause
exit /b 0
:error
echo Kurulum sirasinda hata olustu. Ekrandaki hata mesajini kontrol edin.
pause
exit /b 1
