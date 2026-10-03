ALTER TABLE runs ADD COLUMN scope_json TEXT NOT NULL DEFAULT '[]';
ALTER TABLE approvals ADD COLUMN decision TEXT NOT NULL DEFAULT 'approve';
ALTER TABLE approvals ADD COLUMN decided_at REAL;
PRAGMA user_version = 5;
