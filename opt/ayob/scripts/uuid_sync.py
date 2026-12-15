#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""پروویژنر مرکزی uuid ها روی گیت ایران + آلمان — v2

--one UUID   فقط همین uuid را پرووژن کن
--sync       همه Subscription های ACTIVE/TRIAL فروشگاه + extra_uuids.txt
(ایده‌پوتنت: uuid موجود دست‌نخورده می‌ماند؛ xray فقط با تغییر واقعی ری‌استارت می‌شود)

تغییرات v2:
  ۱) تطبیق گیت‌های ایران با «تگ» به‌جای پورت (بعد از مهاجرت به nginx SNI router،
     گیت اصلی روی 9443 است — چک پورت 443 دیگر گیت را پیدا نمی‌کرد!)
  ۲) زنجیرهٔ مستقیم ایران→آلمان برای همهٔ کاربران (الگوی identity مثل fr):
     de_uuid = uuid5("ayob-de:" + main_uuid) با ایمیل <p8>@de.ir
     → بالانسر dechainlb-<p8> → خروجی dechain-<p8>-a (DE مستقیم، uuid اصلی)
  ۳) batch: همهٔ تغییرات یک‌جا → یک تست → یک ری‌استارت (به‌جای ری‌استارت به‌ازای هر کاربر)
"""
import copy, json, os, sqlite3, subprocess, sys, time
import uuid as uuidlib

IR_CFG = "/opt/ayob/xray/config/config.json"
XRAY_BIN = "/opt/ayob/xray/bin/xray"
DE_SSH = ["ssh", "-o", "StrictHostKeyChecking=no", "-o", "ConnectTimeout=10",
          "-o", "BatchMode=yes", "root@153.76.112.200"]
DE_CFG = "/usr/local/etc/xray/config.json"
DB = "/opt/avang/data/app.db"
EXTRA = "/opt/ayob/sub/extra_uuids.txt"
LOG = "/opt/ayob/sub/uuid_sync.log"

IR_GATE_TAGS = ("inbound-reality",)  # 2026-12-04: فرانسه حذف شد
DE_EXIT = {"address": "153.76.112.200", "port": 443, "sni": "www.samsung.com",
           "pbk": "yRr7iUyrSX1gkmKRFoFx7pFGiVMlNwd0_qeU9-jgJB8", "sid": "f70e5f31"}


def log(msg):
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {msg}"
    print(line, flush=True)
    try:
        with open(LOG, "a") as f: f.write(line + "\n")
    except Exception:
        pass


def de_uuid_of(u):
    return str(uuidlib.uuid5(uuidlib.NAMESPACE_URL, "ayob-de:" + u))


# ---------------- IR ----------------
def ir_load():
    return json.load(open(IR_CFG))


def ir_save(d):
    tmp = IR_CFG + ".tmp"
    json.dump(d, open(tmp, "w"), indent=1)
    os.replace(tmp, IR_CFG)


def ir_has_uuid(d, u):
    for ib in d.get("inbounds", []):
        for cl in ib.get("settings", {}).get("clients", []):
            if cl.get("id") == u:
                return True
    return False


def ir_add_uuid(d, u):
    """کلاینت روی هر دو گیت + زنجیرهٔ TR (بالانسر فعلی) + قانون روتینگ — ایده‌پوتنت"""
    changed = []
    email = u + "@user.ir"
    for ib in d.get("inbounds", []):
        if ib.get("tag") in IR_GATE_TAGS:
            cls = ib["settings"]["clients"]
            if not any(c.get("id") == u for c in cls):
                cls.append({"id": u, "flow": "xtls-rprx-vision", "email": email, "level": 0})
                changed.append(ib.get("tag"))
    if not any(ob.get("tag") == f"chain-{u[:8]}-a" for ob in d.get("outbounds", [])):
        src = next((ob for ob in d["outbounds"] if ob.get("tag") == "chain-3c63ffcc-a"), None)
        if src:
            ch = copy.deepcopy(src)
            ch["tag"] = f"chain-{u[:8]}-a"
            vn = ch["settings"]["vnext"][0]
            vn["address"] = DE_EXIT["address"]
            vn["port"] = DE_EXIT["port"]
            usr = vn["users"][0]
            usr["id"] = u
            if "email" in usr: usr["email"] = u[:8] + "@de.exit"
            rs = ch["streamSettings"]["realitySettings"]
            rs["serverName"] = DE_EXIT["sni"]
            rs["publicKey"] = DE_EXIT["pbk"]
            rs["shortId"] = DE_EXIT["sid"]
            d["outbounds"].append(ch)
            changed.append(ch["tag"])
    if not any(json.dumps(r).find(email) >= 0 for r in d.get("routing", {}).get("rules", [])):
        d.setdefault("routing", {}).setdefault("rules", []).insert(
            3, {"type": "field", "user": [email], "outboundTag": f"chain-{u[:8]}-a"})
        changed.append("rule")
    return changed


def dechain_add(d, u):
    """زنجیرهٔ مستقیم ایران→آلمان با هویت de (مثل الگوی fr) — ایده‌پوتنت"""
    changed = []
    du = de_uuid_of(u)
    email = u[:8] + "@de.ir"
    for ib in d.get("inbounds", []):
        if ib.get("tag") in IR_GATE_TAGS:
            cls = ib["settings"]["clients"]
            if not any(c.get("id") == du for c in cls):
                cls.append({"id": du, "flow": "xtls-rprx-vision", "email": email, "level": 0})
                changed.append(ib.get("tag") + ":de")
    if not any(ob.get("tag") == f"dechain-{u[:8]}-a" for ob in d.get("outbounds", [])):
        src = next((ob for ob in d["outbounds"] if ob.get("tag") == "chain-3c63ffcc-a"), None)
        if src:
            ch = copy.deepcopy(src)
            ch["tag"] = f"dechain-{u[:8]}-a"
            vn = ch["settings"]["vnext"][0]
            vn["address"] = DE_EXIT["address"]
            vn["port"] = DE_EXIT["port"]
            usr = vn["users"][0]
            usr["id"] = u              # آلمان uuid اصلی را می‌شناسد
            if "email" in usr: usr["email"] = u[:8] + "@de.exit"
            rs = ch["streamSettings"]["realitySettings"]
            rs["serverName"] = DE_EXIT["sni"]
            rs["publicKey"] = DE_EXIT["pbk"]
            rs["shortId"] = DE_EXIT["sid"]
            d["outbounds"].append(ch)
            changed.append(ch["tag"])
    bals = d.setdefault("routing", {}).setdefault("balancers", [])
    if not any(b.get("tag") == f"dechainlb-{u[:8]}" for b in bals):
        bals.append({"tag": f"dechainlb-{u[:8]}", "selector": [f"dechain-{u[:8]}-"],
                     "strategy": {"type": "leastLoad"}, "fallbackTag": f"dechain-{u[:8]}-a"})
        changed.append(f"dechainlb-{u[:8]}")
    # اصلاح قانون‌های قدیمی: ارجاع به بالانسر باید balancerTag باشد نه outboundTag
    for r in d.get("routing", {}).get("rules", []):
        if "@de.ir" in json.dumps(r) and "outboundTag" in r and "balancerTag" not in r:
            r["balancerTag"] = r.pop("outboundTag")
            changed.append("de-rule-fix-balancerTag")
    if not any(json.dumps(r).find(email) >= 0 for r in d.get("routing", {}).get("rules", [])):
        d.setdefault("routing", {}).setdefault("rules", []).insert(
            3, {"type": "field", "user": [email], "balancerTag": f"dechainlb-{u[:8]}"})
        changed.append("de-rule")
    bo = d.get("burstObservatory")
    if isinstance(bo, dict):
        subj = set(bo.get("subjectSelector") or [])
        if "dechain-" not in subj:
            subj.add("dechain-")
            bo["subjectSelector"] = sorted(subj)
            changed.append("obs:dechain-")
    return changed


# ---------------- DE ----------------
def de_has_and_add(u):
    """config آلمان را می‌گیرد، اضافه می‌کند، برمی‌گرداند و ری‌استارت می‌کند"""
    p = subprocess.run(DE_SSH + [f"cat {DE_CFG}"], capture_output=True, text=True, timeout=60)
    if p.returncode != 0:
        log(f"DE read FAIL: {p.stderr[:120]}")
        return []
    d = json.loads(p.stdout)
    cl = d["inbounds"][0]["settings"]["clients"]
    if any(c.get("id") == u for c in cl):
        return []
    cl.append({"id": u, "flow": "xtls-rprx-vision", "email": u[:8] + "@de.exit"})
    newcfg = json.dumps(d, indent=2)
    p2 = subprocess.run(DE_SSH + [f"cat > {DE_CFG}"], input=newcfg,
                        capture_output=True, text=True, timeout=60)
    if p2.returncode != 0:
        log(f"DE write FAIL: {p2.stderr[:120]}")
        return []
    p3 = subprocess.run(DE_SSH + [
        f"/usr/local/bin/xray -test -config {DE_CFG} >/dev/null 2>&1 && systemctl restart xray && echo DE-OK"],
        capture_output=True, text=True, timeout=90)
    ok = "DE-OK" in p3.stdout
    log(f"DE add {u[:8]}.. restart={ok}")
    return ["de-client"] if ok else []


# ---------------- اصلی ----------------
def ir_apply(d, changed):
    """ذخیره + تست + یک ری‌استارت برای مجموعهٔ تغییرات"""
    if not changed:
        return True
    # 2026-12-04: فرانسه حذف شد — ضد رقابت با پوش TR: هر بقایای FR قبل از ذخیره پاک می‌شود
    d["inbounds"] = [i for i in d.get("inbounds", []) if "fr" not in str(i.get("tag", "")).lower()]
    for _ib in d["inbounds"]:
        _cl = _ib.get("settings", {}).get("clients", [])
        if _cl:
            _ib["settings"]["clients"] = [c for c in _cl if not str(c.get("email", "")).endswith("@fr.ir")]
    d["outbounds"] = [o for o in d.get("outbounds", []) if "fr" not in str(o.get("tag", "")).lower()]
    _rt = d.setdefault("routing", {})
    _rt["balancers"] = [b for b in _rt.get("balancers", []) if "fr" not in str(b.get("tag", "")).lower()]
    _kept = []
    for _r in d.get("routing", {}).get("rules", []):
        _s = json.dumps(_r)
        if "frchain" in _s or "inbound-reality-fr" in _s:
            continue
        _it = _r.get("inboundTag")
        if isinstance(_it, list) and "inbound-reality-fr" in _it:
            _it2 = [x for x in _it if x != "inbound-reality-fr"]
            if not _it2:
                continue
            _r["inboundTag"] = _it2
        _kept.append(_r)
    d.setdefault("routing", {})["rules"] = _kept
    _obs = d.get("burstObservatory")
    if isinstance(_obs, dict):
        _sel = _obs.get("subjectSelector")
        if isinstance(_sel, list):
            _obs["subjectSelector"] = [x for x in _sel if "frchain" not in str(x)]
    ir_save(d)
    t = subprocess.run([XRAY_BIN, "-test", "-config", IR_CFG],
                       capture_output=True, text=True, timeout=60)
    if "Configuration OK" not in (t.stdout + t.stderr):
        log(f"IR TEST FAIL: {(t.stdout + t.stderr)[-200:]}")
        return False
    subprocess.run(["systemctl", "restart", "xray"], capture_output=True, timeout=60)
    log(f"IR applied {len(changed)} changes; xray restarted")
    return True


def provision_one(u):
    d = ir_load()
    changed = ir_add_uuid(d, u)
    changed += dechain_add(d, u)
    ok = ir_apply(d, changed)
    if ok and any(c in IR_GATE_TAGS for c in changed):
        de_has_and_add(u)   # کاربر تازه روی گیت اضافه شد → سمت آلمان هم پرووژن شود
    return ok


def needed_uuids():
    out = []
    try:
        db = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=10)
        for (u,) in db.execute(
                "select subUuid from Subscription where status in ('ACTIVE','TRIAL')"):
            if u: out.append(u)
        db.close()
    except Exception as e:
        log(f"DB read FAIL {e}")
    try:
        for line in open(EXTRA):
            line = line.strip()
            if line and not line.startswith("#"):
                out.append(line)
    except FileNotFoundError:
        pass
    seen, uniq = set(), []
    blocked = panel_blocked_uuids()
    for u in out:
        if u.lower() in blocked:
            log(f"skip blocked-in-panel {u[:8]}..")
            continue
        if u not in seen:
            seen.add(u); uniq.append(u)
    return uniq


def sync():
    users = needed_uuids()
    d = ir_load()
    changed = []
    new_on_ir = []
    for u in users:
        before = ir_has_uuid(d, u)
        changed += ir_add_uuid(d, u)
        changed += dechain_add(d, u)
        if not before:
            new_on_ir.append(u)
    ok = ir_apply(d, changed)
    for u in new_on_ir:
        de_has_and_add(u)
    if not changed:
        log(f"sync: needed={len(users)} nothing to do")
    return ok


def panel_blocked_uuids():
    """uuid های بلاک‌شده در پنل مدیریت (از مسیر شیم محلی) — این‌ها دیگر به گیت برنمی‌گردند
    تا قطع سهمیه توسط پنل ماندگار شود و جنگ uuid_sync/push_iran تمام شود."""
    try:
        import ssl as _ssl, urllib.request as _ur, json as _j
        env = {}
        for line in open("/opt/avang/env"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()
        ctx = _ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = _ssl.CERT_NONE
        base = "https://127.0.0.1:18443"
        data = _j.dumps({"username": env.get("PANEL_ADMIN_USER", ""),
                         "password": env.get("PANEL_ADMIN_PASS", "")}).encode()
        req = _ur.Request(base + "/api/login", data=data,
                          headers={"Content-Type": "application/json"})
        tok = _j.load(_ur.urlopen(req, timeout=8, context=ctx)).get("access_token", "")
        req2 = _ur.Request(base + "/api/users", headers={"Authorization": "Bearer " + tok})
        users = _j.load(_ur.urlopen(req2, timeout=8, context=ctx)).get("users", [])
        blocked = {str(u.get("uuid", "")).lower() for u in users
                   if str(u.get("status", "")).lower() == "blocked"}
        return blocked
    except Exception as e:
        log(f"panel check FAIL {e}")
        return set()


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "--one":
        ok = provision_one(sys.argv[2].strip().lower())
        sys.exit(0 if ok else 1)
    else:
        sync()
