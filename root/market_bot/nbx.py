#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Nobitex signed API CLI (Ed25519, apiv2.nobitex.ir) — never prints key material.

commands:
  depth SYMBOL [N]                    top of orderbook (public)
  stats                               market stats (public)
  wallets                             wallets list (signed)
  orders                              open orders (signed)
  status ID                           order status (signed)
  cancel ID                           cancel order (signed)
  order KIND SRC DST AMOUNT PRICE [STOP STOP_LIMIT]
      KIND: buy | sell | oco-sell
"""
import base64, json, os, sys, time, urllib.request, urllib.error

BASE = "https://apiv2.nobitex.ir"
KEY_FILE = "/root/nobitex_key.txt"
SEC_FILE = "/root/nobitex_secret.txt"

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat


def b64d(s):
    s = s.replace('-', '+').replace('_', '/')
    s += '=' * (-len(s) % 4)
    return base64.b64decode(s)


def b64u(b):
    return base64.urlsafe_b64encode(b).decode().rstrip('=')


_sk = None
_pub = None


def load():
    global _sk, _pub
    if _sk is None:
        key = open(KEY_FILE).read().strip()
        sec = open(SEC_FILE).read().strip()
        kb, sb = b64d(key), b64d(sec)
        sk = Ed25519PrivateKey.from_private_bytes(sb)
        if sk.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw) == kb:
            _sk, _pub = sk, key
        else:
            sk2 = Ed25519PrivateKey.from_private_bytes(kb)
            pk2 = sk2.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
            if pk2 != sb:
                raise SystemExit("keypair mismatch")
            _sk, _pub = sk2, sec
    return _sk, _pub


def req(method, path, body_str="", tries=3):
    sk, pub = load()
    last = (0, {"_err": "no-attempt"})
    for attempt in range(tries):
        ts = str(int(time.time()))
        payload = (ts + method + path + body_str).encode()
        sig = b64u(sk.sign(payload))
        headers = {
            "Content-Type": "application/json",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
            "Nobitex-Key": pub,
            "Nobitex-Timestamp": ts,
            "Nobitex-Signature": sig,
        }
        data = body_str.encode() if method == "POST" else None
        r = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(r, timeout=25) as f:
                return f.getcode(), json.loads(f.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace")
            try:
                js = json.loads(raw)
            except Exception:
                js = {"_raw": raw[:300]}
            if e.code == 429 and attempt < tries - 1:
                time.sleep(min(int(js.get("backOff", 15)), 30))
                last = (e.code, js)
                continue
            return e.code, js
        except Exception as e:
            last = (0, {"_net": str(e)})
            if attempt < tries - 1:
                time.sleep(3)
    return last


def pub_get(path):
    r = urllib.request.Request(BASE + path, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
    with urllib.request.urlopen(r, timeout=25) as f:
        return json.loads(f.read().decode("utf-8", "replace"))


def depth(symbol, n=5):
    d = pub_get("/v2/depth/" + symbol)
    bids = sorted([[float(p), float(a)] for p, a in d.get("bids", [])], reverse=True)[:n]
    asks = sorted([[float(p), float(a)] for p, a in d.get("asks", [])])[:n]
    return bids, asks


def main():
    a = sys.argv[1:]
    cmd = a[0] if a else ""
    if cmd == "depth":
        sym = a[1]
        n = int(a[2]) if len(a) > 2 else 5
        bids, asks = depth(sym, n)
        print(json.dumps({"best_bid": bids[0][0] if bids else None,
                          "best_ask": asks[0][0] if asks else None,
                          "bids": bids, "asks": asks}, ensure_ascii=False))
    elif cmd == "stats":
        src = a[1] if len(a) > 1 else "usdt,btc,eth,sol,trx,doge"
        s = pub_get("/market/stats?srcCurrency=%s&dstCurrency=rls" % src)
        print(json.dumps(s.get("stats", {}), ensure_ascii=False)[:2500])
    elif cmd == "wallets":
        c, r = req("POST", "/users/wallets/list", "{}")
        out = []
        for w in (r.get("wallets") or []):
            try:
                bal = float(w.get("balance") or 0)
            except Exception:
                bal = 0
            if bal > 0:
                out.append({"currency": w.get("currency"), "balance": bal,
                            "active": float(w.get("activeBalance") or 0),
                            "blocked": float(w.get("blockedBalance") or 0)})
        print(json.dumps({"http": c, "status": r.get("status"), "wallets": out,
                          "err": r.get("message") or r.get("detail")}, ensure_ascii=False))
    elif cmd == "orders":
        c, r = req("GET", "/market/orders/list")
        print(json.dumps({"http": c, "resp": r}, ensure_ascii=False)[:3000])
    elif cmd == "status":
        c, r = req("POST", "/market/orders/status",
                   json.dumps({"id": int(a[1])}, separators=(",", ":")))
        print(json.dumps({"http": c, "resp": r}, ensure_ascii=False)[:2000])
    elif cmd == "cancel":
        c, r = req("POST", "/market/orders/update-status",
                   json.dumps({"order": int(a[1]), "status": "canceled"}, separators=(",", ":")))
        print(json.dumps({"http": c, "resp": r}, ensure_ascii=False)[:2000])
    elif cmd == "order":
        kind, src, dst, amount, price = a[1], a[2], a[3], a[4], a[5]
        body = {"type": "buy" if kind.lower().startswith("buy") else "sell",
                "srcCurrency": src, "dstCurrency": dst,
                "amount": str(amount), "price": str(int(round(float(price)))),
                "execution": "limit",
                "clientOrderId": "mb-%d" % int(time.time() * 1000)}
        if kind.lower() == "oco-sell":
            body["type"] = "sell"
            body["mode"] = "oco"
            body["stopPrice"] = str(int(round(float(a[6]))))
            body["stopLimitPrice"] = str(int(round(float(a[7]))))
        c, r = req("POST", "/market/orders/add", json.dumps(body, separators=(",", ":")))
        print(json.dumps({"http": c, "resp": r}, ensure_ascii=False)[:1500])
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
