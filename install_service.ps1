[CmdletBinding()]
param(
    [ValidateSet('ImportCurrentUser', 'Dedicated')]
    [string]$AdbKeyMode = 'ImportCurrentUser',
    [switch]$StartService
)

$ErrorActionPreference = 'Stop'
$ServiceName = 'GnirehtetUSBService'
$InstallDirectory = 'C:\Program Files\Gnirehtet'
$ProgramDataDirectory = 'C:\ProgramData\Gnirehtet'
$KeyDirectory = Join-Path $ProgramDataDirectory 'AdbKeys'
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$GnirehtetSource = if ($env:GNIREHTET_RUNTIME) {
    $env:GNIREHTET_RUNTIME
} else {
    Join-Path (Split-Path -Parent $ProjectRoot) 'gnirehtet-rust-win64'
}
$AdbSource = if ($env:ANDROID_SDK_ROOT) {
    Join-Path $env:ANDROID_SDK_ROOT 'platform-tools'
} else {
    Join-Path $env:LOCALAPPDATA 'Android\Sdk\platform-tools'
}
$ServiceExeSource = Join-Path $ProjectRoot 'dist\GnirehtetUSBService.exe'
$ServiceExeTarget = Join-Path $InstallDirectory 'GnirehtetUSBService.exe'

function Test-Administrator {
    $Identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $Principal = [Security.Principal.WindowsPrincipal]::new($Identity)
    return $Principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Assert-ExactDirectory([string]$Path, [string]$Expected) {
    $ResolvedParent = (Resolve-Path -LiteralPath (Split-Path -Parent $Path)).Path
    $ResolvedCandidate = Join-Path $ResolvedParent (Split-Path -Leaf $Path)
    if (-not $ResolvedCandidate.Equals($Expected, [StringComparison]::OrdinalIgnoreCase)) {
        throw "Güvenlik denetimi başarısız. Beklenmeyen hedef: $ResolvedCandidate"
    }
}

function Protect-KeyDirectory([string]$Path) {
    $SystemSid = [Security.Principal.SecurityIdentifier]::new('S-1-5-18')
    $AdminsSid = [Security.Principal.SecurityIdentifier]::new('S-1-5-32-544')
    $Inheritance = [Security.AccessControl.InheritanceFlags]'ContainerInherit, ObjectInherit'
    $Propagation = [Security.AccessControl.PropagationFlags]::None
    $Allow = [Security.AccessControl.AccessControlType]::Allow
    $Acl = [Security.AccessControl.DirectorySecurity]::new()
    $Acl.SetAccessRuleProtection($true, $false)
    $Acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($SystemSid, 'FullControl', $Inheritance, $Propagation, $Allow))
    $Acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($AdminsSid, 'FullControl', $Inheritance, $Propagation, $Allow))
    Set-Acl -LiteralPath $Path -AclObject $Acl
}

if (-not (Test-Administrator)) {
    throw 'Bu kurulum betiği yönetici PowerShell penceresinde çalıştırılmalıdır.'
}

if (Get-Service -Name $ServiceName -ErrorAction SilentlyContinue) {
    throw "$ServiceName zaten kurulu. Önce uninstall_service.ps1 çalıştırın."
}

$RequiredSources = @(
    $ServiceExeSource,
    (Join-Path $ProjectRoot 'config.json'),
    (Join-Path $GnirehtetSource 'gnirehtet.exe'),
    (Join-Path $GnirehtetSource 'gnirehtet.apk'),
    (Join-Path $AdbSource 'adb.exe'),
    (Join-Path $AdbSource 'AdbWinApi.dll'),
    (Join-Path $AdbSource 'AdbWinUsbApi.dll')
)
foreach ($Source in $RequiredSources) {
    if (-not (Test-Path -LiteralPath $Source -PathType Leaf)) {
        throw "Gerekli kaynak bulunamadı: $Source"
    }
}

$PortOwner = Get-NetTCPConnection -State Listen -LocalPort 31416 -ErrorAction SilentlyContinue
if ($PortOwner) {
    throw "31416 portu PID $($PortOwner.OwningProcess -join ', ') tarafından kullanılıyor. Hiçbir işlem sonlandırılmadı."
}

$ExistingGnirehtet = Get-CimInstance Win32_Process -Filter "Name='gnirehtet.exe'" -ErrorAction SilentlyContinue
if ($ExistingGnirehtet) {
    throw "Çalışan gnirehtet.exe bulundu (PID: $($ExistingGnirehtet.ProcessId -join ', ')). Kurulum hiçbir işlemi sonlandırmadı."
}

New-Item -ItemType Directory -Force -Path $InstallDirectory, (Join-Path $InstallDirectory 'Logs'), $ProgramDataDirectory, $KeyDirectory | Out-Null
Assert-ExactDirectory -Path $InstallDirectory -Expected 'C:\Program Files\Gnirehtet'
Protect-KeyDirectory -Path $KeyDirectory

if ($AdbKeyMode -eq 'ImportCurrentUser') {
    $UserKey = Join-Path $env:USERPROFILE '.android\adbkey'
    $UserPublicKey = "$UserKey.pub"
    if (-not (Test-Path -LiteralPath $UserKey -PathType Leaf) -or -not (Test-Path -LiteralPath $UserPublicKey -PathType Leaf)) {
        throw "Mevcut kullanıcı ADB anahtarı bulunamadı: $UserKey"
    }
    Copy-Item -LiteralPath $UserKey -Destination (Join-Path $KeyDirectory 'adbkey') -Force
    Copy-Item -LiteralPath $UserPublicKey -Destination (Join-Path $KeyDirectory 'adbkey.pub') -Force
    Protect-KeyDirectory -Path $KeyDirectory
    Write-Warning 'Mevcut yetkili ADB özel anahtarı, yalnızca LocalSystem ve Administrators erişebilecek şekilde kopyalandı.'
} else {
    $DedicatedKey = Join-Path $KeyDirectory 'adbkey'
    if (-not (Test-Path -LiteralPath $DedicatedKey -PathType Leaf)) {
        & (Join-Path $AdbSource 'adb.exe') keygen $DedicatedKey
        if ($LASTEXITCODE -ne 0) { throw 'Özel LocalSystem ADB anahtarı üretilemedi.' }
    } else {
        Write-Host 'Mevcut özel LocalSystem ADB anahtarı yeniden kullanılacak.'
    }
    Protect-KeyDirectory -Path $KeyDirectory
    Write-Warning 'Ayrı ADB anahtarı üretildi. Cihaz bu anahtarı bir kez onaylayana kadar servis unauthorized görecektir.'
}

Copy-Item -LiteralPath $ServiceExeSource -Destination $ServiceExeTarget -Force
Copy-Item -LiteralPath (Join-Path $ProjectRoot 'config.json') -Destination (Join-Path $InstallDirectory 'config.json') -Force
Copy-Item -LiteralPath (Join-Path $GnirehtetSource 'gnirehtet.exe') -Destination (Join-Path $InstallDirectory 'gnirehtet.exe') -Force
Copy-Item -LiteralPath (Join-Path $GnirehtetSource 'gnirehtet.apk') -Destination (Join-Path $InstallDirectory 'gnirehtet.apk') -Force
Copy-Item -LiteralPath (Join-Path $AdbSource 'adb.exe') -Destination (Join-Path $InstallDirectory 'adb.exe') -Force
Copy-Item -LiteralPath (Join-Path $AdbSource 'AdbWinApi.dll') -Destination (Join-Path $InstallDirectory 'AdbWinApi.dll') -Force
Copy-Item -LiteralPath (Join-Path $AdbSource 'AdbWinUsbApi.dll') -Destination (Join-Path $InstallDirectory 'AdbWinUsbApi.dll') -Force

& $ServiceExeTarget validate-config (Join-Path $InstallDirectory 'config.json')
if ($LASTEXITCODE -ne 0) { throw 'Kurulu config.json doğrulanamadı; servis kaydedilmedi.' }

$BinPathArgument = 'binPath= "{0}"' -f $ServiceExeTarget
& sc.exe create $ServiceName $BinPathArgument 'start= auto' 'obj= LocalSystem' 'DisplayName= Gnirehtet USB Internet Service'
if ($LASTEXITCODE -ne 0) { throw 'Windows servisi oluşturulamadı.' }

& sc.exe description $ServiceName 'Maintains Gnirehtet reverse USB tethering for the configured Android device.' | Out-Null
& sc.exe failure $ServiceName 'reset= 86400' 'actions= restart/5000/restart/10000/restart/30000' | Out-Null
& sc.exe failureflag $ServiceName 1 | Out-Null

$Installed = Get-CimInstance Win32_Service -Filter "Name='$ServiceName'"
if ($Installed.StartName -ne 'LocalSystem' -or $Installed.StartMode -ne 'Auto') {
    throw 'Servis hesabı veya başlangıç türü beklenen değerle eşleşmiyor.'
}

if ($StartService) {
    Start-Service -Name $ServiceName
    (Get-Service -Name $ServiceName).WaitForStatus('Running', [TimeSpan]::FromSeconds(30))
}

Write-Host "Kurulum tamamlandı. Service=$ServiceName StartMode=$($Installed.StartMode) Account=$($Installed.StartName)"
if (-not $StartService) {
    Write-Host 'Servis henüz başlatılmadı. Onaylı test için start_service.ps1 kullanın.'
}
