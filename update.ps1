[CmdletBinding()]
param([string]$Revision)
. (Join-Path $PSScriptRoot 'scripts\common.ps1')
Push-Location -LiteralPath $ProjectDir
try {
    if ($Revision) {
        if ($Revision.StartsWith('-')) { throw 'Invalid revision.' }
        if (git status --porcelain) { throw 'Save your local changes before updating the checkout.' }
        $commit = (git rev-parse --verify "$Revision^{commit}")
        if ($LASTEXITCODE -ne 0) { throw 'Unknown local Git revision.' }
        & git merge-base --is-ancestor HEAD $commit
        if ($LASTEXITCODE -ne 0) { throw 'Update must be a fast-forward.' }
    }
    $wasRunning = (Get-ServiceState).running
    if ($wasRunning) { & (Join-Path $ProjectDir 'stop.ps1') }
    & (Join-Path $ProjectDir 'backup.ps1')
    if ($Revision) { Invoke-Checked 'git' @('merge','--ff-only',$commit) }
    & (Join-Path $ProjectDir 'setup.ps1')
    if ($wasRunning) { & (Join-Path $ProjectDir 'start.ps1') }
    Write-Operation 'Update complete.'
} finally { Pop-Location }

