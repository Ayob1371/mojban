#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""fix_guard.py — نگهبان فیکس‌های اینستاگرام (موج‌بان) — v1 2026-11-24
تضمین ماندگاری ۵ فیکس در برابر هر بازنویسی کانفیگ (پنل/uuid_sync/دستی):
  IR: 1) رول هویت اصلی mgh24 → balancerTag frchainlb-7117754b
      2) کلاینت fr-variant (2c44d2d7 / 7117754b@fr.ir) روی inbound-reality 9443
      3) اوت‌باند frchain-7117754b-b مستقیم به FR
      4) بالانسر frchainlb-7117754b
      5) رول 7117754b@fr.ir → بالانسر، قبل از رول block مدخل reality
  TR: fr-warp-insta بدون sockopt.dialerProxy (فرسوده/مرده)
  FR: کلاینت tr-insta@relay.local روی 443 + رول → direct قبل از block
ایده‌پوتنت؛ xray فقط با تغییر واقعی ری‌استارت می‌شود.
"""
import json, os, subprocess, time

IR_CFG = "/opt/ayob/xray/config/config.json"
XRAY = "/opt/ayob/xray/bin/xray"
LOG = "/opt/ayob/scripts/fix_guard.log"
SSH_TR = ["ssh", "-o", "StrictHostKeyChecking=no", "-o", "ConnectTimeout=10", "-o", "BatchMode=yes",
          "-i", "/root/.ssh/avang_rev", "root@64.49.13.130"]
SSH_FR = ["ssh", "-o", "StrictHostKeyChecking=no", "-o", "ConnectTimeout=10", "-o", "BatchMode=yes",
          "-i", "/root/.ssh/avang_fr_ir", "root@167.104.216.15"]
MAIN_UUID = "7117754b-361d-4b9d-ad47-7ebac79ced70"
FR_VAR_UUID = "2c44d2d7-8ee0-54e0-9dad-df88c0458601"
INSTA_UUID = "c14379e7-8488-480d-8dce-b340a1b1c4d7"
FR_EXIT = {"address": "167.104.216.15", "port": 443, "sni": "www.samsung.com",
           "pbk": "tELjJb55g3b_XIRMHr4q5ML60Y-by9IsM_WOBYQLWjI", "sid": "d520367b"}


def log(m):
    line = time.strftime("%Y-%m-%dT%H:%M:%S ") + m
    print(line, flush=True)
    try:
        with open(LOG, "a") as f:
            f.write(line + "\n")
    except Exception:
        pass


def block_rule_idx(rules):
    for i, r in enumerate(rules):
        if r.get("inboundTag") == ["inbound-reality"] and r.get("outboundTag") == "block" and not r.get("port"):
            return i
    return None


def fix_ir():
    d = json.load(open(IR_CFG))
    changed = []
    # 1) رول اصلی
    for r in d.get("routing", {}).get("rules", []):
        if r.get("user") == [MAIN_UUID + "@user.ir"] and r.get("outboundTag") == "chain-7117754b-a":
            del r["outboundTag"]
            r["balancerTag"] = "frchainlb-7117754b"
            changed.append("main-rule->frchainlb")
    # 2) کلاینت fr-variant
    for ib in d.get("inbounds", []):
        if ib.get("tag") == "inbound-reality" and ib.get("port") == 9443:
            cls = ib.setdefault("settings", {}).setdefault("clients", [])
            if not any(c.get("id") == FR_VAR_UUID for c in cls):
                cls.append({"id": FR_VAR_UUID, "flow": "xtls-rprx-vision",
                            "email": "7117754b@fr.ir", "level": 0})
                changed.append("fr-client")
    # 3) اوت‌باند مستقیم FR
    if not any(o.get("tag") == "frchain-7117754b-b" for o in d.get("outbounds", [])):
        d["outbounds"].append({
            "tag": "frchain-7117754b-b", "protocol": "vless",
            "settings": {"vnext": [{"address": FR_EXIT["address"], "port": FR_EXIT["port"],
                                    "users": [{"id": MAIN_UUID, "flow": "xtls-rprx-vision",
                                               "encryption": "none", "email": "7117754b@out.fr",
                                               "level": 0}]}]},
            "streamSettings": {"network": "tcp", "security": "reality",
                               "realitySettings": {"serverName": FR_EXIT["sni"], "fingerprint": "chrome",
                                                   "publicKey": FR_EXIT["pbk"], "shortId": FR_EXIT["sid"],
                                                   "spiderX": "/"}}})
        changed.append("frchain-b")
    # 4) بالانسر
    bals = d.setdefault("routing", {}).setdefault("balancers", [])
    if not any(b.get("tag") == "frchainlb-7117754b" for b in bals):
        bals.append({"tag": "frchainlb-7117754b", "selector": ["frchain-7117754b-"],
                     "strategy": {"type": "leastLoad"}, "fallbackTag": "frchain-7117754b-b"})
        changed.append("balancer")
    # 5) رول fr.ir قبل از block
    rules = d.setdefault("routing", {}).setdefault("rules", [])
    idx = next((i for i, r in enumerate(rules) if r.get("user") == ["7117754b@fr.ir"]), None)
    bidx = block_rule_idx(rules)
    if idx is None:
        rules.insert(bidx if bidx is not None else len(rules),
                     {"type": "field", "user": ["7117754b@fr.ir"], "balancerTag": "frchainlb-7117754b"})
        changed.append("fr-rule")
    elif bidx is not None and idx > bidx:
        rules.insert(bidx, rules.pop(idx))
        changed.append("fr-rule-moved")
    if not changed:
        return 0
    tmp = IR_CFG + ".guardtmp"
    json.dump(d, open(tmp, "w"), ensure_ascii=False, indent=1)
    os.replace(tmp, IR_CFG)
    t = subprocess.run([XRAY, "-test", "-config", IR_CFG], capture_output=True, text=True, timeout=60)
    if "Configuration OK" not in (t.stdout + t.stderr):
        log("IR GUARD TEST FAIL: " + (t.stdout + t.stderr)[-160:])
        return -1
    subprocess.run(["systemctl", "restart", "xray"], capture_output=True, timeout=60)
    log("IR guard re-applied: " + ",".join(changed))
    return len(changed)


def ssh_json(cfg_path, ssh):
    p = subprocess.run(ssh + ["cat " + cfg_path], capture_output=True, text=True, timeout=60)
    if p.returncode != 0:
        log("ssh read FAIL: " + p.stderr[:100])
        return None
    try:
        return json.loads(p.stdout)
    except Exception as e:
        log("ssh json FAIL: " + str(e))
        return None


def ssh_write(cfg_path, d, ssh, srv, test_bin="/usr/local/bin/xray"):
    p = subprocess.run(ssh + ["cat > " + cfg_path], input=json.dumps(d, ensure_ascii=False, indent=1),
                       capture_output=True, text=True, timeout=60)
    if p.returncode != 0:
        log(srv + " write FAIL: " + p.stderr[:100])
        return False
    t = subprocess.run(ssh + [test_bin + " -test -config " + cfg_path + " >/dev/null 2>&1 && echo OK"],
                       capture_output=True, text=True, timeout=90)
    if "OK" not in t.stdout:
        log(srv + " GUARD TEST FAIL")
        return False
    r = subprocess.run(ssh + ["systemctl restart xray"], capture_output=True, text=True, timeout=90)
    log(srv + " guard re-applied, restart rc=" + str(r.returncode))
    return True


def fix_tr():
    d = ssh_json("/usr/local/etc/xray/config.json", SSH_TR)
    if not d:
        return 0
    changed = []
    for o in d.get("outbounds", []):
        if o.get("tag") == "fr-warp-insta":
            ss = o.get("streamSettings") or {}
            if "sockopt" in ss:
                del ss["sockopt"]
                changed.append("sockopt-removed")
    if changed and ssh_write("/usr/local/etc/xray/config.json", d, SSH_TR, "TR"):
        return len(changed)
    return 0


def fix_fr():
    d = ssh_json("/opt/ayob/xray/config/config.json", SSH_FR)
    if not d:
        return 0
    changed = []
    for ib in d.get("inbounds", []):
        if ib.get("tag") == "inbound-reality" and ib.get("port") == 443:
            cls = ib.setdefault("settings", {}).setdefault("clients", [])
            if not any(c.get("id") == INSTA_UUID for c in cls):
                cls.append({"id": INSTA_UUID, "flow": "xtls-rprx-vision",
                            "email": "tr-insta@relay.local", "level": 0})
                changed.append("tr-insta-client")
    rules = d.setdefault("routing", {}).setdefault("rules", [])
    idx = next((i for i, r in enumerate(rules) if r.get("user") == ["tr-insta@relay.local"]), None)
    bidx = None
    for i, r in enumerate(rules):
        if r.get("inboundTag") == ["inbound-reality"] and r.get("outboundTag") == "block" and not r.get("port"):
            bidx = i
    if idx is None:
        rules.insert(bidx if bidx is not None else len(rules),
                     {"type": "field", "user": ["tr-insta@relay.local"], "outboundTag": "direct"})
        changed.append("tr-insta-rule")
    else:
        r = rules[idx]
        if r.get("outboundTag") != "direct":
            r["outboundTag"] = "direct"
            changed.append("tr-insta-rule->direct")
        if bidx is not None and idx > bidx:
            rules.insert(bidx, rules.pop(idx))
            changed.append("tr-insta-rule-moved")
    if changed and ssh_write("/opt/ayob/xray/config/config.json", d, SSH_FR, "FR"):
        return len(changed)
    return 0


def main():
    n = 0
    for fn in (fix_ir, fix_tr, fix_fr):
        try:
            r = fn()
            if r < 0:
                log("WARN: " + fn.__name__ + " test failed — تغییرات بازگردانده نشده؛ بررسی دستی لازم")
            else:
                n += r
        except Exception as e:
            log(fn.__name__ + " EXC: " + str(e)[:150])
    if n == 0:
        log("guard: all invariants OK")
    else:
        log("guard: %d fix(es) re-applied" % n)


if __name__ == "__main__":
    main()
