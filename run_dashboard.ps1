# Start SHAD/RUBIKA web dashboard (Windows)
# Usage:
#   .\run_dashboard.ps1
#   .\run_dashboard.ps1 -Port 8766
#   .\run_dashboard.ps1 -HostAddr 127.0.0.1 -Port 8765

param(
    [string]$HostAddr = $(if ($env:DASHBOARD_HOST) { $env:DASHBOARD_HOST } else { "0.0.0.0" }),
    [int]$Port = $(if ($env:DASHBOARD_PORT) { [int]$env:DASHBOARD_PORT } else { 8765 })
)

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

$Py = "python"
$Portable = Join-Path $Root "bin\python\python.exe"
if (Test-Path $Portable) { $Py = $Portable }

$DistIndex = Join-Path $Root "web-dashboard\dist\index.html"
if (-not (Test-Path $DistIndex)) {
    Write-Host "ERROR: web-dashboard\dist not built. On a build machine run:" -ForegroundColor Red
    Write-Host "  cd web-dashboard; npm run build"
    exit 2
}

Write-Host "Python : $Py"
Write-Host "URL    : http://${HostAddr}:${Port}/"
& $Py (Join-Path $Root "run_dashboard.py") --host $HostAddr --port $Port
