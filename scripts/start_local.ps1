# Local multi-process launcher (plan section 11/14: one command for 5 backends + frontend).
# Usage:
#   powershell -ExecutionPolicy Bypass -File scripts\start_local.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\start_local.ps1 -NoFrontend
#   powershell -ExecutionPolicy Bypass -File scripts\start_local.ps1 -Stop
# Database settings are read from the project .env; no credentials live in this script.
param(
    [switch]$Stop,
    [switch]$NoFrontend
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root ".venv\Scripts\python.exe"
$pidFile = Join-Path $env:TEMP "ssa-local-pids.json"
$logDir = Join-Path $env:TEMP "ssa-local-logs"

if ($Stop) {
    if (Test-Path $pidFile) {
        Get-Content $pidFile -Raw | ConvertFrom-Json | ForEach-Object {
            # /T kills the whole tree: npm.cmd spawns node, which holds port 8080.
            & taskkill /PID $_.pid /T /F 2>$null | Out-Null
        }
        Remove-Item $pidFile -Force
        Write-Host "stopped all local processes"
    } else {
        Write-Host "no pid file, nothing to stop"
    }
    return
}

if (-not (Test-Path $python)) {
    throw "python not found: $python (create .venv first)"
}

New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$env:PYTHONPATH = Join-Path $root "src"
if (-not $env:SSA_LLM_PROVIDER) { $env:SSA_LLM_PROVIDER = "mock" }

$services = @(
    @{ Module = "ssa.orchestrator.service:app"; Port = 8000 },
    @{ Module = "ssa.constraints.service:app"; Port = 8001 },
    @{ Module = "ssa.solver.service:app"; Port = 8002 },
    @{ Module = "ssa.data.service:app"; Port = 8003 },
    @{ Module = "ssa.evalsvc.service:app"; Port = 8004 }
)

$started = @()
foreach ($svc in $services) {
    $proc = Start-Process -FilePath $python `
        -ArgumentList "-m", "uvicorn", $svc.Module, "--port", $svc.Port, "--log-level", "warning" `
        -WorkingDirectory $root -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput (Join-Path $logDir "$($svc.Port).out.log") `
        -RedirectStandardError (Join-Path $logDir "$($svc.Port).err.log")
    $started += @{ name = "svc-$($svc.Port)"; pid = $proc.Id }
}

if (-not $NoFrontend) {
    $npm = (Get-Command npm.cmd -ErrorAction Stop).Source
    $front = Start-Process -FilePath $npm `
        -ArgumentList "run", "dev", "--", "--port", "8080", "--strictPort" `
        -WorkingDirectory (Join-Path $root "frontend") -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput (Join-Path $logDir "frontend.out.log") `
        -RedirectStandardError (Join-Path $logDir "frontend.err.log")
    $started += @{ name = "frontend"; pid = $front.Id }
}

$started | ConvertTo-Json | Set-Content -Path $pidFile -Encoding ASCII

$failed = @()
foreach ($svc in $services) {
    $ok = $false
    for ($i = 0; $i -lt 30; $i++) {
        try {
            $resp = Invoke-RestMethod "http://localhost:$($svc.Port)/healthz" -TimeoutSec 2
            if ($resp.status -eq "ok") { $ok = $true; break }
        } catch { Start-Sleep -Seconds 1 }
    }
    if ($ok) { Write-Host ("{0} ok" -f $svc.Port) } else { $failed += $svc.Port }
}

if ($failed.Count -gt 0) {
    Write-Host ("failed ports: {0}; logs: {1}" -f ($failed -join ","), $logDir)
    exit 1
}

Write-Host "backends: http://localhost:8000 (orchestrator) .. 8004 (eval)"
if (-not $NoFrontend) { Write-Host "frontend: http://localhost:8080" }
Write-Host ("logs: {0}; stop with -Stop" -f $logDir)
