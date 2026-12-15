#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""USDTIRT swing entry: limit buy at ask -> fill-wait -> OCO sell (TP/SL via exchange)."""
import json, os, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from nbx import req, depth

HERE = os.path.dirname(os.path.abspath(__file__))
BUDGET_RLS = 2_000_000        # spend cap for this test trade
TP_PCT = 1.022                # take-profit +2.2%
SL_PCT = 0.990                # stop trigger -1.0%
SLIMIT_PCT = 0.985            # stop-limit price -1.5% band edge
FILL_WAIT = 45


def r50(x):
    return int(round(x / 50.0) * 50)


def amt2(x):
    return int(x * 100) / 100.0


def order_status(oid):
    c, r = req("POST", "/market/orders/status", json.dumps({"id": int(oid)}, separators=(",", ":")))
    if c == 200 and r.get("status") == "ok":
        return r.get("order", {})
    return None


def main():
    bids, asks = depth("USDTIRT", 3)
    entry = asks[0][0]
    amount = amt2(BUDGET_RLS / entry)
    if amount < 0.05:
        print(json.dumps({"abort": "amount too small", "entry": entry}))
        return
    body = {"type": "buy", "srcCurrency": "usdt", "dstCurrency": "rls",
            "amount": "%.2f" % amount, "price": str(r50(entry)),
            "execution": "limit", "clientOrderId": "mb-%d" % int(time.time() * 1000)}
    c, r = req("POST", "/market/orders/add", json.dumps(body, separators=(",", ":")))
    print("BUY add:", c, json.dumps(r, ensure_ascii=False)[:400])
    o = r.get("order")
    oid = o.get("id") if isinstance(o, dict) else (o or r.get("id"))
    if c != 200 or r.get("status") != "ok":
        code = r.get("code") or ""
        if code == "MarketClosed":
            print("RETRY: MarketClosed (USDTIRT closed 21:00-09:00 Tehran)")
        else:
            print(json.dumps({"abort": "buy rejected", "code": code}))
        return
    filled = False
    st = None
    for _ in range(FILL_WAIT // 3):
        time.sleep(3)
        st = order_status(oid)
        if not st:
            continue
        if st.get("status") == "Done":
            filled = True
            break
        if st.get("status") in ("Canceled", "Expired"):
            break
    if not filled:
        cc, cr = req("POST", "/market/orders/update-status",
                     json.dumps({"order": int(oid), "status": "canceled"}, separators=(",", ":")))
        print("cancel:", cc, json.dumps(cr, ensure_ascii=False)[:200])
        st = order_status(oid) or st or {}
    matched = float(st.get("matchedAmount") or 0)
    avg = float(st.get("averagePrice") or entry)
    print("buy final status:", st.get("status"), "matched:", matched, "avg:", avg)
    if matched <= 0:
        print(json.dumps({"abort": "nothing filled"}))
        return
    # how much USDT do we actually hold?
    c, r = req("POST", "/users/wallets/list", "{}")
    usdt = 0.0
    for w in (r.get("wallets") or []):
        if w.get("currency") == "usdt":
            usdt = float(w.get("activeBalance") or 0)
    sell_amt = amt2(usdt)
    if sell_amt <= 0:
        print(json.dumps({"abort": "no usdt to sell", "usdt": usdt}))
        return
    tp = r50(avg * TP_PCT)
    stop = r50(avg * SL_PCT)
    slimit = r50(avg * SLIMIT_PCT)
    oco_body = {"type": "sell", "srcCurrency": "usdt", "dstCurrency": "rls",
                "amount": "%.2f" % sell_amt, "price": str(tp), "execution": "limit",
                "mode": "oco", "stopPrice": str(stop), "stopLimitPrice": str(slimit),
                "clientOrderId": "mb-%d" % int(time.time() * 1000)}
    c, r = req("POST", "/market/orders/add", json.dumps(oco_body, separators=(",", ":")))
    print("OCO sell add:", c, json.dumps(r, ensure_ascii=False)[:500])
    if c != 200 or r.get("status") != "ok":
        # fallback 1: plain limit TP sell
        fb = {k: oco_body[k] for k in ("type", "srcCurrency", "dstCurrency", "amount", "execution", "clientOrderId")}
        fb["price"] = str(tp)
        fb["clientOrderId"] = "mb-%d" % int(time.time() * 1000)
        c2, r2 = req("POST", "/market/orders/add", json.dumps(fb, separators=(",", ":")))
        print("FALLBACK limit-TP:", c2, json.dumps(r2, ensure_ascii=False)[:300])
        if c2 == 200 and r2.get("status") == "ok":
            # fallback 2: stop_market SL
            sm = {k: fb[k] for k in ("type", "srcCurrency", "dstCurrency", "amount", "execution", "clientOrderId")}
            sm["execution"] = "stop_market"
            sm["stopPrice"] = str(stop)
            sm["clientOrderId"] = "mb-%d" % int(time.time() * 1000)
            c3, r3 = req("POST", "/market/orders/add", json.dumps(sm, separators=(",", ":")))
            print("FALLBACK stop-market-SL:", c3, json.dumps(r3, ensure_ascii=False)[:300])
            r = r2 if (c3 != 200 or r3.get("status") != "ok") else r2
        else:
            r = r2
    rec = {"ts": time.strftime("%F %T"), "market": "USDTIRT", "side": "long",
           "buy_order_id": oid, "buy_status": st.get("status"), "matched_usdt": matched,
           "avg_entry_rls": avg, "tp_rls": tp, "stop_rls": stop, "stop_limit_rls": slimit,
           "sell_amount_usdt": sell_amt, "oco_resp_status": r.get("status"),
           "oco_order_id": (r.get("order") if isinstance(r.get("order"), (int, str)) else None), "oco_code": r.get("code")}
    with open(os.path.join(HERE, "trades.jsonl"), "a") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    print("TRADE RECORD:", json.dumps(rec, ensure_ascii=False))


if __name__ == "__main__":
    main()
