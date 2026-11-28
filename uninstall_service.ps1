[CmdletBinding()]
param(
    [switch]$KeepInstalledFiles,
    [switch]$KeepAdbKeys
)

$ErrorActionPreference = 'Stop'
$ServiceName = 'GnirehtetUSBService'
$InstallDirectory = 'C:\Program Files\Gnirehtet'
$ProgramDataDirectory = 'C:\ProgramData\Gnirehtet'

function Test-Administrator {
    $Identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $Principal = [Security.Principal.WindowsPrincipal]::new($Identity)
    return $Principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Assert-SafeTarget([string]$Path, [string]$Expected) {
    if (-not $Path.Equals($Expected, [StringComparison]::OrdinalIgnoreCase)) {
        throw "Güvenlik denetimi başarısız. Silme hedefi: $Path"
    }
}

if (-not (Test-Administrator)) {
    throw 'Bu kaldırma betiği yönetici PowerShell penceresinde çalıştırılmalıdır.'
}

$Service = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
if ($Service) {
    if ($Service.Status -ne 'Stopped') {
        Stop-Service -Name $ServiceName
        $Service.WaitForStatus('Stopped', [TimeSpan]::FromSeconds(30))
    }
    & sc.exe delete $ServiceName | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Servis kaydı silinemedi.' }
}

# Yalnızca kurulum dizinindeki kopyadan çalışan kalıntı süreçler hedeflenir.
$InstalledGnirehtet = Join-Path $InstallDirectory 'gnirehtet.exe'
Get-CimInstance Win32_Process -Filter "Name='gnirehtet.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.ExecutablePath -and $_.ExecutablePath.Equals($InstalledGnirehtet, [StringComparison]::OrdinalIgnoreCase) } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }

if (-not $KeepInstalledFiles -and (Test-Path -LiteralPath $InstallDirectory)) {
    Assert-SafeTarget -Path $InstallDirectory -Expected 'C:\Program Files\Gnirehtet'
    Remove-Item -LiteralPath $InstallDirectory -Recurse -Force
}

if (-not $KeepAdbKeys -and (Test-Path -LiteralPath $ProgramDataDirectory)) {
    Assert-SafeTarget -Path $ProgramDataDirectory -Expected 'C:\ProgramData\Gnirehtet'
    Remove-Item -LiteralPath $ProgramDataDirectory -Recurse -Force
}

Write-Host "$ServiceName kaldırıldı. Kaynak ServiceProject ve gnirehtet-rust-win64 klasörlerine dokunulmadı."

