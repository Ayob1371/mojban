BEGIN TRANSACTION;
CREATE TABLE counters(
        key TEXT PRIMARY KEY, total REAL NOT NULL DEFAULT 0, ts INTEGER);
CREATE TABLE removed_clients(
        subUuid TEXT, srv TEXT, tag TEXT, email TEXT, client TEXT,
        PRIMARY KEY (subUuid, srv, tag, email));
CREATE TABLE sub_usage(
        subUuid TEXT PRIMARY KEY, used REAL NOT NULL DEFAULT 0,
        seeded INTEGER NOT NULL DEFAULT 0, cut INTEGER NOT NULL DEFAULT 0,
        updated_at INTEGER);
COMMIT;
