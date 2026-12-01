[CmdletBinding(SupportsShouldProcess=$true,ConfirmImpact='High')]
param()
. (Join-Path $PSScriptRoot 'scripts\common.ps1')
$name = Get-PersonalTaskName
if ((Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue) -and $PSCmdlet.ShouldProcess($name,'Remove the current installation logon task')) {
    Unregister-ScheduledTask -TaskName $name -Confirm:$false
    Write-Operation "Removed task $name."
}

