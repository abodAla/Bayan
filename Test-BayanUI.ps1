[CmdletBinding()]
param([switch] $Stop)
$ErrorActionPreference = 'Stop'
$composeFile = Join-Path $PSScriptRoot 'compose.institution-test.yml'
if ($Stop) {
    docker compose -f $composeFile down
    exit $LASTEXITCODE
}
docker compose -f $composeFile up -d --build --wait
if ($LASTEXITCODE -ne 0) { throw 'Could not start the test stack. Check Docker Desktop and ports 3100/8100.' }
docker compose -f $composeFile exec api python /app/test_ui_owner.py
if ($LASTEXITCODE -ne 0) { throw 'Could not provision the test owner.' }
Write-Host 'Sign in as owner@bayan.test with your test password.'
Start-Process 'http://localhost:3100/settings/members'
