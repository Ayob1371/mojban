BEGIN TRANSACTION;
CREATE TABLE messages(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts TEXT NOT NULL DEFAULT (datetime('now')),
        sender TEXT, body TEXT NOT NULL, bodyhash TEXT UNIQUE,
        action TEXT, detail TEXT);
COMMIT;
