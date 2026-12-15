#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Nobitex market snapshot pipeline (market_bot-daily).

Collects public market data + account snapshot from apiv2.nobitex.ir and writes
nobitex_snapshot.json (chmod 600) in the same directory. stdlib + system cryptography.
"""
import json, os, sys, time, datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from nbx import req, pub_get, depth

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "nobitex_snapshot.json")

STATS_SRC = ["usdt", "btc", "eth", "sol", "trx", "doge", "xrp", "not", "ada", "link"]
DEPTH_PAIRS = ["USDTIRT", "BTCIRT", "ETHIRT"]
UDF_PAIRS = ["usdtirt", "btcirt", "ethirt", "solirt", "dogeirt"]  # lowercase: WAF 403 on USDTIRT


def ema(vals, n=20):
    if not vals:
        return None
    n = min(n, len(vals))
    e = sum(vals[:n]) / n
    k = 2.0 / (n + 1)
    for v in vals[n:]:
        e = v * k + e * (1 - k)
    return e


def momentum(closes):
    if len(closes) < 8:
        return None
    last = closes[-1]
    e = ema(closes)

    def chg(ago):
        if len(closes) < ago:
            return None
        return round((last / closes[-ago] - 1) * 100, 2)

    return {"last": last, "chg_1h": chg(2), "chg_6h": chg(7), "chg_24h": chg(25),
            "above_ema20": bool(e is not None and last > e),
            "dist_from_72h_high_pct": round((last / max(closes) - 1) * 100, 2)}


def fetch_public():
    pub = {"stats": {}, "depth_top5": {}, "momentum_1h": {}, "errors": []}
    try:
        s = pub_get("/market/stats?srcCurrency=%s&dstCurrency=rls" % ",".join(STATS_SRC))
        for k, v in (s.get("stats") or {}).items():
            kk = k.replace("-", "").upper()
            pub["stats"][kk] = {f: v.get(f) for f in
                                ("bestSell", "bestBuy", "latest", "dayChange", "dayLow", "dayHigh", "volumeSrc")}
    except Exception as e:
        pub["errors"].append("stats: %r" % e)
    for p in DEPTH_PAIRS:
        try:
            bids, asks = depth(p, 5)
            pub["depth_top5"][p] = {"bids": bids, "asks": asks}
        except Exception as e:
            pub["errors"].append("depth %s: %r" % (p, e))
    now = int(time.time())
    for p in UDF_PAIRS:
        try:
            u = pub_get("/market/udf/history?symbol=%s&resolution=60&from=%d&to=%d" % (p, now - 72 * 3600, now))
            closes = [float(x) for x in (u.get("c") or []) if x is not None]
            if closes:
                m = momentum(closes)
                if m:
                    pub["momentum_1h"][p.upper()] = m
        except Exception as e:
            pub["errors"].append("udf %s: %r" % (p, e))
    # fallback: derive short momentum from daily stats when udf has no data (e.g., USDTIRT)
    for pair, key in (("USDTIRT", "USDTRLS"), ("BTCIRT", "BTCRLS"), ("ETHIRT", "ETHRLS"),
                      ("SOLIRT", "SOLRLS"), ("DOGEIRT", "DOGERLS")):
        if pair in pub["momentum_1h"] or key not in pub["stats"]:
            continue
        v = pub["stats"][key]
        try:
            lo, hi, last = float(v["dayLow"]), float(v["dayHigh"]), float(v["latest"])
            pub["momentum_1h"][pair] = {
                "last": last, "chg_24h": float(v.get("dayChange") or 0),
                "pos_in_day_range_pct": round((last - lo) / (hi - lo) * 100, 1) if hi > lo else None,
                "note": "from daily stats (udf unavailable)"}
        except Exception:
            pass
    return pub


def fetch_account():
    acc = {"wallets_nonzero": [], "open_orders": [], "errors": []}
    c, r = req("POST", "/users/wallets/list", "{}")
    if c == 200 and r.get("status") == "ok":
        for w in r.get("wallets", []):
            try:
                bal = float(w.get("balance") or 0)
            except Exception:
                bal = 0
            if bal > 0:
                item = {"currency": w.get("currency"), "balance": bal,
                        "active": float(w.get("activeBalance") or 0),
                        "blocked": float(w.get("blockedBalance") or 0)}
                if w.get("currency") == "rls":
                    item["toman"] = round(bal / 10.0, 2)
                acc["wallets_nonzero"].append(item)
    else:
        acc["errors"].append("wallets: %s %s" % (c, json.dumps(r, ensure_ascii=False)[:200]))
    c, r = req("GET", "/market/orders/list")
    if c == 200 and r.get("status") == "ok":
        for o in r.get("orders", []):
            acc["open_orders"].append({k: o.get(k) for k in
                                       ("id", "type", "srcCurrency", "dstCurrency", "price", "amount",
                                        "matchedAmount", "status", "execution", "clientOrderId") if k in o})
    else:
        acc["errors"].append("orders: %s %s" % (c, json.dumps(r, ensure_ascii=False)[:200]))
    return acc


def main():
    snap = {"generated_at_utc": datetime.datetime.utcnow().isoformat() + "Z",
            "api_base": "https://apiv2.nobitex.ir",
            "market": fetch_public(),
            "account": fetch_account()}
    with open(OUT, "w") as f:
        json.dump(snap, f, ensure_ascii=False, indent=1)
    os.chmod(OUT, 0o600)
    nerr = len(snap["market"]["errors"]) + len(snap["account"]["errors"])
    print("snapshot written: %s (%d bytes) errors=%d" % (OUT, os.path.getsize(OUT), nerr))


if __name__ == "__main__":
    main()
