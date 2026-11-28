param(
    [switch]$Disable,
    [switch]$Remove
)

# Safe helper for the Mistral weekly task only.
# - Default: read-only status preview (changes nothing).
# - -Disable: disables the task (reversible, keeps the definition).
# - -Remove : unregisters the task after typing SIL-MISTRAL.
# The legacy Gemini task is never modified, enabled, or removed by this script.
$ErrorActionPreference = 'Stop'
$TaskName = 'OSINT Mistral Weekly Research'
$LegacyTaskName = 'OSINT Gemini Weekly Research'

$Task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
$Legacy = Get-ScheduledTask -TaskName $LegacyTaskName -ErrorAction SilentlyContinue
$legacyState = if ($Legacy) { [string]$Legacy.State } else { 'NotFound' }

Write-Host "Gorev            : $TaskName ($(if ($Task) { $Task.State } else { 'NotFound' }))"
Write-Host "Eski Gemini gorevi: $LegacyTaskName ($legacyState) - bu betik tarafindan DEGISTIRILMEZ"

if (-not $Task) {
    Write-Host 'Bu adla kayitli bir Mistral gorevi bulunamadi.'
    exit 0
}

if (-not $Disable -and -not $Remove) {
    Write-Host 'ONIZLEME MODU: Hicbir degisiklik yapilmadi.'
    Write-Host 'Devre disi birakmak icin: -Disable   |   Kalici silmek icin: -Remove'
    exit 0
}

if ($Disable) {
    Disable-ScheduledTask -TaskName $TaskName | Out-Null
    Write-Host "Gorev devre disi birakildi: $TaskName" -ForegroundColor Green
}

if ($Remove) {
    $reply = Read-Host 'Gorevi kalici olarak silmek icin tam olarak SIL-MISTRAL yazin'
    if ($reply -ne 'SIL-MISTRAL') {
        Write-Host 'Silme iptal edildi. Gorev degistirilmedi.' -ForegroundColor Yellow
        exit 0
    }
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Host "Gorev silindi: $TaskName" -ForegroundColor Green
}
