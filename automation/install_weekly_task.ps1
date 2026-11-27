$ErrorActionPreference = 'Stop'
$AutomationDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$Python = Join-Path $AutomationDir '.venv\Scripts\python.exe'
$Script = Join-Path $AutomationDir 'run_gemini_research.py'
$EnvFile = Join-Path $AutomationDir '.env'

if (-not (Test-Path $Python)) {
    throw 'Python sanal ortami bulunamadi. Once setup.bat dosyasini calistirin.'
}
if (-not (Test-Path $EnvFile)) {
    throw 'automation\.env dosyasi bulunamadi. Once setup.bat dosyasini calistirin ve API anahtarinizi ayarlayin.'
}
$envText = Get-Content $EnvFile -Raw
if ($envText -notmatch '(?m)^GEMINI_API_KEY=(?!PASTE_YOUR_API_KEY_HERE\s*$).+') {
    throw 'GEMINI_API_KEY ayarlanmamis. automation\.env dosyasini kontrol edin.'
}

$TaskName = 'OSINT Gemini Weekly Research'
$Action = New-ScheduledTaskAction -Execute $Python -Argument "`"$Script`"" -WorkingDirectory $AutomationDir
$Trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Saturday -At 9:00AM
$Settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -WakeToRun -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 4)
$Principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Settings $Settings -Principal $Principal -Description 'Runs free GDELT source discovery and Gemini Flash-Lite analysis each Saturday; saves outputs to OSINT-Research\02_Raw_Data\Gemini_Inbox.' -Force | Out-Null
Write-Host "Zamanlanmis gorev olusturuldu: $TaskName" -ForegroundColor Green
Write-Host 'Her Cumartesi 09:00 - Windows bilgisayarinizin yerel saat dilimi.'
Write-Host 'Not: Gorevin calismasi icin bilgisayarin acik/uyanmis ve kullanici oturumunun acik olmasi gerekir.'
