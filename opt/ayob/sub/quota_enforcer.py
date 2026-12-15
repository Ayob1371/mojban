#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
quota_enforcer.py — قطع‌کن خودکار سهمیه موج‌بان (روی گیت ایران) — نسخه نهایی.

هر ۱۰ ثانیه:
  ۱) مصرف لحظه‌ای از stats API چهار پردازه: IR:10085, TR:10085, TR:10086(کلون), DE:10085
     — فقط TR/DE در حسابداری مصرف (ترافیک همان‌جا egress می‌شود؛ IR فقط نقطه ورود است)
  ۲) دلتاها در ledger دائمی (sqlite) انباشته؛ مقاوم به ری‌استارت xray
  ۳) usedBytes در app.db به‌روز می‌شود (نمایش زنده مصرف در سایت)
  ۴) مصرف >= سهمیه یا انقضا → snapshot کلاینت‌ها + rmu از همه inbound ها (قطع آنی، بدون ری‌استارت)
  ۵) تمدید (سهمیه > مصرف) → adu بازگرداندن دقیق همان کلاینت‌ها از snapshot

Dry-run: فایل /opt/ayob/sub/enforcer_dryrun موجود باشد. تست یک‌سیکل: --once
"""
import json, os, sqlite3, subprocess, shlex, sys, time, logging, copy, threading

CYCLE = 10
APP_DB = '/opt/avang/data/app.db'
LEDGER = '/opt/ayob/sub/quota_ledger.db'
STATE = '/opt/ayob/sub/enforcer_state.json'
LOG = '/opt/ayob/sub/enforcer.log'
XRAY_IR = '/opt/ayob/xray/bin/xray'
DRYRUN = os.path.exists('/opt/ayob/sub/enforcer_dryrun')

SSH_TR = ['ssh', '-i', '/root/.ssh/avang_rev', '-o', 'BatchMode=yes',
          '-o', 'StrictHostKeyChecking=accept-new', '-o', 'ConnectTimeout=10', 'root@64.49.13.130']
SSH_DE = ['ssh', '-i', '/root/.ssh/enf_de', '-o', 'BatchMode=yes',
          '-o', 'StrictHostKeyChecking=accept-new', '-o', 'ConnectTimeout=10', 'root@153.76.112.200']

SERVERS = {
    'tr85': {'api': '127.0.0.1:10085', 'bin': '/usr/local/bin/xray', 'ssh': SSH_TR,
             'cfg': '/usr/local/etc/xray/config.json'},
    'tr86': {'api': '127.0.0.1:10086', 'bin': '/usr/local/bin/xray', 'ssh': SSH_TR,
             'cfg': '/opt/ayob/simorgh/xray-clone.json'},
    'de85': {'api': '127.0.0.1:10085', 'bin': '/usr/local/bin/xray', 'ssh': SSH_DE,
             'cfg': '/usr/local/etc/xray/config.json'},
    'ir85': {'api': '127.0.0.1:10085', 'bin': XRAY_IR, 'ssh': None,
             'cfg': '/opt/ayob/xray/config/config.json'},
}
TAGS = {
    'ir85': ['inbound-reality'],
    'tr85': ['inbound-reality', 'inbound-vless', 'inbound-xhttp'],
    'tr86': ['simorgh-clone-tr'],
    'de85': ['inbound-reality'],
}
ACC_SERVERS = ('tr85', 'tr86', 'de85')
INBOUND_BASE = {}  # {srv: {tag: inbound-dict}} — از کانفیگ هر سرور در بوت

logging.basicConfig(level=logging.INFO,
                    format='%(asctime)s %(levelname)s %(message)s',
                    handlers=[logging.FileHandler(LOG), logging.StreamHandler()])
log = logging.getLogger('enforcer')


def _ssh_read(srv, path):
    c = SERVERS[srv]
    if not c['ssh']:
        return open(path).read()
    p = subprocess.run(c['ssh'] + ['cat %s' % shlex.quote(path)], capture_output=True, timeout=30)
    return p.stdout.decode(errors='replace')


def load_inbound_bases():
    for srv in TAGS:
        try:
            c = json.loads(_ssh_read(srv, SERVERS[srv]['cfg']))
            base = {}
            for ib in c.get('inbounds', []):
                if ib.get('tag') in TAGS[srv]:
                    base[ib['tag']] = ib
            INBOUND_BASE[srv] = base
            log.info('inbound base loaded %s: %s', srv, sorted(base))
        except Exception as ex:
            log.warning('inbound base %s failed: %r', srv, ex)


def init_ledger():
    con = sqlite3.connect(LEDGER, timeout=10)
    con.execute('''create table if not exists counters(
        key TEXT PRIMARY KEY, total REAL NOT NULL DEFAULT 0, ts INTEGER)''')
    con.execute('''create table if not exists sub_usage(
        subUuid TEXT PRIMARY KEY, used REAL NOT NULL DEFAULT 0,
        seeded INTEGER NOT NULL DEFAULT 0, cut INTEGER NOT NULL DEFAULT 0,
        updated_at INTEGER)''')
    con.execute('''create table if not exists removed_clients(
        subUuid TEXT, srv TEXT, tag TEXT, email TEXT, client TEXT,
        PRIMARY KEY (subUuid, srv, tag, email))''')
    con.commit()
    return con


def db_subs():
    con = sqlite3.connect('file:%s?mode=ro' % APP_DB, uri=True, timeout=6)
    con.row_factory = sqlite3.Row
    rows = [dict(r) for r in con.execute(
        'select id,userId,name,kind,quotaBytes,usedBytes,subUuid,status,expiresAt from "Subscription"')]
    con.close()
    return rows


def db_write(sub_uuid, used=None, status=None):
    if DRYRUN and status is not None:
        return
    con = sqlite3.connect(APP_DB, timeout=6)
    if used is not None:
        con.execute('update "Subscription" set usedBytes=?, updatedAt=? where id=?',
                    (int(used), int(time.time() * 1000), sub_uuid))
    if status is not None:
        con.execute('update "Subscription" set status=?, updatedAt=? where id=?',
                    (status, int(time.time() * 1000), sub_uuid))
    con.commit()
    con.close()


def run_stats(srv):
    c = SERVERS[srv]
    cmd = [c['bin'], 'api', 'statsquery', '--server=' + c['api'], '-pattern', 'user>>>']
    if c['ssh']:
        cmd = c['ssh'] + [' '.join(shlex.quote(x) for x in cmd)]
    p = subprocess.run(cmd, capture_output=True, timeout=25)
    out = p.stdout.decode(errors='replace')
    k, e = out.find('{'), out.rfind('}')
    if k < 0 or e <= k:
        return None
    try:
        d = json.loads(out[k:e + 1])
    except Exception:
        return None
    res = {}
    for st in d.get('stat', []):
        name = st.get('name', '')
        if '>>>traffic>>>' not in name:
            continue
        parts = name.split('>>>')
        if len(parts) < 4:
            continue
        email, v = parts[1], float(st.get('value', 0) or 0)
        res[email] = res.get(email, 0.0) + v
    return res


def fetch_all():
    out = {}

    def work(s):
        try:
            out[s] = run_stats(s)
        except Exception as ex:
            log.warning('stats %s failed: %r', s, ex)
            out[s] = None

    ths = [threading.Thread(target=work, args=(s,)) for s in SERVERS]
    for t in ths:
        t.start()
    for t in ths:
        t.join(30)
    return out


def snapshot_clients(srv, tag):
    """لیست کلاینت‌های موجود در inbound — خروجی نرمال {email,id,flow}."""
    c = SERVERS[srv]
    cmd = [c['bin'], 'api', 'inbounduser', '--server=' + c['api'], '-tag=' + tag]
    if c['ssh']:
        cmd = c['ssh'] + [' '.join(shlex.quote(x) for x in cmd)]
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=25)
        out = p.stdout.decode(errors='replace')
    except Exception as ex:
        log.warning('inbounduser %s/%s failed: %r', srv, tag, ex)
        return []
    k, e = out.find('{'), out.rfind('}')
    if k < 0 or e <= k:
        return []
    try:
        d = json.loads(out[k:e + 1])
    except Exception:
        return []
    users = d.get('users') if isinstance(d, dict) else d
    res = []
    for u in users or []:
        acc = u.get('account') or {}
        res.append({'email': u.get('email', ''),
                    'id': acc.get('id', ''),
                    'flow': acc.get('flow', '') or ''})
    return res


def rmu(srv, tag, emails):
    c = SERVERS[srv]
    cmd = [c['bin'], 'api', 'rmu', '--server=' + c['api'], '-tag=' + tag] + [e for e in emails if e]
    if c['ssh']:
        cmd = c['ssh'] + [' '.join(shlex.quote(x) for x in cmd)]
    if DRYRUN:
        log.info('[dry] rmu %s/%s %s', srv, tag, emails)
        return True
    p = subprocess.run(cmd, capture_output=True, timeout=25)
    out = (p.stdout.decode(errors='replace') or p.stderr.decode(errors='replace')).strip()[:120]
    log.info('rmu %s/%s %d email(s) -> %s', srv, tag, len(emails), out)
    return True


def adu(srv, tag, clients):
    """افزودن کلاینت‌ها: فرگمنت inbound واقعی از کانفیگ + clients جایگزین."""
    if not clients:
        return
    base = INBOUND_BASE.get(srv, {}).get(tag)
    if base is None:
        load_inbound_bases()
        base = INBOUND_BASE.get(srv, {}).get(tag)
        if base is None:
            log.warning('adu %s/%s: no inbound base', srv, tag)
            return
    frag = copy.deepcopy(base)
    frag['settings'] = frag.get('settings') or {}
    frag['settings']['clients'] = [{'email': cl['email'], 'id': cl['id'],
                                    'flow': cl.get('flow') or '', 'level': 0} for cl in clients]
    frag.pop('sniffing', None)
    payload = json.dumps({'inbounds': [frag]})
    c = SERVERS[srv]
    tmp = '/tmp/enf_adu_%s_%d.json' % (srv, int(time.time() * 1000))
    if c['ssh']:
        hexed = payload.encode().hex()
        inner = 'echo %s | xxd -r -p > %s && %s && rm -f %s' % (
            hexed, tmp,
            ' '.join(shlex.quote(x) for x in [c['bin'], 'api', 'adu', '--server=' + c['api'], tmp]), tmp)
        cmd = c['ssh'] + [inner]
    else:
        open(tmp, 'w').write(payload)
        cmd = [c['bin'], 'api', 'adu', '--server=' + c['api'], tmp]
    if DRYRUN:
        log.info('[dry] adu %s/%s %d client(s)', srv, tag, len(clients))
        return
    p = subprocess.run(cmd, capture_output=True, timeout=25)
    out = (p.stdout.decode(errors='replace') or p.stderr.decode(errors='replace')).strip()[:150]
    log.info('adu %s/%s %d client(s) -> %s', srv, tag, len(clients), out)


def variant_emails(u8, full):
    return {
        'ir85': ['%s@user.ir' % full, '%s@de.ir' % u8],
        'tr85': ['%s@user.ir' % full],
        'tr86': ['%s@user.ir' % full],
        'de85': ['%s@user.ir' % full, '%s@de.exit' % u8],
    }


def find_variants(u8, full):
    found = {}
    for srv, tags in TAGS.items():
        want = set(variant_emails(u8, full)[srv])
        for tag in tags:
            for cl in snapshot_clients(srv, tag):
                em = cl.get('email', '')
                if em in want or em[:8] == u8:
                    found.setdefault((srv, tag), []).append(cl)
    return found


def cut_sub(con, sub, reason):
    u8, full = sub['subUuid'][:8], sub['subUuid']
    log.info('CUT %s [%s] reason=%s used=%.2fGB quota=%.2fGB', s_name(sub), u8, reason,
             (sub.get('_used') or 0) / 2**30, (sub.get('quotaBytes') or 0) / 2**30)
    found = find_variants(u8, full)
    now = int(time.time())
    for (srv, tag), cls in found.items():
        con.execute('delete from removed_clients where subUuid=? and srv=? and tag=?',
                    (sub['id'], srv, tag))
        for cl in cls:
            con.execute('insert or replace into removed_clients values (?,?,?,?,?)',
                        (sub['id'], srv, tag, cl.get('email', ''), json.dumps(cl)))
        emails = [cl.get('email') for cl in cls if cl.get('email')]
        if emails:
            rmu(srv, tag, emails)
    con.execute('update sub_usage set cut=?, updated_at=? where subUuid=?', (1, now, sub['id']))
    db_write(sub['id'], status='EXHAUSTED' if reason == 'quota' else 'EXPIRED')


def restore_sub(con, sub):
    u8 = sub['subUuid'][:8]
    log.info('RESTORE %s [%s] — سهمیه تمدید شد', s_name(sub), u8)
    rows = con.execute('select srv,tag,client from removed_clients where subUuid=?',
                       (sub['id'],)).fetchall()
    grouped = {}
    for srv, tag, cjson in rows:
        try:
            grouped.setdefault((srv, tag), []).append(json.loads(cjson))
        except Exception:
            pass
    for (srv, tag), cls in grouped.items():
        adu(srv, tag, cls)
    con.execute('delete from removed_clients where subUuid=?', (sub['id'],))
    con.execute('update sub_usage set cut=?, updated_at=? where subUuid=?', (0, int(time.time()), sub['id']))
    db_write(sub['id'], status='ACTIVE')


def s_name(s):
    try:
        return '%s — %s' % (s['name'], s['subUuid'][:8])
    except Exception:
        return str(s)


def cycle(con):
    subs = db_subs()
    stats = fetch_all()
    now = int(time.time())

    per_sub_delta = {}
    for srv, emails in stats.items():
        if emails is None:
            continue
        agg = {}
        for em, v in emails.items():
            u8 = em[:8]
            agg[u8] = agg.get(u8, 0.0) + v
        for u8, v in agg.items():
            key = '%s|%s' % (srv, u8)
            row = con.execute('select total from counters where key=?', (key,)).fetchone()
            if row is None:
                con.execute('insert into counters values (?,?,?)', (key, v, now))
                continue
            prev = row[0]
            delta = (v - prev) if v >= prev else v
            if delta > 0:
                per_sub_delta[u8] = per_sub_delta.get(u8, 0.0) + delta
            con.execute('update counters set total=?, ts=? where key=?', (v, now, key))
    con.commit()

    state = {}
    for s in subs:
        u8 = s['subUuid'][:8]
        row = con.execute('select used,seeded,cut from sub_usage where subUuid=?', (s['id'],)).fetchone()
        used = row[0] if row else 0.0
        seeded = row[1] if row else 0
        cut = row[2] if row else 0
        dbused = float(s['usedBytes'] or 0)
        if not seeded:
            used = dbused
            seeded = 1
        elif dbused < used - 500 * 1024 * 1024:
            log.info('ADOPT external reset %s: db=%.2fGB ledger=%.2fGB', u8, dbused / 2**30, used / 2**30)
            used = dbused
        used += per_sub_delta.get(u8, 0.0)
        con.execute('insert or replace into sub_usage values (?,?,?,?,?)',
                    (s['id'], used, seeded, cut, now))
        s['_used'] = used
        s['_cut'] = cut
        db_write(s['id'], used=used)
        state[u8] = {'name': s['name'], 'usedGB': round(used / 2**30, 3),
                     'quotaGB': round((s['quotaBytes'] or 0) / 2**30, 2), 'cut': bool(cut)}
    con.commit()

    nowms = int(time.time() * 1000)
    for s in subs:
        quota = s['quotaBytes'] or 0
        used = s['_used']
        expired = bool(s['expiresAt']) and nowms > s['expiresAt']
        over = quota > 0 and used >= quota
        want = 'EXPIRED' if (expired and not over) else ('EXHAUSTED' if over else 'ACTIVE')
        if want != 'ACTIVE' and not s['_cut']:
            cut_sub(con, s, 'quota' if over else 'expired')
            con.commit()
        elif want == 'ACTIVE' and s['_cut']:
            restore_sub(con, s)
            con.commit()

    tmp = STATE + '.tmp'
    json.dump({'ts': now, 'dryrun': DRYRUN, 'subs': state}, open(tmp, 'w'), ensure_ascii=False, indent=1)
    os.replace(tmp, STATE)


def main():
    con = init_ledger()
    log.info('=== quota_enforcer start (dryrun=%s) ===', DRYRUN)
    load_inbound_bases()
    if '--once' in sys.argv:
        cycle(con)
        log.info('single cycle done')
        return
    while True:
        try:
            cycle(con)
        except Exception:
            log.exception('cycle failed')
        time.sleep(CYCLE)


if __name__ == '__main__':
    main()
