[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$VenvPath = Join-Path $ProjectRoot '.venv'
$PythonPath = Join-Path $VenvPath 'Scripts\python.exe'
$SourcePath = Join-Path $ProjectRoot 'src\gnirehtet_service.py'
$StandaloneSourcePath = Join-Path $ProjectRoot 'src\standalone_main.py'
$GuiSourcePath = Join-Path $ProjectRoot 'src\gui_main.py'
$ConfigPath = Join-Path $ProjectRoot 'config.json'
$DistPath = Join-Path $ProjectRoot 'dist'
$BuildPath = Join-Path $ProjectRoot 'build'
$SpecPath = Join-Path $ProjectRoot 'GnirehtetUSBService.spec'

if (-not (Get-Command py.exe -ErrorAction SilentlyContinue)) {
    throw 'Python Launcher (py.exe) bulunamadı. Python 3.11 x64 gereklidir.'
}

if (-not (Test-Path -LiteralPath $PythonPath)) {
    Write-Host 'Projeye özel Python 3.11 sanal ortamı oluşturuluyor...'
    & py.exe -3.11 -m venv $VenvPath
    if ($LASTEXITCODE -ne 0) { throw 'Sanal ortam oluşturulamadı.' }
}

& $PythonPath -m pip install --disable-pip-version-check --requirement (Join-Path $ProjectRoot 'requirements.txt')
if ($LASTEXITCODE -ne 0) { throw 'Bağımlılık kurulumu başarısız.' }

Write-Host 'Birim testleri çalıştırılıyor...'
& $PythonPath -m unittest discover -s (Join-Path $ProjectRoot 'tests') -v
if ($LASTEXITCODE -ne 0) { throw 'Birim testleri başarısız.' }

Write-Host 'Yapılandırma doğrulanıyor...'
& $PythonPath $SourcePath validate-config $ConfigPath
if ($LASTEXITCODE -ne 0) { throw 'config.json doğrulanamadı.' }

Write-Host 'Tek dosyalı servis EXE derleniyor...'
& $PythonPath -m PyInstaller `
    --noconfirm `
    --clean `
    --onefile `
    --noupx `
    --name 'GnirehtetUSBService' `
    --hidden-import 'win32timezone' `
    --distpath $DistPath `
    --workpath $BuildPath `
    --specpath $ProjectRoot `
    $SourcePath
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller derlemesi başarısız.' }

$OutputPath = Join-Path $DistPath 'GnirehtetUSBService.exe'
if (-not (Test-Path -LiteralPath $OutputPath)) {
    throw "Beklenen çıktı bulunamadı: $OutputPath"
}

& $OutputPath validate-config $ConfigPath
if ($LASTEXITCODE -ne 0) { throw 'Derlenmiş EXE yapılandırmayı doğrulayamadı.' }

Write-Host 'Gömülü çalışma zamanına sahip standalone EXE derleniyor...'
$GnirehtetRuntime = if ($env:GNIREHTET_RUNTIME) {
    $env:GNIREHTET_RUNTIME
} else {
    Join-Path (Split-Path -Parent $ProjectRoot) 'gnirehtet-rust-win64'
}
$AdbRuntime = if ($env:ANDROID_SDK_ROOT) {
    Join-Path $env:ANDROID_SDK_ROOT 'platform-tools'
} else {
    Join-Path $env:LOCALAPPDATA 'Android\Sdk\platform-tools'
}
$RuntimeFiles = @(
    (Join-Path $GnirehtetRuntime 'gnirehtet.exe'),
    (Join-Path $GnirehtetRuntime 'gnirehtet.apk'),
    (Join-Path $AdbRuntime 'adb.exe'),
    (Join-Path $AdbRuntime 'AdbWinApi.dll'),
    (Join-Path $AdbRuntime 'AdbWinUsbApi.dll')
)
foreach ($RuntimeFile in $RuntimeFiles) {
    if (-not (Test-Path -LiteralPath $RuntimeFile -PathType Leaf)) {
        throw "Standalone çalışma zamanı kaynağı bulunamadı: $RuntimeFile"
    }
}

& $PythonPath -m PyInstaller `
    --noconfirm `
    --clean `
    --onefile `
    --noupx `
    --name 'GnirehtetUSBStandalone' `
    --paths (Join-Path $ProjectRoot 'src') `
    --hidden-import 'win32timezone' `
    --add-binary "$(Join-Path $GnirehtetRuntime 'gnirehtet.exe');runtime" `
    --add-data "$(Join-Path $GnirehtetRuntime 'gnirehtet.apk');runtime" `
    --add-binary "$(Join-Path $AdbRuntime 'adb.exe');runtime" `
    --add-binary "$(Join-Path $AdbRuntime 'AdbWinApi.dll');runtime" `
    --add-binary "$(Join-Path $AdbRuntime 'AdbWinUsbApi.dll');runtime" `
    --distpath $DistPath `
    --workpath (Join-Path $BuildPath 'standalone') `
    --specpath $ProjectRoot `
    $StandaloneSourcePath
if ($LASTEXITCODE -ne 0) { throw 'Standalone PyInstaller derlemesi başarısız.' }

$StandaloneOutputPath = Join-Path $DistPath 'GnirehtetUSBStandalone.exe'
if (-not (Test-Path -LiteralPath $StandaloneOutputPath)) {
    throw "Beklenen standalone çıktı bulunamadı: $StandaloneOutputPath"
}
& $StandaloneOutputPath --check
if ($LASTEXITCODE -ne 0) { throw 'Standalone EXE gömülü çalışma zamanı denetiminden geçemedi.' }

Write-Host 'Cihaz seçicili GUI EXE derleniyor...'
& $PythonPath -m PyInstaller `
    --noconfirm `
    --clean `
    --onefile `
    --windowed `
    --noupx `
    --name 'GnirehtetUSB' `
    --paths (Join-Path $ProjectRoot 'src') `
    --hidden-import 'win32timezone' `
    --add-binary "$(Join-Path $GnirehtetRuntime 'gnirehtet.exe');runtime" `
    --add-data "$(Join-Path $GnirehtetRuntime 'gnirehtet.apk');runtime" `
    --add-binary "$(Join-Path $AdbRuntime 'adb.exe');runtime" `
    --add-binary "$(Join-Path $AdbRuntime 'AdbWinApi.dll');runtime" `
    --add-binary "$(Join-Path $AdbRuntime 'AdbWinUsbApi.dll');runtime" `
    --distpath $DistPath `
    --workpath (Join-Path $BuildPath 'gui') `
    --specpath $ProjectRoot `
    $GuiSourcePath
if ($LASTEXITCODE -ne 0) { throw 'GUI PyInstaller derlemesi başarısız.' }

$GuiOutputPath = Join-Path $DistPath 'GnirehtetUSB.exe'
if (-not (Test-Path -LiteralPath $GuiOutputPath)) {
    throw "Beklenen GUI çıktısı bulunamadı: $GuiOutputPath"
}
& $GuiOutputPath --check
if ($LASTEXITCODE -ne 0) { throw 'GUI EXE gömülü çalışma zamanı denetiminden geçemedi.' }

Get-FileHash -Algorithm SHA256 -LiteralPath $OutputPath | Format-List
Get-FileHash -Algorithm SHA256 -LiteralPath $StandaloneOutputPath | Format-List
Get-FileHash -Algorithm SHA256 -LiteralPath $GuiOutputPath | Format-List
Write-Host "Derleme tamamlandı: $OutputPath"
Write-Host "Standalone derleme tamamlandı: $StandaloneOutputPath"
Write-Host "GUI derleme tamamlandı: $GuiOutputPath"
