#!/bin/bash
# وچ‌داگ تونل سیمرغ — گوشی باید 14430 را روی ایران نگه دارد
if ss -tln | grep -q ':14430 '; then
  if [ -f /run/simorgh.down ]; then
    echo "UP   $(date '+%F %T') — تونل گوشی برگشت (14430 گوش می‌دهد)" >> /opt/ayob/simorgh_watch.log
    rm -f /run/simorgh.down
  fi
else
  if [ ! -f /run/simorgh.down ]; then
    echo "DOWN $(date '+%F %T') — تونل گوشی قطع است (14430 بسته). کانفیگ سیمرغ/اینستا از دست مشتری است" >> /opt/ayob/simorgh_watch.log
    touch /run/simorgh.down
  fi
fi
