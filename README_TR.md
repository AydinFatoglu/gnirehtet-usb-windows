# Gnirehtet USB Internet Windows Servisi

Bu proje, Gnirehtet 2.5.1 Rust sürümünü tek bir Android cihaz için yöneten gerçek bir Windows servisidir. Servis kullanıcı oturumu açılmadan LocalSystem hesabıyla başlayabilir; ADB cihazını, relay sürecini ve Android istemci bağlantısını ayrı ayrı izler.

## Mimari kararı

Servis `gnirehtet run` veya `autorun` kullanmaz. Bunun yerine şu ayrık komutları yönetir:

- `gnirehtet relay -p 31416`: Servisin sahip olduğu tek uzun ömürlü alt süreçtir.
- `gnirehtet tunnel <serial> -p 31416`: USB yeniden takıldığında yalnızca hedef cihazın ADB reverse tünelini yeniler.
- `gnirehtet start <serial> -p 31416`: Yalnızca yapılandırılmış hedef cihazın Android istemcisini başlatır.
- `gnirehtet stop <serial>`: Servis kontrollü durdurulurken, servis tarafından sahiplenilmiş istemciyi kapatır.

Bu seçim `autostart/autorun` komutlarının diğer ADB cihazlarına dokunması riskini ortadan kaldırır. Relay sürecinin çalışması, 31416 portunun ilgili PID tarafından dinlenmesi ve Android istemcisinin relay'e kurduğu `ESTABLISHED` TCP bağlantısı farklı durumlar olarak takip edilir.

Gnirehtet'in resmi dokümantasyonu, USB yeniden takılmasından sonra `tunnel` komutunun bağlantıyı geri getirmek için tasarlandığını belirtir: <https://github.com/Genymobile/gnirehtet#run>

## Güvenlik sınırları

Servis:

- Windows ICS, RNDIS, ağ adaptörleri, USB sürücüleri veya Firewall ayarlarını değiştirmez.
- Android USB fonksiyonlarını, ROM'u, kernel'i, MTP/AOA yapılandırmasını değiştirmez.
- spacedesk servisine veya sürecine dokunmaz.
- Global ADB sunucusuna `kill-server` göndermez.
- Başka seri numaralı ADB cihazlarında komut çalıştırmaz.
- 31416 portu başka bir PID tarafından dinleniyorsa o süreci sonlandırmaz; hatayı loglar ve kontrollü biçimde yeniden dener.
- Yalnızca kendi başlattığı relay sürecini bir Windows Job Object içinde tutar. Servis çökerse bu süreç işletim sistemi tarafından sonlandırılır.
- Android veya Windows güvenlik/onay mekanizmalarını devre dışı bırakmaz.

## LocalSystem ve ADB yetkilendirmesi

ADB anahtarları kullanıcı profilindedir; LocalSystem aynı profile sahip değildir. Ayrıca ADB server 5037 portunda makine çapında tek süreç gibi davranır: kullanıcı oturumundaki server çalışıyorsa servis ona bağlanabilir, fakat Windows açılışında ilk ADB server'ı LocalSystem başlatırsa LocalSystem'ın kullanabildiği yetkili bir anahtar gerekir.

Kurulum iki mod sunar:

- `ImportCurrentUser` (varsayılan): Cihazın zaten yetkilendirdiği mevcut `adbkey` ve `adbkey.pub`, `C:\ProgramData\Gnirehtet\AdbKeys` altına kopyalanır. ACL yalnızca LocalSystem ve yerel Administrators grubuna erişim verir. Servis `ADB_VENDOR_KEYS` değişkenini doğrudan özel anahtar dosyasına, `ANDROID_USER_HOME` değişkenini de bu korumalı klasöre yönlendirir. Bu, ADB güvenliğini kapatmaz; mevcut anahtar yetkisini servis hesabına kontrollü biçimde taşır.
- `Dedicated`: Servis için ayrı anahtar üretir. Android cihaz bu anahtarı bir defa fiziksel olarak onaylayana kadar durum `unauthorized` kalır. Çalışan global ADB server hiçbir zaman zorla kapatılmadığından bu onay daha sonraki bir açılışta gerekebilir.

Özel anahtar kopyalama güvenlik açısından önemli bir işlemdir. Kurulumu çalıştırmadan önce hangi modu kullanacağınızı bilinçli olarak seçin.

## Proje dosyaları

- `src\gnirehtet_service.py`: pywin32 tabanlı servis ve supervisor.
- `src\standalone_main.py`: Aynı supervisor'ı SCM olmadan ön planda çalıştıran tek-dosya sürümü.
- `src\gui_main.py`: Otomatik cihaz tarama, dropdown seçimi, durum kartları ve canlı log içeren masaüstü GUI.
- `config.json`: Kurulum dizinlerini ve çalışma parametrelerini içeren mutlak yol yapılandırması.
- `build.ps1`: Projeye özel `.venv` oluşturur, testleri çalıştırır ve tek dosyalı EXE üretir.
- `install_service.ps1`: Yönetici denetimi, güvenli ADB anahtar hazırlığı, dosya kopyalama, Automatic/LocalSystem servis kaydı ve recovery ayarları.
- `uninstall_service.ps1`: Yalnızca servis kaydını, kurulum kopyalarını ve isteğe bağlı servis ADB anahtarını kaldırır.
- `start_service.ps1`, `stop_service.ps1`, `status_service.ps1`: Servis yönetimi ve durum/log görüntüleme.
- `tests\test_service_logic.py`: ADB cihaz çıktısı ve log saklama mantığı birim testleri.
- `standalone_config.example.json`: İsteğe bağlı standalone ayar dosyası örneği.

## Derleme

Normal bir PowerShell penceresinde:

```powershell
Set-Location '<repo-klasoru>'
# Servis + konsol standalone + GUI (üçünü birden)
.\build.ps1

# Yalnızca GUI; diğer sürümler çalışırken de kullanılabilir
.\build_gui.ps1
```

Betik mevcut global Python paketlerini değiştirmez. `.venv` altında Python 3.11 ortamı oluşturur ve şu çıktıyı üretir:

```text
<repo-klasoru>\dist\GnirehtetUSBService.exe
<repo-klasoru>\dist\GnirehtetUSBStandalone.exe
<repo-klasoru>\dist\GnirehtetUSB.exe
```

Servis EXE'si argümansız olarak normal bir PowerShell penceresinden çalıştırılmaz. Argümansız giriş noktası yalnızca Windows Service Control Manager içindir. SCM dışında çalıştırılırsa açıklayıcı bir kullanım mesajı ve Windows'un beklenen `1063` durumu döner. Bağımsız doğrulama için:

```powershell
.\dist\GnirehtetUSBService.exe validate-config .\config.json
```

## Servisten bağımsız standalone EXE

`GnirehtetUSBStandalone.exe` şu bileşenleri kendi içinde taşır:

- Python çalışma zamanı ve pywin32
- `gnirehtet.exe` ve `gnirehtet.apk`
- `adb.exe`, `AdbWinApi.dll` ve `AdbWinUsbApi.dll`

Python kurulumu, Windows servis kaydı, `C:\Program Files\Gnirehtet` veya masaüstündeki kaynak klasörler olmadan çalışır. PyInstaller gömülü dosyaları yalnızca süreç yaşarken güvenli geçici dizine açar.

Çalıştırmak için:

```powershell
Set-Location '<repo-klasoru>\dist'
.\GnirehtetUSBStandalone.exe
```

Konsol açık kaldığı sürece relay ve hedef Android istemci izlenir. Kontrollü kapatma için `Ctrl+C` kullanılmalıdır. Standalone süreç kapandığında relay de kapanacağı için internet bağlantısı kesilir; kalıcı ve açılışta otomatik çalışma için servis sürümü kullanılmalıdır.

Standalone log ve sahiplik durumu kullanıcı profilinde tutulur:

```text
%LOCALAPPDATA%\GnirehtetStandalone\Logs\
%LOCALAPPDATA%\GnirehtetStandalone\state.json
```

Gömülü çalışma zamanını bağlantı başlatmadan doğrulamak için:

```powershell
.\GnirehtetUSBStandalone.exe --check
```

Seri numarası veya zamanlama değerleri değiştirilecekse `standalone_config.example.json`, EXE'nin yanında `standalone_config.json` adıyla kopyalanıp düzenlenebilir. Bu dosya zorunlu değildir.

Standalone ve servis aynı anda çalıştırılmamalıdır. Global mutex ve 31416 port sahipliği ikinci örneğin yabancı süreci sonlandırmasını engeller.

## GUI sürümü

`GnirehtetUSB.exe`, standalone çalışma zamanının pencereli sürümüdür ve ayrıca şunları sunar:

- USB üzerinden bağlı ADB cihazlarını otomatik tarama
- Birden fazla cihaz için seri numarası/model içeren dropdown seçimi
- `device`, `unauthorized` ve `offline` durumlarının görünür gösterimi
- Tek hazır cihaz için isteğe bağlı otomatik bağlanma
- Bağlantıyı başlatma ve kontrollü durdurma düğmeleri
- ADB, relay, Android istemcisi ve relay PID durum kartları
- Arayüz içinde canlı servis/Gnirehtet logu
- Kullanıcı log klasörünü açma düğmesi

Doğrudan çift tıklanabilir veya PowerShell'den açılabilir:

```powershell
.\dist\GnirehtetUSB.exe
```

GUI arka planda ayrı thread'ler kullandığı için ADB cihaz taraması veya yeniden bağlanma sırasında pencere donmaz. Pencere bağlantı çalışırken kapatılırsa kontrollü durdurma onayı gösterilir.

## Kurulum

Kurulumdan önce aşağıdaki koşullar sağlanmalıdır:

- Çalışan kullanıcı Gnirehtet süreci olmamalıdır.
- 31416 portu boş olmalıdır.
- Mevcut manuel Gnirehtet bağlantısı kapatılmış olmalıdır.
- ADB anahtarının kopyalanması veya ayrı anahtar onayı bilinçli olarak seçilmelidir.

Yönetici PowerShell penceresinde, mevcut yetkili kullanıcı anahtarını kullanarak servisi kaydetmek fakat henüz başlatmamak için:

```powershell
Set-Location '<repo-klasoru>'
.\install_service.ps1 -AdbKeyMode ImportCurrentUser
```

Ayrı anahtar üretmek için:

```powershell
.\install_service.ps1 -AdbKeyMode Dedicated
```

Kurulumun sonunda aşağıdaki yapı oluşur:

```text
C:\Program Files\Gnirehtet\
    GnirehtetUSBService.exe
    gnirehtet.exe
    gnirehtet.apk
    adb.exe
    AdbWinApi.dll
    AdbWinUsbApi.dll
    config.json
    Logs\
```

Servis adı `GnirehtetUSBService`, görünür adı `Gnirehtet USB Internet Service`, hesabı `LocalSystem`, başlangıç türü `Automatic` olur. Recovery ayarları ilk üç arızada sırasıyla 5, 10 ve 30 saniye sonra servisi yeniden başlatır; hata sayacı 24 saatte sıfırlanır.

Servisi başlatmak için:

```powershell
.\start_service.ps1
```

Durumu ve son logları görmek için:

```powershell
.\status_service.ps1
```

## Loglar ve yeniden deneme davranışı

Günlük dosyalar:

```text
C:\Program Files\Gnirehtet\Logs\service_YYYY-MM-DD.log
C:\Program Files\Gnirehtet\Logs\gnirehtet_YYYY-MM-DD.log
```

Her günlük dosya 10 MiB ile sınırlandırılır; taşan dosyalar aynı gün için numaralı yedeklere döner. Yedi günlük saklama uygulanır. Durumlar yalnızca değiştiğinde ve varsayılan olarak her 12 döngüde bir (60 saniye) heartbeat olarak yazılır.

Servis 5 saniyelik aralıklarla kontrol yapar. İstemci bağlantısı 10 saniye boyunca yoksa en az 15 saniye aralıklı `tunnel` ve `start` denemeleri yapılır. Komutlar 15 saniyelik timeout kullanır. APK her döngüde yüklenmez; bağlantı başına bir kez varlığı kontrol edilir ve yalnızca eksikse tek kurulum denemesi yapılır.

## Kontrollü durdurma ve kaldırma

```powershell
.\stop_service.ps1
.\uninstall_service.ps1
```

Kaldırma varsayılan olarak `C:\Program Files\Gnirehtet` içindeki kurulum kopyalarını/logları ve `C:\ProgramData\Gnirehtet` içindeki servis anahtarı/durum dosyasını siler. Kaynak `ServiceProject` ve `gnirehtet-rust-win64` klasörleri korunur. Kurulu dosyaları veya ADB anahtarlarını korumak için sırasıyla `-KeepInstalledFiles` ve `-KeepAdbKeys` kullanılabilir.

## Test planı

Fiziksel müdahale veya yeniden başlatma gerektiren maddeler kullanıcı onayı olmadan yürütülmemelidir.

1. `build.ps1` ile birim testleri, config doğrulaması ve EXE smoke testi.
2. Yönetici onayından sonra servis kurulumu ve SCM yapılandırmasının doğrulanması.
3. LocalSystem logunda hedef cihazın `device` görülmesi.
4. Relay PID/dinleme durumu ve Android istemci `ESTABLISHED` bağlantısının doğrulanması.
5. Wi-Fi kapalı Android cihazda gerçek HTTPS isteği.
6. Yalnızca servisin relay PID'sini sonlandırıp otomatik yeniden başlatmayı doğrulama.
7. Kullanıcı fiziksel onayıyla USB çıkarma/takma testi.
8. Kullanıcı fiziksel onayıyla Android yeniden başlatma testi.
9. Kullanıcı onayıyla Windows oturum kapatma testi.
10. Kullanıcı onayıyla Windows yeniden başlatma ve Automatic başlangıç testi.
11. spacedesk görüntü/dokunma ile HTTPS erişimini eş zamanlı doğrulama.
12. Kontrollü servis durdurma ve kaldırma testi.

Gerçekleştirilmeyen hiçbir madde başarılı kabul edilmemelidir.
