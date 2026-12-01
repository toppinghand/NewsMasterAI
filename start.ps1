[CmdletBinding()]
param()
. (Join-Path $PSScriptRoot 'scripts\common.ps1')
if (!(Test-Path -LiteralPath (Join-Path $ProjectDir 'frontend\dist\index.html'))) { throw 'Front-end build missing. Run setup.ps1.' }
$state = Get-ServiceState
if ($state.ready) { Write-Operation "Ready at $($state.address)"; return }
if (!$state.running) {
    Write-Operation 'Starting private loopback service.'
    $proc = Start-Process -FilePath $PythonExe -ArgumentList @('-m','backend.control','supervise') -WorkingDirectory $ProjectDir -WindowStyle Hidden -PassThru
}
for ($i=0; $i -lt 40; $i++) {
    Start-Sleep -Milliseconds 600
    $state = Get-ServiceState
    if ($state.ready) { Write-Operation "Ready at $($state.address)"; return }
    if ($proc -and $proc.HasExited -and !$state.running) { break }
}
if ($proc -and !$proc.HasExited) { Invoke-Control @('stop') }
throw 'Startup failed. Check logs/service.log and the configured loopback port.'

