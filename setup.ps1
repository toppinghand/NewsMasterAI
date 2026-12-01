[CmdletBinding()]
param([string]$PythonPath, [string]$NpmPath)
. (Join-Path $PSScriptRoot 'scripts\common.ps1')
Write-Operation 'Setup started.'
Push-Location -LiteralPath $ProjectDir
try {
    if (!(Test-Path -LiteralPath $PythonExe)) {
        $candidates = @()
        if ($PythonPath) { $candidates += $PythonPath }
        else {
            $candidates += @(Get-Command python.exe -All -ErrorAction SilentlyContinue | Where-Object { $_.Source -notlike '*\Microsoft\WindowsApps\*' } | ForEach-Object Source)
            $candidates += @('D:\anaconda3\python.exe')
        }
        $chosen = $null
        foreach ($candidate in $candidates) {
            if (!(Test-Path -LiteralPath $candidate)) { continue }
            & $candidate -c 'import sys; sys.exit(0 if sys.version_info >= (3,11) else 1)'
            if ($LASTEXITCODE -eq 0) { $chosen = $candidate; break }
        }
        if (!$chosen) { throw 'Python 3.11+ required. Specify -PythonPath C:\path\to\python.exe.' }
        Invoke-Checked $chosen @('-m','venv','.venv')
    }
    Invoke-Checked $PythonExe @('-m','pip','install','--disable-pip-version-check','-r','requirements.lock.txt')
    if (!$NpmPath) {
        $npm = Get-Command npm.cmd -ErrorAction SilentlyContinue
        if ($npm) { $NpmPath = $npm.Source } else { $NpmPath = 'D:\NodeJS\npm.cmd' }
    }
    if (!(Test-Path -LiteralPath $NpmPath)) { throw 'Node and npm required for setup. Specify -NpmPath.' }
    $env:Path = (Split-Path -Parent $NpmPath) + ';' + $env:Path
    Push-Location -LiteralPath (Join-Path $ProjectDir 'frontend')
    try { Invoke-Checked $NpmPath @('ci','--no-audit','--no-fund'); Invoke-Checked $NpmPath @('run','build') }
    finally { Pop-Location }
    Invoke-Control @('init')
    Write-Operation 'Setup complete. Run .\start.ps1.'
} finally { Pop-Location }

