CREATE TABLE IF NOT EXISTS runtime_control (
    key TEXT PRIMARY KEY, value_json TEXT NOT NULL, updated_at REAL NOT NULL
);
INSERT OR IGNORE INTO runtime_control VALUES('dispatch_paused','false',0);
PRAGMA user_version = 2;
