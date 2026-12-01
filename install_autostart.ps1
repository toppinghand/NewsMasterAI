[CmdletBinding(SupportsShouldProcess=$true,ConfirmImpact='High')]
param()
. (Join-Path $PSScriptRoot 'scripts\common.ps1')
if (!(Test-Path -LiteralPath $PythonExe)) { throw 'Run setup.ps1 first.' }
$name = Get-PersonalTaskName
$identity = [Security.Principal.WindowsIdentity]::GetCurrent().Name
if ($PSCmdlet.ShouldProcess($identity,"Register current-user logon task $name")) {
    $action = New-ScheduledTaskAction -Execute (Join-Path $ProjectDir '.venv\Scripts\pythonw.exe') -Argument '-m backend.control supervise' -WorkingDirectory $ProjectDir
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $identity
    $principal = New-ScheduledTaskPrincipal -UserId $identity -LogonType Interactive -RunLevel Limited
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -RestartCount 20 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
    Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null
    Write-Operation "Registered current-user logon task $name."
}

