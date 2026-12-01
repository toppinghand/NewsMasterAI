$ErrorActionPreference = 'Stop'
$ProjectDir = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$PythonExe = Join-Path $ProjectDir '.venv\Scripts\python.exe'
$LogDir = Join-Path $ProjectDir 'logs'
if ($env:NEWSMASTER_DATA_DIR) {
    $LogDir = Join-Path (Split-Path -Parent ([IO.Path]::GetFullPath($env:NEWSMASTER_DATA_DIR))) 'logs'
}
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

function Write-Operation([string]$Message) {
    $logPath = Join-Path $LogDir 'operations.log'
    if ((Test-Path -LiteralPath $logPath) -and (Get-Item -LiteralPath $logPath).Length -gt 1048576) {
        Move-Item -LiteralPath $logPath -Destination "$logPath.1" -Force
    }
    Add-Content -LiteralPath $logPath -Value ("{0:o} {1}" -f (Get-Date), $Message) -Encoding UTF8
    Write-Host $Message
}

function Invoke-Checked([string]$Executable, [string[]]$Arguments) {
    & $Executable @Arguments
    if ($LASTEXITCODE -ne 0) {
        $failure = $LASTEXITCODE
        Write-Operation ("Command failed: {0} (exit {1})" -f (Split-Path -Leaf $Executable),$failure)
        throw "Command failed (exit $failure). See logs and the error above."
    }
}

function Invoke-Control([string[]]$Arguments) {
    if (!(Test-Path -LiteralPath $PythonExe)) { throw 'Python environment missing. Run setup.ps1 first.' }
    Push-Location -LiteralPath $ProjectDir
    try { Invoke-Checked $PythonExe (@('-m','backend.control') + $Arguments) }
    finally { Pop-Location }
}

function Get-ServiceState {
    $json = (Invoke-Control @('status')) -join [Environment]::NewLine
    return ($json | ConvertFrom-Json)
}

function Get-PersonalTaskName {
    $sha = [Security.Cryptography.SHA256]::Create()
    try {
        $hash = $sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($ProjectDir.ToLowerInvariant()))
        return 'NewsMasterAI-' + ([BitConverter]::ToString($hash,0,5) -replace '-','')
    } finally { $sha.Dispose() }
}

