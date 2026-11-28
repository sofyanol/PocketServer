# Automatically forwards the Media Manager port (8082 -> localhost:18082) whenever USB ADB is connected.
$adb = Join-Path $PSScriptRoot "..\media-manager\adb\adb.exe"
if (-not (Test-Path $adb)) {
    $adb = "adb" # Fallback to system PATH
}

Write-Host "Watching for USB ADB connection to auto-forward port 18082 -> 8082..." -ForegroundColor Cyan
while ($true) {
    $state = & $adb get-state 2>$null
    if ($LASTEXITCODE -eq 0) {
        & $adb forward tcp:18082 tcp:8082 2>$null | Out-Null
    }
    Start-Sleep -Seconds 10
}
