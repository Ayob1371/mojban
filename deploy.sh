#!/usr/bin/env bash
# deploy.sh — بازگرداندن کامل موج‌بان روی سرور جدید (Ubuntu 22.04+)
# اجرا: از داخل مخزن کلون‌شده، به‌عنوان root:  bash deploy.sh
set -euo pipefail

BASE="$(cd "$(dirname "$0")" && pwd)"
echo "=== موج‌بان deploy از: $BASE"

# ---------- ۱) بسته‌های سیستم ----------
echo "--- apt install"
apt-get update -qq
apt-get install -y -qq nginx libnginx-mod-stream sqlite3 openssh-client curl ca-certificates >/dev/null

# ---------- ۲) کپی فایل‌ها ----------
echo "--- کپی opt/ etc/ root/ usr/"
for d in avang avang-support ayob tggate smsfw-www; do
  mkdir -p "/opt/$d" && cp -a "$BASE/opt/$d/." "/opt/$d/"
done
mkdir -p /etc/nginx /etc/letsencrypt /usr/local/sbin /usr/local/bin /root
cp -a "$BASE/etc/nginx/nginx.conf" /etc/nginx/nginx.conf
[ -d "$BASE/etc/letsencrypt/live" ] && cp -a "$BASE/etc/letsencrypt/." /etc/letsencrypt/
cp -a "$BASE/usr/local/sbin/." /usr/local/sbin/ 2>/dev/null || true
cp -a "$BASE/usr/local/bin/gost" /usr/local/bin/gost 2>/dev/null || true
chmod +x /usr/local/sbin/*.sh 2>/dev/null || true
# کلیدهای ssh (پوشه مخزن اجازه 700 ندارد → ست می‌کنیم)
mkdir -p /root/.ssh && cp -a "$BASE/root/.ssh/." /root/.ssh/
chmod 700 /root/.ssh; chmod 600 /root/.ssh/* 2>/dev/null || true
# یونیت‌ها
for u in "$BASE"/etc/systemd/system/*.service; do
  f="$(basename "$u")"
  case "$f" in
    avang-*|sub-server|panel-shim|quota-enforcer|tggate|mojban-|xray|xray-guard|carrier-watch|simorgh-watch|smsfw-dl|uuid-sync|fix-guard|ayob-gostd|udp2raw-wg)
      cp "$u" /etc/systemd/system/"$f" ;;
  esac
done
# کروت
if [ -f "$BASE/var/spool/cron/crontabs/root" ]; then
  mkdir -p /var/spool/cron/crontabs
  cp "$BASE/var/spool/cron/crontabs/root" /var/spool/cron/crontabs/root
  chmod 600 /var/spool/cron/crontabs/root
fi
# market_bot
[ -d "$BASE/root/market_bot" ] && cp -a "$BASE/root/market_bot" /root/market_bot

# ---------- ۳) node20 ----------
if [ ! -x /opt/node20/bin/node ]; then
  echo "--- نصب node20"
  curl -fsSL https://nodejs.org/dist/v20.18.1/node-v20.18.1-linux-x64.tar.xz -o /tmp/node20.tar.xz
  mkdir -p /opt/node20
  tar -xJf /tmp/node20.tar.xz -C /opt/node20 --strip-components=1
  rm -f /tmp/node20.tar.xz
fi

# ---------- ۴) وابستگی‌های سایت (npm) ----------
echo "--- npm install در /opt/avang (چند دقیقه طول می‌کشد)"
cd /opt/avang
export PATH="/opt/node20/bin:$PATH"
npm install --omit=dev >/dev/null 2>&1 || npm install >/dev/null 2>&1 || echo "npm install خطا داد؛ .next آرشیو شده موجود است، ادامه می‌دهیم"
[ -f prisma/schema.prisma ] && npx prisma generate >/dev/null 2>&1 || true
# نسخه عمومی: بیلد Next.js آرشیو نشده — بساز
[ -d /opt/avang/.next ] || (npm run build >/dev/null 2>&1 || echo 'npm run build خطا داد — از آرشیو محلی .next را بازگردانی کن')

# ---------- ۵) دیتابیس‌ها (اسنپ‌شات تمیز) ----------
echo "--- بازگردانی دیتابیس‌ها از dbs/"
mkdir -p /opt/avang/data /opt/avang/autocard /opt/ayob/sub /opt/tggate
cp "$BASE/dbs/app.db"         /opt/avang/data/app.db
cp "$BASE/dbs/autocard.db"    /opt/avang/autocard/autocard.db
cp "$BASE/dbs/quota_ledger.db" /opt/ayob/sub/quota_ledger.db
cp "$BASE/dbs/gate.db"        /opt/tggate/gate.db
rm -f /opt/avang/data/app.db-wal /opt/avang/data/app.db-shm

# ---------- ۶) سرویس‌ها ----------
echo "--- systemd: daemon-reload + enable --now"
systemctl daemon-reload
SERVICES="avang-web avang-support avang-autocard sub-server panel-shim quota-enforcer tggate mojban-tls mojban-usage-sync xray xray-guard carrier-watch simorgh-watch smsfw-dl uuid-sync fix-guard"
for s in $SERVICES; do
  systemctl enable "$s" >/dev/null 2>&1 || true
  systemctl restart "$s" || echo "  !! $s بالا نیامد — بعداً چک کن"
done
# تونل‌ها و gost: تلاش می‌کنیم ولی وابسته به سرورهای مقصد است
for s in avang-tunnels avang-tunnels-de avang-tunnels-fr avang-tunnels-fr2 avang-tunnels-tr2 avang-tunnels-tr3 ayob-gostd udp2raw-wg; do
  systemctl enable "$s" >/dev/null 2>&1 || true
  systemctl restart "$s" >/dev/null 2>&1 || echo "  (تونل $s هنوز برقرار نیست — عادی است تا سرورهای مقصد آماده شوند)"
done

# ---------- ۷) nginx ----------
echo "--- nginx"
nginx -t && systemctl enable nginx >/dev/null 2>&1 && systemctl restart nginx || echo "  !! nginx مشکل دارد"

# ---------- ۸) خلاصه ----------
echo
echo "=== وضعیت سرویس‌ها ==="
for s in $SERVICES; do
  printf '%-22s %s\n' "$s" "$(systemctl is-active "$s")"
done
echo
echo "=== DONE ==="
echo "قدم‌های دستی بعدی را از DEPLOY.md انجام بده (کلادفلر، تمدید گواهی، تونل‌ها)."
