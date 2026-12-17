[CmdletBinding()]
param(
    [string]$ProjectRoot = 'C:\Users\ext.h.alinejad\H\Grafana-Monitoring32'
)

$ErrorActionPreference = 'Stop'
$PackageRoot = (Resolve-Path -LiteralPath $PSScriptRoot).Path
$ProjectRoot = [System.IO.Path]::GetFullPath($ProjectRoot)

Write-Host 'HOTFIX16 deployment' -ForegroundColor Cyan
Write-Host "Package: $PackageRoot"
Write-Host "Target : $ProjectRoot"

if (-not (Test-Path -LiteralPath (Join-Path $ProjectRoot 'run_dashboard.py'))) {
    throw "The target is not the active project root (run_dashboard.py not found): $ProjectRoot"
}
if (-not (Test-Path -LiteralPath (Join-Path $ProjectRoot 'src\baseline_worker.py'))) {
    throw "The target does not contain src\baseline_worker.py: $ProjectRoot"
}
if (-not (Test-Path -LiteralPath (Join-Path $ProjectRoot 'web-dashboard\dashboard_api\baseline_builder.py'))) {
    throw "The target does not contain web-dashboard\dashboard_api\baseline_builder.py: $ProjectRoot"
}

# Do not replace Python modules while the dashboard/worker is running.
$active = @()
try {
    $embeddedPythonRoot = Join-Path $ProjectRoot 'bin\Python'
    $active = @(Get-CimInstance Win32_Process -ErrorAction Stop | Where-Object {
        $commandMatchesProject = $_.CommandLine -and
            $_.CommandLine.IndexOf($ProjectRoot, [System.StringComparison]::OrdinalIgnoreCase) -ge 0
        $executableMatchesProject = $_.ExecutablePath -and
            $_.ExecutablePath.StartsWith($embeddedPythonRoot, [System.StringComparison]::OrdinalIgnoreCase)
        ($commandMatchesProject -or $executableMatchesProject) -and
            $_.CommandLine -match '(?i)(run_dashboard\.py|baseline_worker\.py|web-dashboard[\\/]server\.py|run_collector(_v4)?\.py|run_core\.py|history_collector[\\/])'
    })
} catch {
    throw "Cannot verify whether the Dashboard/Worker is still running: $($_.Exception.Message). Close the application manually and rerun; no files were changed."
}
if ($active.Count -gt 0) {
    $active | Select-Object ProcessId, Name, CommandLine | Format-List | Out-Host
    throw 'Close all project services (Dashboard, Baseline Worker, Collector V4, Core and History Collector), then run this installer again. No files were changed.'
}

$relativeFiles = @(
    'run_dashboard.py',
    'collector_v4\baseline_source.py',
    'src\baseline_worker.py',
    'src\__init__.py',
    'scripts\replay_formula_v4.py',
    'scripts\__init__.py',
    'scripts\verify_formula_v4_replay_deployment.py',
    'web-dashboard\dashboard_api\baseline_builder.py',
    'web-dashboard\dashboard_api\web_dashboard_live_formula_v3.py',
    'web-dashboard\src\BaselineStudioPage.tsx'
)

foreach ($relative in $relativeFiles) {
    $source = Join-Path $PackageRoot $relative
    if (-not (Test-Path -LiteralPath $source -PathType Leaf)) {
        throw "Package is incomplete; required file is missing: $source"
    }
}

$stamp = Get-Date -Format 'yyyyMMdd_HHmmss'
$backupRoot = Join-Path $ProjectRoot "_hotfix_backups\HOTFIX16_$stamp"
New-Item -ItemType Directory -Path $backupRoot -Force | Out-Null

$copied = New-Object System.Collections.Generic.List[string]
try {
    foreach ($relative in $relativeFiles) {
        $source = Join-Path $PackageRoot $relative
        $destination = Join-Path $ProjectRoot $relative
        $backup = Join-Path $backupRoot $relative
        $destinationDirectory = Split-Path -Parent $destination
        $backupDirectory = Split-Path -Parent $backup
        New-Item -ItemType Directory -Path $destinationDirectory -Force | Out-Null
        New-Item -ItemType Directory -Path $backupDirectory -Force | Out-Null

        if (Test-Path -LiteralPath $destination -PathType Leaf) {
            Copy-Item -LiteralPath $destination -Destination $backup -Force
        }
        Copy-Item -LiteralPath $source -Destination $destination -Force
        $copied.Add($relative)
    }

    # Remove only Python bytecode caches for the code packages being replaced.
    foreach ($relativeDirectory in @('src', 'scripts', 'collector_v4', 'web-dashboard\dashboard_api')) {
        $directory = Join-Path $ProjectRoot $relativeDirectory
        if (Test-Path -LiteralPath $directory -PathType Container) {
            Get-ChildItem -LiteralPath $directory -Directory -Filter '__pycache__' -Recurse -ErrorAction SilentlyContinue |
                Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
        }
    }

    $embeddedPython = Join-Path $ProjectRoot 'bin\Python\python.exe'
    if (Test-Path -LiteralPath $embeddedPython -PathType Leaf) {
        $python = $embeddedPython
    } else {
        $pythonCommand = Get-Command python -ErrorAction Stop
        $python = $pythonCommand.Source
    }

    Write-Host "`nRunning deployment verification with: $python" -ForegroundColor Cyan
    & $python (Join-Path $ProjectRoot 'scripts\verify_formula_v4_replay_deployment.py')
    if ($LASTEXITCODE -ne 0) {
        throw "HOTFIX16 verification failed with exit code $LASTEXITCODE. The previous files will be restored."
    }

    Write-Host "`nHOTFIX16 installed and verified." -ForegroundColor Green
    Write-Host "Backup: $backupRoot"
    Write-Host 'The existing run_dashboard.bat, port setting, config files, SQLite databases, Parquet data, Baseline artifacts, checkpoints and caches were not overwritten.' -ForegroundColor Yellow
} catch {
    Write-Host "`nDeployment failed: $($_.Exception.Message)" -ForegroundColor Red
    foreach ($relative in $copied) {
        $backup = Join-Path $backupRoot $relative
        $destination = Join-Path $ProjectRoot $relative
        if (Test-Path -LiteralPath $backup -PathType Leaf) {
            New-Item -ItemType Directory -Path (Split-Path -Parent $destination) -Force | Out-Null
            Copy-Item -LiteralPath $backup -Destination $destination -Force
        } elseif (Test-Path -LiteralPath $destination -PathType Leaf) {
            Remove-Item -LiteralPath $destination -Force
        }
    }
    throw
}
