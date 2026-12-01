[CmdletBinding(SupportsShouldProcess=$true,ConfirmImpact='High')]
param([Parameter(Mandatory=$true)][string]$BackupFile)
. (Join-Path $PSScriptRoot 'scripts\common.ps1')
$selected = (Resolve-Path -LiteralPath $BackupFile -ErrorAction Stop).Path
if (!(Test-Path -LiteralPath $selected -PathType Leaf)) { throw 'Choose a NewsMasterAI snapshot file.' }
if ($PSCmdlet.ShouldProcess($ProjectDir,'Stop NewsMasterAI, take a protective snapshot and restore the selected database')) {
    Invoke-Control @('validate-backup',$selected)
    $wasRunning = (Get-ServiceState).running
    if ($wasRunning) { & (Join-Path $ProjectDir 'stop.ps1') }
    try { Invoke-Control @('restore',$selected) }
    catch {
        $dataDir = if ($env:NEWSMASTER_DATA_DIR) { $env:NEWSMASTER_DATA_DIR } else { Join-Path $ProjectDir 'data' }
        if ($wasRunning -and !(Test-Path -LiteralPath (Join-Path $dataDir 'restore.pending'))) {
            & (Join-Path $ProjectDir 'start.ps1')
        }
        throw
    }
    Write-Operation 'Restore complete. Reconcile the budget and notification history before enabling integrations.'
    if ($wasRunning) { & (Join-Path $ProjectDir 'start.ps1') }
}

