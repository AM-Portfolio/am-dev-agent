# Start am-dev-agent API (+ optional Temporal worker) using repo .env
# Prerequisite: copy .env.example → .env; ASRAX_HOME pilot + `am ai sync`
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

if (-not (Test-Path "$Root\.env")) {
    Write-Error "Missing $Root\.env — copy .env.example and fill pilot paths."
}

Write-Host "Starting am-dev-agent API (loads .env)…"
$api = Start-Process -PassThru -NoNewWindow -FilePath "python" -ArgumentList @(
    "-m", "am_dev_agent.app"
) -WorkingDirectory $Root

$envFile = Get-Content "$Root\.env" -Raw
$temporalOn = $envFile -match '(?m)^\s*DEV_AGENT_TEMPORAL_ENABLED\s*=\s*1\s*$'
if ($temporalOn) {
    Write-Host "Starting Temporal worker…"
    $worker = Start-Process -PassThru -NoNewWindow -FilePath "python" -ArgumentList @(
        "-m", "am_dev_agent.worker"
    ) -WorkingDirectory $Root
    Write-Host "API pid=$($api.Id) worker pid=$($worker.Id)"
} else {
    Write-Host "API pid=$($api.Id) (Temporal off)"
}

Write-Host "Health: http://127.0.0.1:8095/api/v1/dev-agent/health"
Write-Host "Stop: Stop-Process -Id $($api.Id)"
