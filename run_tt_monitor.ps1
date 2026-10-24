# Start SDM TT Monitor from fixed path
# Usage: .\run_tt_monitor.ps1

$TtScript = "e:\SDM_TT_Monitor\tt_monitor-v76.py"
$TtDir    = "e:\SDM_TT_Monitor"

if (-not (Test-Path $TtScript)) {
    Write-Host "ERROR: Script not found: $TtScript" -ForegroundColor Red
    exit 1
}

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Py = "python"
$Portable = Join-Path $Root "bin\python\python.exe"
if (Test-Path $Portable) { $Py = $Portable }

Write-Host "Starting TT Monitor"
Write-Host "  Script : $TtScript"
Write-Host "  Python : $Py"
Write-Host "  Workdir: $TtDir"

Set-Location $TtDir
& $Py $TtScript @args
exit $LASTEXITCODE
