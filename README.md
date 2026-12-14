# WP Bot: WhatsApp Doğum Günü Botu

Doğum günü olan kişiye, o takvim günü boyunca (00:00-23:59, Europe/Istanbul) WhatsApp mesajı atar.
Kişiler ve gönderim kayıtları `birthdays.db` (sqlite3) veritabanında tutulur. Aynı kişiye yılda bir kez gider.
Bot o gün geç açılırsa, aynı gün içinde gönderir.
Kod Windows ve Linux'ta aynen çalışır. Yalnızca kurulum/çalıştırma adımları farklıdır.

## contacts.csv (kişi listesi + kişiye özel mesaj)

```
name,phone,birthday,message
Ahmet,905551112233,15-03,
Ayşe,905554445566,05-11,"Canım {name}, iyi ki doğdun! Seni çok seviyorum 🎂❤️"
```

- `birthday`: `GG-AA` (veya `GG-AA-YYYY`). `phone`: ülke koduyla, `+` olmadan.
- `message` (isteğe bağlı): O kişiye özel mesaj. `{name}` yerine isim gelir. **Boş bırakılırsa** [mesajlar.txt](mesajlar.txt) içindeki hazır mesajlardan biri rastgele seçilir.
  Mesajda virgül varsa tamamını çift tırnak içine al. Başka `{...}` yer tutucusu kullanma.
- Excel'de düzenleyebilirsin. Türkçe Excel'in `;` ayracını da tanır. Kaydederken "CSV UTF-8" seç.
- Dosyayı düzenledikten sonra veritabanına aktar: `run.bat --import-csv`. Bot çalışırken de yapılabilir.
  Aktarma listeyi eşitler: CSV'de olmayan kişi pasif olur ve ona mesaj gitmez.
- Dosyada tek bir hata varsa aktarma **tümden reddedilir** ve veritabanındaki eski liste aynen kalır.
- Örnek için [contacts.example.csv](contacts.example.csv).

## mesajlar.txt (hazır mesajlar)

Kişiye özel mesajı olmayanlara bu dosyadaki mesajlardan biri rastgele gider. Not Defteri ile açılıp düzenlenir.

- Her satır bir mesajdır. `{name}` yerine kişinin adı gelir; başka `{...}` yer tutucusu kullanılmaz.
- Boş satırlar ve `#` ile başlayan açıklama satırları dikkate alınmaz. Dosya UTF-8 olarak kaydedilir.
- Değişiklik hemen geçerli olur, botu yeniden başlatmak gerekmez. Kontrol için: `run.bat --dry-run --as-of "2026-03-15 10:00"`.
- Dosya boşsa ya da hatalı yer tutucu varsa bot başlamaz ve hatalı satırın numarasını söyler.

## Veritabanı (birthdays.db)

| Tablo        | İçerik                                                                                      |
| ------------ | ------------------------------------------------------------------------------------------- |
| `contacts`   | İsim, telefon (benzersiz), gün, ay, özel mesaj, aktif/pasif                                  |
| `deliveries` | Telefon + yıl başına tek kayıt: deneme sayısı, son deneme, gönderim zamanı                   |

- Telefon, gün ve ay için `CHECK` kısıtları vardır; hatalı veri tabloya girmez.
- `(telefon, yıl)` birincil anahtardır: aynı kişiye aynı yıl ikinci kayıt açılamaz. Gönderilmiş kayıt değiştirilmez.

```bat
run.bat --import-csv          :: contacts.csv'yi veritabanına aktar
run.bat --list                :: aktif kişiler
run.bat --history 2026        :: o yılın gönderim ve deneme kayıtları
```

### Eski sürümden geçiş (sent.json)

Eski sürüm gönderim kayıtlarını `sent.json` dosyasında tutuyordu. Bu dosya klasörde durduğu sürece bot **başlamaz**.
Bir kez şunu çalıştır:

```bat
run.bat --import-csv
run.bat --migrate-json        :: kayıtları aktarır, dosyayı sent.json.bak olarak saklar
```

## Güvenlik sistemi

Bot, listedeki hiç kimseye doğum günü dışında bir günde mesaj atamaz:

| Kural                                                                                               | Ne sağlar                                                                     |
| --------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------- |
| Sadece veritabanındaki aktif kişilere ve sadece kendi doğum günlerinde                              | Başka numaraya/güne mesaj gitmez                                              |
| Gönderim penceresi 00:00-23:59, yani doğum günü olan takvim günü boyunca (`SEND_FROM`/`SEND_UNTIL`) | İstersen `bot.py`'den daraltabilirsin. Daraltırsan kaçırılan mesaj ertelenmez |
| Kaçırılan gün **ertesi güne ertelenmez**                                                            | Bot o gün kapalıysa o yıl o kişiye mesaj gitmez, `bot.log`'a yazılır          |
| Her gönderimden hemen önce tarih yeniden doğrulanır                                                 | Gece yarısı geçilse bile yanlış güne mesaj gitmez                             |
| Yılda bir kez, deneme gönderimden **önce** kaydedilir (`birthdays.db`, transaction ile)             | Çökme/yeniden başlatma çift mesaj üretmez                                     |
| Hata olursa en fazla 3 deneme, aralarında 10 dk                                                     | Sonsuz tekrar yok                                                             |
| Günde en fazla 5 mesaj (`MAX_PER_DAY`)                                                              | Hatalı listede toplu mesajı önler                                             |
| Liste hatalıysa (kötü telefon/tarih, tekrar eden numara, bozuk mesaj) içe aktarma reddedilir        | Hatalı liste veritabanına girmez, eski liste korunur                          |
| `sent.json` aktarılmadan bot başlamaz                                                               | Eski kayıtlar kaybolup çift mesaj gitmez                                      |
| `--test` listedeki numaralara mesaj atmayı reddeder                                                 | Test sırasında yanlışlıkla kutlama gitmez                                     |

Her gönderim `bot.log` dosyasına tarih-saatle yazılır. Bot çalışırken terminalde yalnızca `GÖNDERİLDİ`, `Gönderilemedi` ve `401 logged out` satırları, QR kodu ve `HATA:` mesajları görünür. Kütüphanenin şifreleme uyarıları (`SessionCipher.go`, `Error decrypting message` vb.) gizlenir; botun kendi kayıtlarının tamamı `bot.log`'dadır. Bot beklenmedik şekilde durursa son gizlenen satırlar ekrana basılır.

### Güvenli deneme araçları

```bat
run.bat --dry-run                              :: hiçbir şey göndermeden ne olacağını gösterir
run.bat --dry-run --as-of "2026-03-15 10:00"   :: o tarih/saatte ne olurdu?
python -m unittest -v                          :: güvenlik kurallarının otomatik testleri (27 test)
```

---

## 1) Windows'ta test (şu an)

Gereksinim yok: bilgisayarda Python kurulu olması gerekmez. `setup.bat` Python 3.12'yi (python.org ekibinin NuGet'teki resmî paketi, ~15 MB) bot klasöründeki `python\` klasörüne indirir, parmak izini doğrular, sonra `.venv`'i kurar. Windows'a bir şey kurulmaz, PATH değişmez. Çift tıklayarak çalıştırılabilir; internet gerekir.

```bat
setup.bat                                       :: bir kez: Python + venv + paketler
run.bat --import-csv                            :: kişi listesini veritabanına aktar
run.bat --dry-run                               :: bugün kime mesaj gidecek? (WhatsApp'a bağlanmaz)
run.bat --test 905XXXXXXXXX "Merhaba, deneme"   :: listede OLMAYAN bir numaraya test. İlk seferde QR çıkar
run.bat                                         :: botu çalıştırır (pencere açık kaldığı sürece çalışır)
```

- QR kodu **Windows Terminal** veya yeni PowerShell/CMD penceresinde okunur. Telefonda WhatsApp → Bağlı Cihazlar → Cihaz Bağla.
  Karakterler bozuk çıkarsa pencereyi büyüt ya da Windows Terminal kullan.
- Bağlantı kurulunca `session.sqlite3` oluşur, sonraki çalıştırmalarda QR gerekmez.
- Gerçek gönderimi denemek için `contacts.csv` içine kendi numaranı ve bugünün tarihini yaz,
  `run.bat --import-csv` ve ardından `run.bat` çalıştır. Tekrar denemek için `birthdays.db` dosyasını silip yeniden aktar.
- Bilgisayar kapalıysa/uykudaysa bot çalışmaz. Test aşamasında sorun değil.

## 2) Ubuntu VDS'e taşıma

```bash
sudo apt update && sudo apt install -y python3 python3-venv python3-pip
sudo useradd -r -m botuser
sudo mkdir -p /opt/whatsapp-birthday-bot && sudo chown botuser: /opt/whatsapp-birthday-bot
# Windows'tan şu dosyaları kopyala (scp/WinSCP): bot.py test_bot.py contacts.csv birthdays.db requirements.txt birthday-bot.service
#   (.venv ve session.sqlite3'ü KOPYALAMA. birthdays.db'yi kopyalamadan önce Windows'taki botu kapat)
cd /opt/whatsapp-birthday-bot
sudo -u botuser python3 -m venv .venv
sudo -u botuser .venv/bin/pip install -r requirements.txt

# QR'ı VDS'te yeniden okut (SSH terminalinde çıkar)
sudo -u botuser .venv/bin/python -m unittest
sudo -u botuser .venv/bin/python bot.py --dry-run
sudo -u botuser .venv/bin/python bot.py --test 905XXXXXXXXX "VDS testi"     # QR -> okut -> test mesajı gelir, program kendiliğinden kapanır

sudo cp birthday-bot.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now birthday-bot
journalctl -u birthday-bot -f
```

### Taşırken dikkat

- **Aynı WhatsApp oturumu iki yerde aynı anda çalışmasın.** VDS'e geçmeden önce Windows'taki botu kapat.
  Ardından telefonda Bağlı Cihazlar'dan Windows oturumunu silip VDS'te yeni QR okut.
- `birthdays.db` hem kişileri hem bu yılın gönderim kayıtlarını taşır. Kopyalamazsan bu yıl mesaj gitmiş kişilere tekrar gidebilir.
- VDS saat dilimi önemli değil, bot saati kendisi `Europe/Istanbul` olarak hesaplar.

## Notlar

- `session.sqlite3` hesabına erişim sağlar, kimseyle paylaşma. Bu dosya neonize'ın oturumudur; botun verisi `birthdays.db`'dedir.
- `contacts.csv` ve `birthdays.db` kişisel veri içerir, git'e eklenmez.
- Gönderim saati ve limitler [bot.py](bot.py) başındaki ayarlardadır.
- Gayriresmî kütüphane kullanılır. Yılda ~20 mesajda risk çok düşüktür ama sıfır değildir.
