. (Join-Path $PSScriptRoot 'scripts\common.ps1')
& (Join-Path $ProjectDir 'stop.ps1')
& (Join-Path $ProjectDir 'start.ps1')

