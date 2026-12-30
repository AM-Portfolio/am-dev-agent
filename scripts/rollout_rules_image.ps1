# Puts the dev CLI worker on the image that writes the .md rules Claude Code loads.
# Run this yourself while no dev session is running.

$image = 'ghcr.io/am-portfolio/am-dev-agent/am-dev-agent-cli:local-amctl-rules'
$cluster = 'am-dev-apps'
$context = "kind-$cluster"
$namespace = 'am-apps-dev'
$worker = 'am-dev-agent-cli-worker'

function Invoke-Step($title, [scriptblock]$command) {
    Write-Host "`n== $title"
    $global:LASTEXITCODE = $null
    & $command
    if ($LASTEXITCODE -ne 0) { throw "Stopped at: $title" }
}

try {
    Invoke-Step 'Load the image into the cluster' { kind load docker-image $image --name $cluster }
    Invoke-Step 'Switch the worker to the new image' { kubectl --context $context -n $namespace set image "deploy/$worker" "$worker=$image" }
    Invoke-Step 'Wait for the new pod' { kubectl --context $context -n $namespace rollout status "deploy/$worker" --timeout=180s }
    Invoke-Step 'Rule files in the new pod (the sync may need a few seconds)' {
        Start-Sleep -Seconds 30
        kubectl --context $context -n $namespace exec "deploy/$worker" -- sh -c 'ls ~/.claude/rules/*.md'
    }
    Write-Host "`nDone. Note: re-applying deploy/dev-cli-worker.yaml puts the old image tag back."
} catch {
    Write-Host "`n$($_.Exception.Message)" -ForegroundColor Red
}
Read-Host 'Press Enter to close'
