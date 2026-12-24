> **⚠️ این نسخه PUBLIC است و عمداً پاک‌سازی شده.** در این مخزن چیزهایی نیست:
> کلیدهای خصوصی SSH تونل‌ها، کلید خصوصی TLS، فایل‌های env با مقادیر واقعی
> (env.example فقط کلیدها را دارد)، رمز gost/پنل داخل یونیت‌ها، و **دیتابیس‌ها
> (فقط schema بدون داده کاربران)**. نسخه کامل با همه این‌ها:
> فایل `mojban_site.tar.gz` + `mojban_dbs_certs.tar.gz` (آرشیو محلی کاربر).
> بازگردانی داده‌ها بعد از deploy: دیتابیس‌ها و فایل‌های env را از آرشیو جایگزین کن
> و `systemctl restart avang-web sub-server panel-shim quota-enforcer avang-support tggate` بزن.

# موج‌بان — بک‌آپ سرور ایران (نسخه عمومی پاک‌سازی‌شده)

> **این مخزن باید PUBLIC بماند و فقط همین نسخهٔ پاک‌سازی‌شده را نگه دارد.**
> هیچ‌وقت نسخهٔ کامل (کلیدهای خصوصی SSH/TLS، دیتابیس‌های واقعی، فایل‌های env
> با مقادیر واقعی، توکن سرویس‌ها) را اینجا پوش نکن. آن‌ها فقط در آرشیو محلی
> `mojban_site.tar.gz` + `mojban_dbs_certs.tar.gz` هستند؛ اگر جای امن می‌خواهی،
> در یک مخزن **PRIVATE** جداگانه (مثلاً به‌صورت Release) نگهشان بدار.

آرشیوِ سایت موج‌بان (`mojban.ir` / `lohhe.mojban.ir`) از سرور ایران
(109.68.217.76) که در **۱۴۰۵/۰۹/۲۴ (2026-12-15)** گرفته شده، به‌طوری که روی
هر سرور جدید (Ubuntu 22.04+) با یک اسکریپت دوباره بالا بیاید.

## چه چیزهایی داخلش است؟

| مسیر در مخزن | مسیر اصلی روی سرور | توضیح |
|---|---|---|
| `opt/avang/` | `/opt/avang` | **سایت اصلی** (Next.js + `server.js` + `front_proxy.js`)، درگاه پرداخت `autocard/` (`config.json` فقط با REDACTED)، `env.example` بدون مقادیر واقعی |
| `opt/avang-support/` | `/opt/avang-support` | پورتال پشتیبانی (`support_server.py`) |
| `opt/ayob/sub/` | `/opt/ayob/sub` | سرو لینک اشتراک (`sub_server.py`)، شیم پنل (`panel_shim.py`)، اجراکننده سهمیه (`quota_enforcer.py`)؛ `shim.crt` هست ولی `shim.key` حذف شده |
| `opt/ayob/xray/` | `/opt/ayob/xray` | باینری Xray + کانفیگ REALITY (ورودی SNI «aparat.com» روی پورت 9443) |
| `opt/ayob/mojban_tls/` | `/opt/ayob/mojban_tls` | سرو TLS نود (`tls.js`، پورت 8444) |
| `opt/ayob/scripts/` | `/opt/ayob/scripts` | `uuid_sync.py`، `fix_guard.py` و… |
| `opt/ayob/docs/`, `opt/ayob/backup/` | همان | مستندات و بک‌آپ‌های قدیمی داخل سرور |
| `opt/tggate/` | `/opt/tggate` | دروازه تلگرام (`tg_gate.py` + `config.env` با مقادیر REDACTED) |
| `opt/smsfw-www/` | `/opt/smsfw-www` | فایل‌های وب فورواردر SMS (پورت 8899) |
| `root/.ssh/` | `/root/.ssh` | فقط کلیدهای **عمومی** تونل‌ها + `authorized_keys` (کلیدهای خصوصی حذف شده‌اند) |
| `root/market_bot/` | `/root/market_bot` | ربات بازار (پایپ‌لاین نوبیتکس، کرون روزانه) — مستقل از موج‌بان |
| `etc/nginx/nginx.conf` | `/etc/nginx/nginx.conf` | پروکسی SNI پورت 443: `aparat.com→9443` (ایکس‌ری)، بقیه→`8444` (tls.js)، پورت 80→سایت |
| `etc/systemd/system/*.service` | همان | ۱۶ فایل یونیت همه سرویس‌ها |
| `usr/local/sbin/*.sh`, `usr/local/bin/gost` | همان | واچ‌داگ‌ها (`xray-guard.sh`، `carrier-watch.sh`) و باینری gost (۵۰MB، برای `ayob-gostd`) |
| `etc/letsencrypt/` | `/etc/letsencrypt` | گواهی TLS دامنه `mojban.ir` (cert + chain)؛ **privkey حذف شده** — توضیح در `PRIVKEYS_NOTE.md`، یا با certbot گواهی جدید بگیر |
| `var/spool/cron/crontabs/root` | همان | کروت‌های روت |
| `dbs/` | — | **فقط schema** چهار دیتابیس — بدون هیچ داده کاربر |

دیتابیس‌های واقعی (`app.db`، `autocard.db`، `quota_ledger.db`، `gate.db`)،
فایل‌های env واقعی، `shim.key` و کلیدهای SSH خصوصی فقط در آرشیو محلی هستند،
نه در این مخزن.

## چطور دوباره راه‌اندازی کنم؟

روی یک سرور جدید (Ubuntu 22.04/24.04، به‌عنوان root):

```bash
git clone https://github.com/Ayob1371/mojban.git
cd mojban
bash deploy.sh
```

`deploy.sh` همه‌چیز را برمی‌گرداند: پوشه‌ها، node20، وابستگی‌های npm،
یونیت‌های systemd، nginx و روشن‌کردن سرویس‌ها. سرویس‌های پایتون
فقط کتابخانه استاندارد استفاده می‌کنند (نیازی به pip نیست).

بعد از deploy، دیتا و رمزها را برگردان:

1. دیتابیس‌های واقعی، `opt/avang/env`، `opt/tggate/config.env` واقعی،
   `opt/avang/autocard/config.json` واقعی، `opt/ayob/sub/shim.key` و کلیدهای
   SSH خصوصی را از آرشیو محلی جایگزین کن؛
2. گواهی TLS: اگر `mojban_dbs_certs.tar.gz` را داری، privkey را در
   `/etc/letsencrypt/live/mojban.ir/` برگردان؛ وگرنه:
   `certbot certonly --standalone -d mojban.ir -d lohhe.mojban.ir`
3. `systemctl restart avang-web sub-server panel-shim quota-enforcer avang-support tggate`

جزئیات و کارهای دستی بعد از نصب (DNS کلادفلر، تونل‌ها، تمدید گواهی):
[DEPLOY.md](DEPLOY.md) را بخوان.

## فهرست سرویس‌ها (ترتیب اهمیت)

- `avang-web` — سایت اصلی (پورت 80، پشت nginx)
- `mojban-tls` — پایان‌دهی TLS روی 8444 (nginx پورت 443 را با SNI به همین می‌فرستد)
- `xray` + `xray-guard` — کانفیگ REALITY (SNI aparat.com روی 9443)
- `sub-server` + `panel-shim` + `quota-enforcer` — لینک اشتراک، اتصال به پنل ترکیه (kaveh.ayob1371.ir:8443)، اجرای سهمیه
- `avang-support` + `tggate` — پشتیبانی و رله تیکت به تلگرام
- `avang-autocard` — پرداخت کارت‌به‌کارت خودکار
- `mojban-usage-sync` — همگام‌سازی مصرف
- `carrier-watch`، `simorgh-watch`، `uuid-sync`، `fix-guard` — نگهبان‌ها
- `avang-tunnels`(+de/fr/fr2/tr2/tr3)، `ayob-gostd`، `udp2raw-wg` — تونل‌ها به ترکیه/آلمان/فرانسه
- `smsfw-dl` — وب ساده فورواردر SMS روی 8899
- کرون: `market_bot` روزانه ساعت 5

## آخرین وضعیت در لحظه آرشیو

- ۱۶ سرویس سفارشی running، دیسک 7.6G/15G
- نسخه اپ کاوه منیجر مرتبط با پنل ترکیه: 2.1.3 (جزئیات در ریپوی `kaveh_manager_report`)
- پنل ترکیه (`vpn-panel` روی 64.49.13.130) **جزو این آرشیو نیست** — مخزن خصوصی جدا دارد و سرورش فعلاً برقرار است.
