# archi-service-test-mcp: Kurulum Rehberi (GitHub Copilot ajanı için)

## Kullanıcı için (1 dakika)

1. Python'unuza uygun zip'i indirin ve bir klasöre açın, örneğin `C:\Tools\archi-service-test-mcp`:
   - **64-bit Python** (çoğu bilgisayar): `archi-service-test-mcp-windows-x64.zip`
   - **32-bit Python**: `archi-service-test-mcp-windows-x86.zip`

   Hangisi olduğunu bilmiyorsanız: `py -c "import struct; print(struct.calcsize('P')*8)"` komutu `64` veya `32` yazar. Yanlış zip'i seçerseniz kurulum bunu söyler.
2. VS Code'da **File → Open Folder** ile bu klasörü açın.
3. Copilot Chat'i açın, modu **Agent** yapın ve şunu yazın:

   > `INSTALL_GUIDE.md dosyasını oku ve "Ajan için kurulum adımları" bölümünü sırayla uygula.`

4. Ajan kurulumu kendisi yapar.

Gereksinimler: Windows 10/11 (64 veya 32 bit), Python 3.10–3.14. İnternet gerekmez, tüm paketler `wheelhouse` klasöründe.

---

## Ajan için kurulum adımları

> Sen bu kurulumu yapan GitHub Copilot ajanısın. Adımları **sırayla** uygula. Her adımın sonucunu kullanıcıya kısa bir cümleyle bildir. Bir adım başarısız olursa sonraki adıma geçme; "Sorun giderme" bölümüne bak, çözemiyorsan kullanıcıya hatayı olduğu gibi göster.
>
> **Kesin kurallar:**
> - Kullanıcının mevcut `mcp.json` dosyasındaki diğer sunuculara ve girdilere DOKUNMA; sadece `archi-service-test` sunucusunu ekle/güncelle.
> - Paketleri elle `pip install` ile KURMA; kurulum yalnızca `install.cmd` ile yapılır.

### Adım 1: Paketleri kur

Bu rehberin bulunduğu klasörde çalıştır:

```powershell
cmd /c install.cmd; "EXIT=$LASTEXITCODE"
```

- Çıktıda `INSTALLATION DONE` ve `EXIT=0` görmelisin.
- Kurulum yeri: `%USERPROFILE%\.service-test-mcp`. Komutlar: `Scripts\service-test-mcp.exe` (MCP sunucusu) ve `Scripts\service-test-agent.exe` (bağımsız ajan).
- Hata kodları: `10` = uygun Python yok, `11` = venv oluşturulamadı, `12` = paket kurulamadı, `13` = komut çalışmadı, `14` = zip ile Python'un mimarisi farklı (diğer zip gerekiyor), `15` = mevcut kurulum farklı mimaride, `16` = kurulum sonrası doğrulama başarısız.

### Adım 2: VS Code MCP yapılandırmasını yaz

Hedef dosya, **kullanıcı düzeyi**: `"$env:APPDATA\Code\User\mcp.json"` (Insiders: `$env:APPDATA\Code - Insiders\User\mcp.json`).

Şablon: `templates/mcp.json`.

- **Dosya yoksa:** şablonun tamamıyla oluştur. **Dosya varsa:** `servers` altına yalnızca `"archi-service-test"` anahtarını ekle/güncelle.
- `%USERPROFILE%\.service-test-mcp` dışında bir yere kurulduysa (`STM_INSTALL_HOME`), `command` alanına tam yolu yaz.
- Kurum proxy'si, kendi sertifika otoritesi ya da gidilmemesi gereken adresler varsa sunucunun `env` bölümüne ekle: `STM_PROXY` (adres, `none` ya da `auto`), `STM_VERIFY_TLS` (CA dosyası yolu), `STM_BLOCKED_HOSTS` / `STM_ALLOWED_HOSTS` (ör. `*.prod.company.local`).

Dosyayı yazdıktan sonra geçerli JSON olduğunu kontrol et.

### Adım 3: Copilot custom agent ve yönergeler (isteğe bağlı)

Kullanıcıya "API testleri için hazır bir custom agent ister misin?" diye sor. Evet derse kullanıcının proje klasörüne:

- `templates/service-tester.agent.md` → `.github/agents/service-tester.agent.md`
- `templates/copilot-instructions.md` içeriği → `.github/copilot-instructions.md` (dosya varsa sonuna ekle)

### Adım 4: Kullanıcıya son adımları söyle

1. `Ctrl+Shift+P` → **MCP: List Servers** → **archi-service-test** → **Start Server**. Güven onayı gelirse **Trust** deyin.
2. Copilot Chat → **Agent** modu → araç (🔧) simgesinde `archi-service-test` altında 3 araç görünmeli: `send_request`, `assert_response`, `check_connection`.
3. Denemek için demo servislerini ayrı bir terminalde başlatın: `& "$env:USERPROFILE\.service-test-mcp\Scripts\service-test-mcp.exe" --demo-server`. Sonra Copilot'a: **"http://127.0.0.1:8899/api/auth/token adresine POST at, body username demo password Demo123!; status 200 ve token_type Bearer olsun"**.
4. Sorun olursa: **MCP: List Servers** → **archi-service-test** → **Show Output**.

Kurulum burada biter.

---

## Sorun giderme

| Belirti | Neden / Çözüm |
|---|---|
| Ajan yalnızca "zaman aşımı" / "hata" diyor | Ajandan sonucun `problem` satırını, hatanın `phase`, `chain` ve `likely_causes` alanlarını göstermesini isteyin; tam istek ve yanıt `trace_file` yolundaki JSON dosyasındadır (`%USERPROFILE%\.service-test-mcp\traces\`). Sonra **"check_connection ile <adres> bağlantısını kontrol et"** deyin. |
| `the TLS handshake did not complete ...; the request was never sent` | Sunucuya TCP ile ulaşıldı ama şifreli bağlantı kurulamadı. Çoğunlukla yanlış yoldan gidiliyor: kurum ağı proxy istiyor ya da adres proxy'siz (doğrudan) açılmalı. `check_connection` her yolu ayrı dener (`routes`) ve `suggestion` alanında çalışan yolu verir: isteğe `proxy: "none"` / `"auto"` / bir adres, ya da `mcp.json`'da `STM_PROXY`. |
| `the server did not answer in N s` (ReadTimeout) | Bağlantı kuruldu ama yanıt gelmedi: sunucu yavaş ya da istek takıldı. İsteğe `timeout_s: 60` verin ya da `STM_TIMEOUT_S` ayarlayın. |
| `no connection` (ConnectTimeout) / `DNS` | Bu bilgisayardan sunucuya yol yok: VPN, kurum ağı veya proxy. `check_connection` hangi adımda koptuğunu gösterir. |
| `TLS (certificate) verification failed` | Kurum CA sertifikası tanınmıyor. `STM_VERIFY_TLS=C:\certs\company-ca.pem` (yalnızca test ortamında gerekirse isteğe `verify_tls: false`). |
| `Host '...' is blocked` / `is not in STM_ALLOWED_HOSTS` | İstek, `STM_BLOCKED_HOSTS` / `STM_ALLOWED_HOSTS` kuralına takıldı. Doğru adres mi kontrol edin. |
| `401 Unauthorized` | Kimlik doğrulama tipi yanlış. WCF `Windows` güvenliği için `auth: {"type": "windows"}` ya da `ntlm`; IIS basic için `basic`. |
| `install.cmd` → EXIT 10 | Python 3.10–3.14 yok veya PATH'te değil. Python 3.12'yi kurun ("Add to PATH" ve "py launcher" seçili), VS Code'u yeniden açın. |
| EXIT 11 | `%USERPROFILE%` yazılamıyor ya da antivirüs engelliyor. `set STM_INSTALL_HOME=D:\Tools\service-test-mcp` ile başka klasöre kurun. |
| EXIT 12 | `wheelhouse` eksik veya Python sürümü desteklenmiyor (3.15+). Zip'i yeniden açın ya da Python 3.12 kullanın. |
| EXIT 14 | Zip ile Python'un mimarisi farklı. Mesajda adı geçen diğer zip'i kullanın. |
| EXIT 15 / 16 / `No module named 'pywintypes'` | Yarım veya farklı mimaride eski kurulum. `%USERPROFILE%\.service-test-mcp\Scripts` ve `Lib` klasörlerini silip `install.cmd`'yi tekrar çalıştırın. |
| Sunucu başlıyor ama araçlar görünmüyor | Chat modu **Agent** olmalı. Copilot Business/Enterprise'da "MCP servers in Copilot" politikası açık olmalı. |
| `spawn ... ENOENT` | `command` yolu yanlış; `%USERPROFILE%\.service-test-mcp\Scripts\service-test-mcp.exe` var mı kontrol edin. |

## Güncelleme ve kaldırma

- **Güncelleme:** Yeni zip'i açın ve `install.cmd`'yi tekrar çalıştırın; `mcp.json` değişmez.
- **Kaldırma:** `%USERPROFILE%\.service-test-mcp` klasörünü silin ve `mcp.json` içinden `archi-service-test` girdisini kaldırın.
