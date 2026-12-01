. (Join-Path $PSScriptRoot 'scripts\common.ps1')
Invoke-Control @('stop')
Write-Operation 'NewsMasterAI stopped.'

