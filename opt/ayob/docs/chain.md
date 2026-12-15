# معماری زنجیره ایران ← ترکیه
کاربران → VLESS-REALITY ایران :443 (SNI aparat.com, pbk Hdfan8Zf..., sid 90c35f5d)
→ برای هر کاربر outbound اختصاصی chain-<uuid8> با UUID خودش
→ 127.0.0.1:4430 = تونل SSH پایدار (سرویس ayob-sshtunnel) به ترکیه :443
→ VLESS-REALITY ترکیه (pbk s8mas8Oh..., sid 2ddc287f16423f96) → خروج اینترنت ترکیه
چرا کار می‌کند: تمام ترافیک REALITY داخل SSH (پورت 22) سفر می‌کند و DPI ایران آن را نمی‌شکند.
کانفیگ: /opt/ayob/xray/config/config.json — توسط پنل ترکیه (xray_sync.py) مدیریت می‌شود؛
ویرایش دستی نکنید — هر ۵ دقیقه همگرا می‌شود. اعمال امن: /opt/ayob/scripts/apply_iran_config.sh
بکاپ: /opt/ayob/backup/config_*.json (۲۰ نسخه آخر)

# ── v11 «ضد ضعف» — کریرهای موازی (2026-11-01) ──
مشکل: کل ترافیک همه کاربران (TR+FR) روی «یک» اتصال SSH تک‌فلو بود؛ در پیک شب اشباع می‌شد
(سقف واقعی ~75-140Mbps) و هر اتلاف بسته همه کاربران را همزمان مکث می‌داد (Head-of-Line).
راه‌حل اعمال‌شده:
- چهار کریر SSH مستقل روی ایران: 4430 (اصلی، avang-tunnels) + 4440 (tr2) + 4441 (tr3)
  + 4442 (fr2 → FR:443 از مسیر TR). واحدها: avang-tunnels-tr2/tr3/fr2.service
- مولد کانفیگ روی ترکیه (/opt/vpn-panel/xray_sync.py) برای هر کاربر ۳ اوت‌باند chain-<u8>-{a,b,c}
  و ۲ اوت‌باند frchain-<u8>-{a,b} می‌سازد + بالانسر roundRobin per-user (chainlb-<u8>/frchainlb-<u8>)
- نگهبان: carrier-watch.service (هر ۲۰ ثانیه هندشیک TLS از هر کریر؛ ری‌استارت خودکار واحد مرده)
- تیونینگ TCP: /etc/sysctl.d/99-ayob-tunnel.conf روی ایران و ترکیه (buffers تا 16MB)
- logrotate: /etc/logrotate.d/ayob-xray
هشدار: هیچ ویرایش دستی در config.json ممنوع — مالکیت با xray_sync.py روی ترکیه است.
افزودن کریر جدید = اجرای ssh -L روی ایران + اضافه‌کردن پورت به TRUNK_PORTS/FR_DIAL_PORTS.
