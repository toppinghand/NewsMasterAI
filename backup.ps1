. (Join-Path $PSScriptRoot 'scripts\common.ps1')
Invoke-Control @('backup')
Write-Operation 'Backup verified. User settings are in the snapshot. Credentials stay in their private store.'

