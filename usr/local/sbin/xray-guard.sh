#!/bin/bash
# AYOB xray-guard: restart xray when REALITY worker shows hang signature
# (>=5 ESTAB sockets on :443 with stuck Recv-Q for 3 consecutive checks)
STRIKE=0
while true; do
  if [ "$(systemctl is-active xray)" != "active" ]; then
    STRIKE=0
    sleep 30
    continue
  fi
  N=$(ss -Htn state established '( sport = :443 )' 2>/dev/null | awk '$1 > 0 {c++} END {print c+0}')
  if [ "$N" -ge 5 ]; then
    STRIKE=$((STRIKE+1))
    logger -t xray-guard "stuck-recvq=$N strike=$STRIKE/3"
    if [ "$STRIKE" -ge 3 ]; then
      logger -t xray-guard "REALITY worker hang suspected -> restarting xray"
      systemctl restart xray
      STRIKE=0
    fi
  else
    if [ "$STRIKE" -ne 0 ]; then logger -t xray-guard "recovered (stuck=$N, strikes reset)"; fi
    STRIKE=0
  fi
  sleep 30
done
