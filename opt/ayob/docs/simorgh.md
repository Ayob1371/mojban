# سیمرغ — پروفایل خصوصی چند-کریره روی ایران (t48، بازسازی پایدار t50)

کاربر خصوصی: simorgh@user.ir (UUID 7e4c1a29-3b8f-4d52-9e61-c5f8a0b3d7e2)
مسیر: کلاینت → IR:443 REALITY (pbk Hdfan8Zf...، sid 90c35f5d) → قاعده per-user → بالانسر simorgh-lb

کریرها:
- simorgh-rssh: 127.0.0.1:14430 → تونل معکوس SSH (سرویس simorgh-rssh سمت TR) → TR:443 REALITY (به‌عنوان 3c63ffcc) → خروج ترکیه — سالم و پایدار
- simorgh-cf: 104.21.18.76:2053 xhttp /xh-9k4m7q (به‌عنوان cdn-ws@relay.tr) با xPaddingBytes — از IP دیتاسنتر ایران مسدود است (RST فوری)؛ فعلاً کریر مرده، بالانسر آن را کنار می‌گذارد

تضمین‌های t50:
- رندرر پنل (xray_sync.py سمت TR) سیمرغ-آوار است: هر پوش پنل (افزودن/ویرایش کاربر) بلاک سیمرغ را دوباره تولید می‌کند — دیگر پاک نمی‌شود (ریشه حادثه 2026-10-25 17:11: پوش پنل هنگام ساخت کاربر Alireza سیمرغ را پاک کرد)
- بالانسر leastLoad با fallbackTag=simorgh-rssh: حتی با داده کهنهٔ observatory همیشه مسیر کار می‌کند
- burstObservatory: هر 10s، timeout 3s، sampling 1 → کریر مرده سریع کنار گذاشته می‌شود

بازسازی دستی (اگر لازم شد): روی TR اجرا شود: python3 /opt/vpn-panel/xray_sync.py --push-iran
پروفایل کلاینت: vless://7e4c1a29-3b8f-4d52-9e61-c5f8a0b3d7e2@ir.ayob1371.ir:443 (reality aparat.com، pbk Hdfan8ZfsI1sywNXMlqn72Bsm07wjAcbTZLC1jsEVUI، sid 90c35f5d، fp firefox، flow xtls-rprx-vision)
