[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$ServiceName = 'GnirehtetUSBService'
$Identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$Principal = [Security.Principal.WindowsPrincipal]::new($Identity)
if (-not $Principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Servisi başlatmak için yönetici PowerShell penceresi gereklidir.'
}
Start-Service -Name $ServiceName
(Get-Service -Name $ServiceName).WaitForStatus('Running', [TimeSpan]::FromSeconds(30))
Get-Service -Name $ServiceName | Format-List Name, DisplayName, Status, StartType

