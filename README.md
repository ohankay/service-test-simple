# archi-service-test-mcp (`service-test-mcp`)

**AI ajanlarının API ve servislere istek atıp yanıtları test edebildiği bir MCP sunucusu.** Ajan (VS Code'da GitHub Copilot ya da kurum içi bir LLM ile çalışan bağımsız ajan) MCP'ye bağlanır; herhangi bir API'ye veya servise (REST, SOAP/WCF, HTTP üzerinden çalışan her şey) isteği MCP aracılığıyla gönderir ve yanıtı alır. İsterse yanıt üzerinde assertion da yaptırır. **Assertion'ları MCP değerlendirir**, ajan yalnızca sonuçlarını alır; böylece geçti/kaldı kararı LLM'e değil, deterministik koda bağlıdır.

Servis kataloğu, servis tanımı ya da test tanım dosyası yoktur: ajan isteği doğrudan adresi, metodu, başlıkları ve gövdesiyle gönderir.

> "https://api-test.example.com/accounts/1001 adresine GET at; status 200 olsun, IBAN TR ile başlasın, bakiye boş olmasın."
>
> "Login servisine POST at, dönen token ile hesap listesini çek; en az bir hesap gelsin."

## Araçlar

| Araç | Ne yapar |
|---|---|
| `send_request` | Tek bir HTTP isteği gönderir: `method`, `url`, `headers`, `query`, gövde (`json_body`, `text_body` ya da `form`), `auth`, `assertions`. Gönderilen isteği olduğu gibi, yanıtı (durum, başlıklar, gövde, süre) ve bir `response_id` döner. |
| `assert_response` | Daha önce alınmış bir yanıt üzerinde (`response_id`, varsayılan son yanıt) assertion'ları değerlendirir. |
| `check_connection` | Bir adrese giden her yolu (şu anki, doğrudan, Windows/tarayıcının seçtiği proxy) adım adım sınar (DNS → TCP → TLS → HTTP) ve nerede koptuğunu söyler. |
| `variables` | Zincirli isteklerin kullandığı değerleri ve sunucuların bıraktığı çerezleri gösterir; başlangıç değeri verir (`set`) ya da yeni bir akış için hepsini temizler (`clear`). |

**REST:** `json_body` ile JSON gövde, `query` ile query parametreleri, `form` ile form alanları.
**SOAP / WCF:** servis adresine `POST`, zarf `text_body` olarak ve `SOAPAction` başlığıyla. XML yanıt alanlara çevrilir (namespace'ler atılır, öznitelikler `@ad`); assertion'lar JSON'daki gibi yazılır: `Envelope.Body.LoginResponse.LoginResult.Token is not empty`.
**Kimlik doğrulama (`auth`):** `bearer`, `basic`, `api_key`, `ntlm`, `windows` (oturum açmış Windows kullanıcısı, şifresiz).

## Zincirli istekler

Bir yanıttaki değer bir sonraki isteğe, onun yanıtındaki değer de bir sonrakine gider (login → token → hesap listesi → hesap detayı gibi). Değerleri ajan elle kopyalamaz; sunucu taşır:

- **`extract`** değeri yanıttan alıp adlandırır: `{"token": "access_token"}` (gövde yolu), `{"next": "header Location"}`, `{"code": "status"}`, `{"otp": "regex Code: (\\d{6})"}` (ham metinde düzenli ifade).
- **`{{ad}}`** sonraki isteklerin adresinde, başlıklarında, query'sinde, gövdesinde, `auth`'unda ve assertion'larında kullanılır. `{{token.alan}}` nesnenin içindeki alanı, `{{r3.Alan}}` / `{{last.Alan}}` önceki bir yanıtı doğrudan okur (`r3.status`, `r3.header.Ad`, `r3.raw` da olur). Tek başına yazılan şablon tipini korur (sayı sayı kalır).
- **Çerezler** sunucu boyunca saklanır ve aynı servise sonraki isteklerde geri gönderilir; çerezle oturum tutan servisler de zincirde çalışır.

Her sonuç hangi değerin isteğe konduğunu (`variables_used`) ve yanıttan ne alındığını (`extracted`) açıkça gösterir; iz dosyasında da yazar. Örnek (SOAP login → SOAP bakiye → REST hesap detayı):

```
send_request(POST .../HesapServisi.svc, text_body=<Login...>, extract={"token": "Envelope.Body.LoginResponse.LoginResult.Token"})
send_request(POST .../HesapServisi.svc, text_body=<GetBakiye><token>{{token}}</token>...</GetBakiye>,
             extract={"account": "Envelope.Body.GetBakiyeResponse.GetBakiyeResult.Hesaplar.Hesap[0].HesapNo"})
send_request(GET .../api/hesaplar/{{account}}, auth={"type": "bearer", "token": "{{token}}"}, assertions=["status = 200"])
```

## Assertion'lar

Assertion'lar kısa satırlardır ve MCP sunucusunda değerlendirilir:

```
status = 200                         status < 400                        status between 200 and 299
duration < 2 s                       header Content-Type contains json   body contains Success
Success = true                       count AccountGroups.Accounts >= 1   Value.CustomerName is not empty
AccountGroups.Accounts.IBANNumber matches ^TR\d{24}$                     Amount between 1 and 1000
for each FXRateModelList: CurrencyBid <= CurrencyAsk                     Items[0].Id exists
```

Diğer işleçler: `=`, `!=`, `>`, `>=`, `<`, `<=`, `contains`, `does not contain`, `is empty`, `missing`. Alan yolları yanıttaki alan adlarının noktayla birleşimidir; listeler otomatik gezilir, `[0]` bir öğeyi seçer. Gövdede `status` ya da `duration` adlı bir alan varsa `body.status` diye yazılır. Sayılar sayı, tarihler tarih olarak karşılaştırılır (`today-7`, `28.10.2026`, `2026-10-28`).

Yanlış yazılmış bir alan hiçbir zaman geçmez: yanıtta olmayan bir alan için `count X = 0` ve `X is empty` kalır ve hangi kısmın olmadığını söyler (olmadığını sınamak için `X missing`). Alan varsa ve boş listeyse `X is empty`, `X = []` ve `count X = 0` geçer. `==`, `=` ile aynıdır.

Araçlar zayıf modellerin hatalarını sessizce yutmaz: aracın olmayan bir parametresi (ör. `json_body` yerine `body`) istek gönderilmeden reddedilir ve doğrusu önerilir; `{ad}` ya da `${ad}` diye yazılan bir değişken `warnings` ile bildirilir; `timeout_s` 0 ya da eksi olamaz; tek bir assertion liste yerine metin olarak da verilebilir.

Her assertion ayrı ayrı döner; geçenler de:

```json
{"check": "count AccountGroups.Accounts >= 1", "passed": true, "expected": "count >= 1", "actual": 2}
```

Sonuç `success`, `result` (`passed` / `failed`) ve bir sorun varsa `problem` ile başlar: ilk kalan assertion'ı beklenen ve gerçek değeriyle ya da isteğin hangi aşamada koptuğunu söyler. `assertion_summary` toplam / geçen / kalan sayısını verir.

## Şeffaflık

- **Gönderilen istek olduğu gibi döner:** tam URL, oturumun eklediği başlıklar dahil bütün başlıklar, gövde, zaman aşımı, kullanılan proxy ve nereden geldiği, TLS ayarı.
- **Hata olduğunda** hatanın türü (`kind`), aşaması (`phase`: DNS, TCP bağlantısı, TLS el sıkışması, proxy, yanıt beklerken ...), tam neden zinciri (`chain`) ve olası nedenler (`likely_causes`) gelir. Sunucunun kendi kodunda beklenmeyen bir hata olursa dosya ve satır (`location`) da döner.
- **İz dosyası:** Her `send_request` ve `assert_response` çağrısının tamamı `trace_file` yolundaki JSON dosyasına yazılır: kısaltılmamış istek ve yanıt, yanıtın ham metni (`response.raw`), her assertion'ın tam değeriyle sonucu. Klasör: `%USERPROFILE%\.service-test-mcp\traces\`. Dosyaların hepsi saklanır; isterseniz `STM_TRACE_KEEP` ile bir üst sınır verilir.
- **Boyut:** Ajanlar uzun araç sonuçlarını kestiği için sonuç 8000 karakteri (`STM_RESULT_CHARS`) geçmez. Önce yanıt gövdesi biçimi korunarak kısaltılır, sonra başlıklar; assertion'lar hiçbir zaman kısaltılmaz.

## Her şey açık

Hiçbir değer gizlenmez veya maskelenmez: şifreler, token'lar, `Authorization` başlığı ve yanıttaki bütün veriler sonuçta ve iz dosyasında gönderildiği ve geldiği gibi görünür. Şifre ve token istekte doğrudan yazılır (gövdede, başlıkta ya da `auth` içinde).

## Ayarlar

Hepsi isteğe bağlı; `mcp.json` içinde sunucunun `env` bölümüne yazılır.

| Ortam değişkeni | Ne |
|---|---|
| `STM_PROXY` | Varsayılan proxy: adres, `none` (doğrudan) ya da `auto` (tarayıcı gibi, Windows PAC). Yoksa `HTTPS_PROXY` / Windows sabit proxy'si. İstek başına `proxy` ile de verilir. |
| `STM_VERIFY_TLS` | `true` / `false` / kurum CA dosyasının (.pem) yolu; istek başına `verify_tls` |
| `STM_TIMEOUT_S` | Varsayılan zaman aşımı (30); istek başına `timeout_s` |
| `STM_ALLOWED_HOSTS`, `STM_BLOCKED_HOSTS` | İsteklerin gidebileceği / asla gidemeyeceği adresler (virgülle, joker karakterli; ör. `*.prod.company.local`) |
| `STM_RESULT_CHARS` | Bir araç sonucunun en fazla uzunluğu (8000) |
| `STM_TRACE_KEEP` | Saklanacak iz dosyası sayısı (varsayılan 0: hepsi) |
| `STM_HOME` | Veri klasörü (varsayılan `%USERPROFILE%\.service-test-mcp`; iz dosyaları burada) |

## Kurulum ve VS Code

1. Python'unuza uygun zip'i (`release/archi-service-test-mcp-windows-x64.zip` ya da `-x86.zip`) bir klasöre açın.
2. Klasörü VS Code'da açın ve Copilot Chat → **Agent** moduna şunu yazın: `INSTALL_GUIDE.md dosyasını oku ve "Ajan için kurulum adımları" bölümünü sırayla uygula.` Ya da elle `install.cmd` çalıştırın.
3. `Ctrl+Shift+P` → **MCP: Open User Configuration**:
   ```json
   { "servers": { "archi-service-test": { "type": "stdio",
       "command": "${userHome}\\.service-test-mcp\\Scripts\\service-test-mcp.exe" } } }
   ```

Copilot custom agent: `.github/agents/service-tester.agent.md`. Bu dosya, bağımsız ajanın da kullandığı tek talimat kaynağından (`src/service_test_mcp/prompts/service-tester.md`) üretilir.

## Demo (hiçbir yere bağlanmadan)

```bat
service-test-mcp --demo-server
```

`http://127.0.0.1:8899` üzerinde yerel bir REST API (`POST /api/auth/token`, Bearer token ile `GET /api/hesaplar/{no}`) ve bir SOAP servisi (`POST /HesapServisi.svc`: `Login`, `GetBakiye`) açar. Demo kullanıcısı: `demo` / `Demo123!`.

## Bağımsız ajan

```bat
set STM_AGENT_BASE_URL=http://llm.company.local:8000/v1
set STM_AGENT_MODEL=company-model
service-test-agent --prompt "http://127.0.0.1:8899/api/auth/token adresine demo kullanıcısıyla POST at, status 200 olsun" --output report.md
```

Ajan MCP sunucusunu kendisi başlatır (ya da `--mcp-url` ile çalışan bir sunucuya, HTTP üzerinden bağlanır). Model sunucusunda tool calling açık olmalıdır. Diğer ajanlar için: `service-test-mcp --transport http` (`http://127.0.0.1:8765/mcp`; dış adreste `STM_HTTP_TOKEN` zorunlu).

## Geliştirme

```bash
pip install -e ".[dev]"
pytest -v
python scripts/sync_agent_files.py                 # ajan talimatı değişince
pip install uv && python scripts/build_bundle.py   # release/*.zip
```

## Lisans

MIT
