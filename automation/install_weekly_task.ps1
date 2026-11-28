param(
    [switch]$Register,
    [switch]$Enable,
    [switch]$ConfirmPaidTask
)

$ErrorActionPreference = 'Stop'
$env:PYTHONDONTWRITEBYTECODE = '1'
$AutomationDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$Python = Join-Path $AutomationDir '.venv\Scripts\python.exe'
$Script = Join-Path $AutomationDir 'run_mistral_research.py'
$EnvFile = Join-Path $AutomationDir '.env'

if (-not (Test-Path $Python)) {
    throw 'Python sanal ortami bulunamadi. Once setup.bat dosyasini calistirin.'
}
if (-not (Test-Path $Script)) {
    throw 'run_mistral_research.py bulunamadi.'
}
if (-not (Test-Path $EnvFile)) {
    throw 'automation\.env dosyasi bulunamadi. MISTRAL_API_KEY ayarlayin.'
}
$envText = Get-Content $EnvFile -Raw -Encoding UTF8
if ($envText -notmatch '(?m)^MISTRAL_API_KEY=(?!PASTE_YOUR_API_KEY_HERE\s*$).+') {
    throw 'MISTRAL_API_KEY ayarlanmamis. automation\.env dosyasini kontrol edin.'
}

$profileJson = & $Python -B $Script --print-production-profile
if ($LASTEXITCODE -ne 0) {
    throw 'Kanonsal Mistral uretim profili alinamadi.'
}
$profile = $profileJson | ConvertFrom-Json

$TaskName = [string]$profile.task_name
$LegacyTaskName = [string]$profile.legacy_gemini_task_name
$Arguments = "-B `"$Script`" $($profile.cli_flags_str)"

# Strictly compute next future Saturday 09:00 local time so StartWhenAvailable never fires immediately
$nowLocal = Get-Date
$daysUntilSat = (([int][DayOfWeek]::Saturday - [int]$nowLocal.DayOfWeek) + 7) % 7
$candidateDate = $nowLocal.Date.AddDays($daysUntilSat).AddHours(9)
if ($candidateDate -le $nowLocal) {
    $candidateDate = $candidateDate.AddDays(7)
}
$StartBoundary = $candidateDate.ToString('yyyy-MM-ddTHH:mm:sszzz')

$legacyTask = Get-ScheduledTask -TaskName $LegacyTaskName -ErrorAction SilentlyContinue
$legacyState = if ($legacyTask) { [string]$legacyTask.State } else { 'NotFound' }

Write-Host '=== OSINT Mistral Weekly Research - Gorev Onizlemesi ===' -ForegroundColor Cyan
Write-Host "TaskName        : $TaskName"
Write-Host "Execute         : $Python"
Write-Host "Arguments       : $Arguments"
Write-Host "WorkingDir      : $AutomationDir"
Write-Host "Schedule        : Her Cumartesi 09:00 (StartBoundary=$StartBoundary)"
Write-Host "Settings        : MultipleInstances=IgnoreNew | TimeLimit=4h | StartWhenAvailable | WakeToRun | InteractiveToken"
Write-Host "Legacy Gemini   : $LegacyTaskName ($legacyState - otomatik yeniden etkinlestirilmez)"

if (-not $Register -and -not $Enable) {
    Write-Host ''
    Write-Host 'ONIZLEME MODU: Hicbir zamanlanmis gorev kaydedilmedi, etkinlestirilmedi veya calistirilmadi.' -ForegroundColor Yellow
    Write-Host 'Devre disi olarak kaydetmek icin: -Register'
    Write-Host 'Etkinlestirmek icin (-Enable): Gemini gorevinin Disabled oldugunu dogrulayin ve -ConfirmPaidTask veya EVET-MISTRAL onayi verin.'
    exit 0
}

if ($Register) {
    $Action = New-ScheduledTaskAction -Execute $Python -Argument $Arguments -WorkingDirectory $AutomationDir
    $Trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Saturday -At $candidateDate.ToString('yyyy-MM-ddTHH:mm:ss')
    $Trigger.StartBoundary = $StartBoundary
    $Settings = New-ScheduledTaskSettingsSet `
        -Disable `
        -StartWhenAvailable `
        -WakeToRun `
        -AllowStartIfOnBatteries `
        -DontStopIfGoingOnBatteries `
        -MultipleInstances IgnoreNew `
        -ExecutionTimeLimit (New-TimeSpan -Hours 4)
    $Principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
    $Description = 'Runs free GDELT source discovery and Mistral Small structured analysis each Saturday at 09:00; saves outputs to OSINT-Research\02_Raw_Data\Mistral_Inbox.'
    $TaskObj = New-ScheduledTask -Action $Action -Trigger $Trigger -Settings $Settings -Principal $Principal -Description $Description
    Register-ScheduledTask -TaskName $TaskName -InputObject $TaskObj -Force | Out-Null
    Write-Host "Gorev ilk asamada DEVRE DISI (Disabled) olarak kaydedildi: $TaskName" -ForegroundColor Green
}

if ($Enable) {
    if ($legacyTask -and $legacyTask.State -ne 'Disabled') {
        throw "Guvenlik durdurmasi: '$LegacyTaskName' gorevi '$($legacyTask.State)' durumunda. Once eski Gemini gorevini devre disi birakin."
    }
    if ($candidateDate -le (Get-Date)) {
        throw "Guvenlik durdurmasi: StartBoundary ($StartBoundary) gecmiste oldugu icin anlik telafi calistirmasi riski var."
    }
    if (-not $ConfirmPaidTask) {
        $reply = Read-Host "Haftalik ucretli Mistral gorevini (limit `$$($profile.max_total_cost)) etkinlestirmek icin tam olarak EVET-MISTRAL yazin"
        if ($reply -ne 'EVET-MISTRAL') {
            Write-Host 'Etkinlestirme iptal edildi. Gorev devre disi kaldi.' -ForegroundColor Yellow
            exit 0
        }
    }
    Enable-ScheduledTask -TaskName $TaskName | Out-Null
    $info = Get-ScheduledTask -TaskName $TaskName | Get-ScheduledTaskInfo
    Write-Host "Gorev etkinlestirildi: $TaskName (State=Ready, NextRunTime=$($info.NextRunTime))." -ForegroundColor Green
}

Write-Host 'Not: Gorevin calismasi icin bilgisayarin acik/uyanik ve InteractiveToken oturumunun acik olmasi gerekir; betik asla el ile hemen calistirmaz.'
