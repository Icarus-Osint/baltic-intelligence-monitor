@echo off
setlocal EnableExtensions
cd /d "%~dp0"
set "PYTHONDONTWRITEBYTECODE=1"
set "PY_EXE=.venv\Scripts\python.exe"

if not exist "%PY_EXE%" (
  echo Once setup.bat dosyasini calistirin ^(.venv bulunamadi^).
  pause
  exit /b 1
)

for /f "usebackq tokens=1,* delims==" %%A in (`"%PY_EXE%" -B -c "import json,subprocess,sys; p=json.loads(subprocess.check_output([sys.executable,'-B','run_mistral_research.py','--print-production-profile'], text=True)); print('CANON_CLI='+p['cli_flags_str']); print('CANON_DRY='+p['dry_run_flags_str']); print('CANON_MODEL='+p['model']); print('CANON_COST='+str(p['max_total_cost']))" 2^>nul`) do set "%%A=%%B"

if not defined CANON_CLI (
  echo HATA: Uretim profili run_mistral_research.py --print-production-profile ile okunamadi.
  pause
  exit /b 2
)

echo ============================================================================
echo OSINT Baltic Monitor - Mistral-Only Guvenli Calistirma Menusu
echo Aktif Profil : %CANON_MODEL% ^| Haftalik Butce Limiti: $%CANON_COST% USD
echo Politika     : 0 otomatik tekrar deneme ^| Gemini fallback YOK
echo ============================================================================
echo [1] Varsayilan: Guvenli cevrimdisi maliyet onizlemesi ^(--dry-run, $0.00^)
echo [2] Cevrimdisi guvenlik testi ^(--self-test, $0.00^)
echo [3] CANLI UCRETLI calistirma ^(GDELT + Mistral - acik onay gerektirir^)
echo.
set "CHOICE="
set /p "CHOICE=Seciminiz [1/2/3, Enter=1]: "
if "%CHOICE%"=="" set "CHOICE=1"

if "%CHOICE%"=="1" goto :dry_run
if "%CHOICE%"=="2" goto :self_test
if "%CHOICE%"=="3" goto :live_paid

echo Gecersiz secim ^(%CHOICE%^). Hicbir API istegi gonderilmedi.
pause
exit /b 2

:dry_run
set "LATEST_CHK="
for /f "delims=" %%F in ('dir /b /a-d /o-n "..\02_Raw_Data\Mistral_Inbox\gdelt_candidates_*.json" 2^>nul') do (
  if not defined LATEST_CHK set "LATEST_CHK=..\02_Raw_Data\Mistral_Inbox\%%F"
)
if not defined LATEST_CHK (
  for /f "delims=" %%F in ('dir /b /a-d /o-n "..\02_Raw_Data\Gemini_Inbox\gdelt_candidates_*.json" 2^>nul') do (
    if not defined LATEST_CHK set "LATEST_CHK=..\02_Raw_Data\Gemini_Inbox\%%F"
  )
)
if defined LATEST_CHK (
  echo Yerel checkpoint uzerinde cevrimdisi --dry-run calistiriliyor:
  echo   %LATEST_CHK%
  "%PY_EXE%" -B "run_mistral_research.py" --input-json "%LATEST_CHK%" %CANON_DRY%
  goto :done
)
echo Yerel checkpoint bulunamadi; ucretsiz --self-test calistiriliyor...
"%PY_EXE%" -B "run_mistral_research.py" --self-test
goto :done

:self_test
"%PY_EXE%" -B "run_mistral_research.py" --self-test
goto :done

:live_paid
if not exist ".env" (
  echo HATA: automation\.env bulunamadi.
  pause
  exit /b 2
)
echo.
echo UYARI: Bu secenek gercek GDELT ve ucretli Mistral API istegi gonderecektir.
echo Komut: "%PY_EXE%" -B "run_mistral_research.py" %CANON_CLI%
set "CONFIRM="
set /p "CONFIRM=Devam etmek icin tam olarak EVET-MISTRAL yazin: "
if not "%CONFIRM%"=="EVET-MISTRAL" (
  echo Canli calistirma iptal edildi. Hicbir API istegi gonderilmedi.
  pause
  exit /b 0
)
"%PY_EXE%" -B "run_mistral_research.py" %CANON_CLI%

:done
set "RC=%ERRORLEVEL%"
echo.
echo Islem kodu: %RC%
pause
exit /b %RC%
