# Module Harbor

[MCP istemcisi bağlama](MCP.md)

[English guide](README.md)

Açıkça seçtiğiniz kaynak dosyalarını, testlerini ve lisans metnini doğrulanabilir bir yerel sürümde toplayın. Modülün kaynağını ve beyan edilen bağımlılıklarını kaydedin. Sürümü ayrı bir çalışma alanına kurmadan önce değişiklikleri önizleyin. Hedefteki yerel düzenlemeleri koruyun ve hedef temizken doğrulanmış bir önceki sürüme dönün.

Module Harbor, Python 3.12 ve standart kütüphaneyle çalışır. Bu kaynak `0.1.0-alpha.2` adayıdır. Varsayılan `synthetic` profil örnekler içindir. Yeniden kullanım yetkiniz olan belirli dosyaları ayrı bir alanda kendiniz hazırlamak için `--profile local` seçin. Her iki profil yerel dosya işlemlerini kullanır ve seçtiğiniz kodu ve testleri veri olarak işler.

## Sentetik örneği deneyin

Aşağıdaki komutları bu dizinde PowerShell ile çalıştırın. Örnek yeni bir yerel arşiv ve tüketici alanı oluşturur.

```powershell
$demo = Join-Path (Get-Location) ("reuse-demo-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $demo | Out-Null
$archive = Join-Path $demo "archive"
$target = Join-Path $demo "consumer"

py -3.12 -B reuse_tool.py init archive $archive
py -3.12 -B reuse_tool.py init target $target
$review = py -3.12 -B reuse_tool.py snapshot examples/source $archive --preview | ConvertFrom-Json
$review.inventory | ConvertTo-Json -Depth 5
$saved = py -3.12 -B reuse_tool.py snapshot examples/source $archive --expected-revision $review.revision | ConvertFrom-Json

py -3.12 -B reuse_tool.py install $archive labels $saved.revision $target
py -3.12 -B reuse_tool.py install $archive labels $saved.revision $target --apply
Get-ChildItem -LiteralPath (Join-Path $target "modules/labels") -Recurse
```

İlk kurulum önizlemesinde `action: install` ve `applied: false` görünür. Açık uygulama `modules/labels` dizinine yazar. Kopyalanan örnek testi bu dizinden ayrıca `py -3.12 -B -m unittest discover -s tests` ile çalıştırabilirsiniz.

## Kendi seçtiğiniz dosyaları yerelde kullanın

Ayrı bir çalışma alanında yeni alım, arşiv ve tüketici dizinleri başlatın. Onayladığınız dosyaları kaynak dizinindeki `inbox/` içine koyun ve kaynak kökünde `reuse-module.json` oluşturun. Manifestteki yollar inbox'a göredir. Üst veride nötr kaynak ve bağımlılık tanımlayıcıları kullanın. Özel kodu, kişisel kayıtları, kimlik bilgilerini ve yapılandırmayı inbox dışında tutun. Yerel CLI, arşive yazmak için istenen modül adını ve önizlemedeki SHA-256 sürümünü ister.

Bu örnek, yerel profili projeyle gelen sentetik dosyalarla çalıştırır. Komutları bu dizinde PowerShell ile çalıştırın.

```powershell
$work = Join-Path (Get-Location) ("harbor-local-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $work | Out-Null
$source = Join-Path $work "intake"
$archive = Join-Path $work "archive"
$target = Join-Path $work "consumer"
py -3.12 -B reuse_tool.py init source $source --profile local
py -3.12 -B reuse_tool.py init archive $archive --profile local
py -3.12 -B reuse_tool.py init target $target --profile local

$inbox = Join-Path $source "inbox"
New-Item -ItemType Directory -Path (Join-Path $inbox "src"), (Join-Path $inbox "tests") | Out-Null
Copy-Item -LiteralPath "examples/source/reuse-module.json" -Destination $source
Copy-Item -LiteralPath "examples/source/src/labels.py" -Destination (Join-Path $inbox "src/labels.py")
Copy-Item -LiteralPath "examples/source/tests/test_labels.py" -Destination (Join-Path $inbox "tests/test_labels.py")
Copy-Item -LiteralPath "examples/source/LICENSE.txt" -Destination $inbox

$first = py -3.12 -B reuse_tool.py snapshot $source $archive --profile local --module labels --preview | ConvertFrom-Json
py -3.12 -B reuse_tool.py snapshot $source $archive --profile local --module labels --expected-revision $first.revision
py -3.12 -B reuse_tool.py install $archive labels $first.revision $target --profile local
py -3.12 -B reuse_tool.py install $archive labels $first.revision $target --profile local --apply --expected-current empty

Add-Content -LiteralPath (Join-Path $inbox "src/labels.py") -Value "# A reviewed example change." -Encoding utf8
$second = py -3.12 -B reuse_tool.py snapshot $source $archive --profile local --module labels --preview | ConvertFrom-Json
py -3.12 -B reuse_tool.py snapshot $source $archive --profile local --module labels --expected-revision $second.revision
py -3.12 -B reuse_tool.py diff $archive labels $first.revision $second.revision --profile local
$update = py -3.12 -B reuse_tool.py install $archive labels $second.revision $target --profile local | ConvertFrom-Json
py -3.12 -B reuse_tool.py install $archive labels $second.revision $target --profile local --apply --expected-current $update.current_revision

$rollback = py -3.12 -B reuse_tool.py install $archive labels $first.revision $target --profile local | ConvertFrom-Json
py -3.12 -B reuse_tool.py install $archive labels $first.revision $target --profile local --apply --expected-current $rollback.current_revision
```

Her yazma komutundan önce ilgili önizlemeyi inceleyin. Hedef dosyalar `consumer/modules/labels` altında kalır. İlk kurulum önizlemesinde `current_revision: null` görünür. Uygulamada bu durum için `empty` kullanılır. Güncelleme veya geri dönüş için o önizlemenin bildirdiği mevcut sürümü kullanın.

## Kayıtlı modül veya sürümü bulun

Daha sonra `diff` veya `install` komutunda kullanacağınız tam sürüm kimliklerini yerel örneğin arşivinden bulun. İlk komut bütün arşivlenmiş modülleri gösterir. İkincisi `labels` modülünü seçer.

```powershell
py -3.12 -B reuse_tool.py list $archive --profile local
py -3.12 -B reuse_tool.py list $archive labels --profile local
```

Katalog `modules` içinde `module` adlarını ve `revisions` dizilerini döndürür. Adlar ve sürüm kimlikleri sözlük sırasındadır. SHA-256 kimlikleri içeriği gösterir ve kayıt zamanıyla sıralanmaz. Komut arşiv indeksini okur, hash’ini ve dizin yapısını doğrular. `diff` veya `install` ayrıca arşivdeki dosya içeriklerini doğrular. Arşivin mevcut profilini kullanın.

## Komutlar

| Komut | Davranış |
| --- | --- |
| `init {source,target,archive} ROOT [--profile local]` | Rol işaretiyle yeni dizin açar. Üst dizin önceden var olmalıdır. Yerel kaynakta boş bir `inbox/` oluşturur. |
| `snapshot SOURCE ARCHIVE --preview` | Manifesti, hesaplanan sürümü ve SHA-256 envanterini gösterir. Dizin veya dosya oluşturmaz. |
| `snapshot SOURCE ARCHIVE [--expected-revision REVISION]` | Sürümü bir kez kaydeder. Beklenen sürüm verildiğinde önizleme sonrası kaynak değişmişse arşive yazmadan durur. |
| `list ARCHIVE [MODULE]` | Arşiv indeksindeki modül sürümlerini yerelde listeler. İsteğe bağlı tam modül adı sonucu daraltır. |
| `diff ARCHIVE MODULE FROM TO` | İki sürümü doğrular. Eklenen, kaldırılan ve değişen yolları önceki ve yeni hash’ler ve üst veriyle gösterir. |
| `install ARCHIVE MODULE REVISION TARGET [--apply]` | Varsayılan işlem önizlemedir. `--apply` yalnız temiz hedefte seçilen arşiv sürümünü kurar. |

Komutlara `--profile local` ekleyebilirsiniz. İşlemde kullanılan tüm köklerin profili aynı olmalıdır. Yerel arşiv önizlemesi ve kaydı `--module MODULE` ister. Yerel arşive yazmak ayrıca `--expected-revision SHA256` gerektirir. Yerel kurulumda `--apply` ile birlikte `--expected-current SHA256|empty` kullanılır.

Başarılı komut stdout'a tek JSON nesnesi yazar. Reddedilen işlem 2 çıkış kodu verir ve nedeni stderr'e yazar. Sürüm kimliği, kanonik manifestin ve dosya envanterinin SHA-256 özetidir. Manifestte yalnız dosya veya bağımlılık sırasını değiştirirseniz aynı sürüm kimliği korunur. Aynı içerik tekrar arşivlendiğinde mevcut sürüm kullanılır. Hedefteki mevcut sürüm yeniden seçildiğinde dosyalara yazılmaz.

## Manifest ve hedefin sahipliği

Her kökte `schema: 1` ve ilgili `role` değerlerini içeren `reuse-project.json` işareti bulunur. Sentetik kökler `synthetic: true`, yerel kökler `profile: "local"` taşır. Kaynakta ayrıca `reuse-module.json` yer alır. Birlikte verilen örnek manifest tam şemayı gösterir. Modül ve kaynak tanımlayıcılarını, beyan edilen lisansı, bağımlılıkları ve taşınabilir göreli dosya yollarını yazın. Her bağımlılık `name`, `version`, `source` ve `license` alanlarını içerir. Manifestte `module`, `test` ve `license` rollerinin her biri için en az bir dosya bulunur. Destek dosyaları için `support` rolünü kullanın.

Kurulum `TARGET/modules/MODULE` dizinini yönetir. Kurulum kaydı o anda kurulu olan arşiv sürümünü gösterir. Bu arşivi erişilebilir tutun. Güncelleme veya geri dönüş yazılmadan önce kayıt, her kurulu dosyanın hash’i ve bütün dosya ve dizin kümesi kontrol edilir. Eksik, düzenlenmiş veya eklenmiş dosya tüm işlemi durdurur. Kurulum kaydı olmayan mevcut modül dizini de reddedilir. Temiz hedefi önceki bir sürüme döndürmek için eski sürüm kimliğiyle `install` önizlemesini çalıştırıp uygulayın.

## Yerel güvenlik ve sınırlar

- Ayrı ve açıkça başlatılmış dizinler kullanın. Yerel alım işlemi manifesti ve inbox içinde seçilmiş dosyaları okur. Kaynak dosyaları, testleri ve lisans metnini geliştirici seçip inceler. Seçimin eksiksizliği ve yeniden kullanım yetkisi de geliştiricinin sorumluluğundadır. Rol işaretleri çalışma alanı beyanıdır.
- Kökler aynı veya iç içe olamaz. Sembolik bağlantılar, junction dahil Windows reparse point’leri, hardlink’ler, dizin dışına çıkma, manifestte mutlak yollar, taşınabilir ad çakışmaları, noktayla başlayan dosyalar ve yaygın hassas yapılandırma veya kimlik bilgisi yolları reddedilir. Seçili metinde özel anahtar başlığı da reddedilir. Kullanmadan önce manifesti ve seçili içeriği hassas veri açısından gözden geçirin.
- CLI modül başına 512 seçili UTF-8 metin dosyası, dosya başına 8 MiB ve toplam 32 MiB kabul eder. Manifest ve yazılacak arşiv indeksinin her biri en fazla 1 MiB olabilir. Yerel profil yaygın kişisel veri yollarını, metin dışı kontrol baytlarını, tanınabilir kimlik bilgilerini ve e-posta adresi veya sabit telefon değeri gibi yaygın kişisel tanımlayıcıları ayrıca reddeder. Bu denetim sınırlıdır. Seçilen metni ve tanımlayıcıları kendiniz inceleyin. Arşivleri içeriğe uygun dosya erişim izinleri olan bir dizinde saklayın. Dosya baytları ve göreli yollar korunur. Yeni dosyalar varsayılan izinlerle oluşturulur.
- Komut çalışırken diğer programların sentetik alanları düzenlemesini durdurun. Yazma, kökteki bir işlem dizininde hazırlanır. Hedef değiştirilirken tüm yeni dizin hazırlanır ve iki yeniden adlandırma arasında modül yolu kısa süreyle erişilemeyebilir. İşletim sistemi hatası, ani kesinti veya güç kaybı elle kurtarma gerektirebilir.
- Yarım kalan işlemde önce ilgili kökü kullanan tüm reuse-tool süreçlerinin durduğunu doğrulayın. `.reuse-transaction` dizinini koruyun. Hedef modül dizini yoksa ve `.reuse-transaction/previous` varsa bütün durumdaki önceki dizini beklenen modül yoluna geri alın. Hedef modül zaten varsa onu ve kesintide kalan kopyayı ayrı ayrı koruyun. Kalan işlem dizinini ayrı bir sentetik kurtarma alanına taşıdıktan sonra yeni önizleme alın. Yarım kalan arşivlemede işlem dizinini ayrı saklayıp mevcut arşiv için yeniden önizleme alın.
- SHA-256 seçilen sürümle tutarlılığı denetler. Prototip operatör denetimindeki yerel dizinleri varsayar. Kaynak güvenilirliğini, lisans geçerliliğini, eşzamanlı kötü niyetli yerel değişikliklere karşı korumayı veya fiziksel depolama dayanıklılığını kanıtlamaz. İkili arşiv, bağımlılık kurulumu, otomatik proje entegrasyonu ve otomatik birleştirme prototip kapsamı dışındadır.

Yerel çekirdek testlerini `py -3.12 -B -m unittest -v test_reuse_tool` ile çalıştırın.

## Ücretli tamamlayıcı

[Module Review](https://tools.webboss.com.tr/tr/tools/module-review) bu projeden ayrı, ücretli bir üründür. İki kilit dosyasını karşılaştır. Yeni paketi, kurulum betiğini, lisans değişimini, sürüm düşüşünü ve değişen kaynağı gör; incelemeyi PR’a ekle. Satış henüz açılmadı. Bu depo ücretsiz ve MIT lisanslı kalır.
