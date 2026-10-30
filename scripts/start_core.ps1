# Start Core detection loop (portable)
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
if (-not (Test-Path $Root)) { $Root = Get-Location }
Set-Location $Root

$py = Join-Path $Root "bin\python\python.exe"
if (-not (Test-Path $py)) {
  $py = "python"
}

$cmd = $args
if (-not $cmd -or $cmd.Count -eq 0) { $cmd = @("loop") }

Write-Host "Starting Core: $py run_core.py $($cmd -join ' ')" -ForegroundColor Cyan
& $py (Join-Path $Root "run_core.py") @cmd
exit $LASTEXITCODE
