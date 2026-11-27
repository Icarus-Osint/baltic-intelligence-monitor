$TaskName = 'OSINT Gemini Weekly Research'
$Task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($Task) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Host 'Zamanlanmis Gemini gorevi kaldirildi.' -ForegroundColor Green
} else {
    Write-Host 'Bu adla kayitli bir gorev bulunamadi.'
}
