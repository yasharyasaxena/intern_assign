# Run from the repo root. Use the same project name to inspect or extend a demo.
param(
    [ValidatePattern('^followup-sim-[a-z0-9-]+$')]
    [string]$Project = 'followup-sim-demo',
    [string]$EnvFile = '.env',
    [string[]]$SimulationArgs = @('--scenario', 'demo'),
    [switch]$Stop
)
$ErrorActionPreference = 'Stop'
function Invoke-SimulationCompose {
    docker compose --env-file $EnvFile -p $Project -f compose.yaml -f compose.simulation.yaml @args
    if ($LASTEXITCODE -ne 0) { throw "Docker Compose failed ($LASTEXITCODE)" }
}
if ($Stop) {
    Invoke-SimulationCompose down
    return
}
Invoke-SimulationCompose up --build --detach --wait
Invoke-SimulationCompose exec -T backend python -m app.cli.import_invoices /data/invoices.csv
Invoke-SimulationCompose exec -T backend python -m app.cli.simulate_inbox @SimulationArgs
Write-Host 'Simulation dashboard at http://localhost:3100. The worker processes replies in the background.'
