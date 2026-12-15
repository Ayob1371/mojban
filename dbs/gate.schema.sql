BEGIN TRANSACTION;
CREATE TABLE codes(
        code TEXT PRIMARY KEY, uid TEXT NOT NULL,
        created_at INTEGER, expires_at INTEGER,
        used INTEGER DEFAULT 0, used_at INTEGER, tg_id INTEGER);
CREATE TABLE events(
        ts INTEGER, kind TEXT, uid TEXT, ip TEXT, detail TEXT);
CREATE TABLE fp_grants(
        uid TEXT PRIMARY KEY, fp TEXT, cls TEXT, ip TEXT, ts INTEGER);
CREATE TABLE grants(
        uid TEXT PRIMARY KEY, tg_id INTEGER, ip TEXT, ts INTEGER);
CREATE TABLE ip_log(
        ip TEXT, uid TEXT, ts INTEGER);
CREATE TABLE nonces(
        nonce TEXT PRIMARY KEY, fp TEXT, cls TEXT,
        ua TEXT, ua_hdr TEXT, ip TEXT,
        created INTEGER, used INTEGER DEFAULT 0, used_uid TEXT);
CREATE TABLE pageviews(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts INTEGER NOT NULL,
        ip TEXT NOT NULL,
        ua TEXT DEFAULT '',
        ref TEXT DEFAULT '',
        path TEXT DEFAULT '/');
CREATE TABLE tg_links(
        tg_id INTEGER PRIMARY KEY, tg_username TEXT,
        uid TEXT NOT NULL UNIQUE, created_at INTEGER);
CREATE TABLE whitelist(
        uid TEXT PRIMARY KEY, note TEXT, ts INTEGER);
CREATE INDEX codes_uid ON codes(uid);
CREATE INDEX ip_log_ip ON ip_log(ip, ts);
CREATE INDEX fp_grants_fp ON fp_grants(fp);
CREATE INDEX fp_grants_cls_ip ON fp_grants(cls, ip);
CREATE INDEX events_ts ON events(ts);
CREATE INDEX idx_pv_ts ON pageviews(ts);
COMMIT;
