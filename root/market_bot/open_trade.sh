#!/bin/bash
# open_trade.sh — wait for USDTIRT reopen (09:00 Tehran = 05:30 UTC) then run swing buy once.
LOCK=/root/market_bot/.trade_lock
DONE=/root/market_bot/.trade_done
[ -f "$DONE" ] && exit 0
[ -f "$LOCK" ] && exit 0
touch "$LOCK"
cd /root/market_bot
# wait until 05:27 UTC (~08:57 Tehran)
while [ "$(date +%H%M)" -lt "0527" ]; do sleep 20; done
for i in $(seq 1 40); do
  OUT=$(python3 nb_swing_buy.py 2>&1)
  echo "$(date '+%F %T') try#$i :: $OUT" >> open_trade.log
  if echo "$OUT" | grep -q "TRADE RECORD"; then touch "$DONE"; break; fi
  if echo "$OUT" | grep -q '"abort"'; then touch "$DONE"; break; fi
  sleep 240
done
rm -f "$LOCK"
