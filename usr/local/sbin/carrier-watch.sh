#!/bin/bash
# carrier-watch: نگهبان کریرهای موازی تانل (v12) — تفکیک تونل مرده از لرزش بالادست
# هر ۲۰ ثانیه برای هر کریر:
#   ۱) TCP connect — خود تونل زنده است؟  fail → ۲ استرایک → ری‌استارت یونیت (تونل واقعا مرده)
#   ۲) TLS handshake — بالادست (xray خروجی) سالم است؟
#      fail با TCP سالم → مشکل سمت خروجی است (مثلا xray ترکیه در حال ری‌استارت)؛
#      ری‌استارت تونل کمکی نمی‌کند → فقط لاگ upstream-blip (بدون ری‌استارت)
PORTS="4430 4440 4441 4431 4442"
declare -A UNIT SNI
UNIT[4430]=avang-tunnels
UNIT[4440]=avang-tunnels-tr2
UNIT[4441]=avang-tunnels-tr3
UNIT[4431]=avang-tunnels
UNIT[4442]=avang-tunnels-fr2
SNI[4430]=aparat.com
SNI[4440]=aparat.com
SNI[4441]=aparat.com
SNI[4431]=www.samsung.com
SNI[4442]=www.samsung.com

declare -A TCPSTRIKE TLSSTRIKE
while true; do
  RESTARTED=""
  for p in $PORTS; do
    u=${UNIT[$p]}
    if ! timeout 4 bash -c "echo > /dev/tcp/127.0.0.1/$p" 2>/dev/null; then
      TCPSTRIKE[$p]=$(( ${TCPSTRIKE[$p]:-0} + 1 ))
      TLSSTRIKE[$p]=0
      logger -t carrier-watch "carrier $p ($u) TCP-dead strike=${TCPSTRIKE[$p]}/2"
      if [ "${TCPSTRIKE[$p]}" -ge 2 ]; then
        logger -t carrier-watch "restarting $u (tunnel dead)"
        systemctl restart "$u"
        TCPSTRIKE[$p]=0
        RESTARTED="$RESTARTED $u"
      fi
      continue
    fi
    TCPSTRIKE[$p]=0
    if timeout 8 openssl s_client -connect 127.0.0.1:$p -servername ${SNI[$p]} </dev/null 2>/dev/null | grep -q "BEGIN CERT"; then
      TLSSTRIKE[$p]=0
    else
      TLSSTRIKE[$p]=$(( ${TLSSTRIKE[$p]:-0} + 1 ))
      if [ "${TLSSTRIKE[$p]}" -eq 2 ] || [ "${TLSSTRIKE[$p]}" -eq 5 ]; then
        logger -t carrier-watch "carrier $p ($u) upstream-blip tls-fail=${TLSSTRIKE[$p]} (TCP ok — NOT restarting tunnel; exit-side issue)"
      fi
      if [ "${TLSSTRIKE[$p]}" -ge 8 ]; then
        logger -t carrier-watch "carrier $p upstream STILL down after 8 checks — investigate exit xray; tunnel restart would NOT help"
        TLSSTRIKE[$p]=3
      fi
    fi
  done
  [ -n "$RESTARTED" ] && logger -t carrier-watch "restarted:$RESTARTED"
  sleep 20
done
