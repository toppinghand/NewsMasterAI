. (Join-Path $PSScriptRoot 'scripts\common.ps1')
Invoke-Control @('status')
Write-Operation 'Service state checked.'

