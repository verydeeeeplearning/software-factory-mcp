CREATE TABLE notification_recipients (
    recipient_id TEXT PRIMARY KEY, config_digest TEXT NOT NULL,
    start_event_id INTEGER NOT NULL, registered_at REAL NOT NULL
);
CREATE TABLE deliveries (
    event_id INTEGER NOT NULL REFERENCES outbox(event_id),
    recipient_id TEXT NOT NULL REFERENCES notification_recipients(recipient_id),
    status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at REAL NOT NULL, delivered_at REAL, error_code TEXT,
    PRIMARY KEY(event_id, recipient_id)
);
PRAGMA user_version = 4;
