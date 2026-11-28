[CmdletBinding()]
param(
    [int]$LogTail = 30
)

$ServiceName = 'GnirehtetUSBService'
$InstallDirectory = 'C:\Program Files\Gnirehtet'
$Service = Get-CimInstance Win32_Service -Filter "Name='$ServiceName'" -ErrorAction SilentlyContinue
if (-not $Service) {
    Write-Host "$ServiceName kurulu değil."
    exit 1
}

$Service | Select-Object Name, DisplayName, State, StartMode, StartName, ProcessId, PathName | Format-List
Get-NetTCPConnection -LocalPort 31416 -ErrorAction SilentlyContinue |
    Select-Object LocalAddress, LocalPort, RemoteAddress, RemotePort, State, OwningProcess |
    Format-Table -AutoSize

$Adb = Join-Path $InstallDirectory 'adb.exe'
if (Test-Path -LiteralPath $Adb) {
    $env:ADB_VENDOR_KEYS = 'C:\ProgramData\Gnirehtet\AdbKeys\adbkey'
    $env:ANDROID_USER_HOME = 'C:\ProgramData\Gnirehtet\AdbKeys'
    & $Adb devices -l
}

$LatestServiceLog = Get-ChildItem -LiteralPath (Join-Path $InstallDirectory 'Logs') -Filter 'service_*.log' -ErrorAction SilentlyContinue |
    Sort-Object LastWriteTime -Descending |
    Select-Object -First 1
if ($LatestServiceLog) {
    Write-Host "Son servis logu: $($LatestServiceLog.FullName)"
    Get-Content -LiteralPath $LatestServiceLog.FullName -Tail $LogTail
}
