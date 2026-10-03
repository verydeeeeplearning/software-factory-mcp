CREATE TABLE incidents (
    incident_id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(project_id),
    fingerprint TEXT NOT NULL, source TEXT NOT NULL, title TEXT NOT NULL, excerpt TEXT NOT NULL,
    status TEXT NOT NULL, occurrences INTEGER NOT NULL DEFAULT 1, first_seen REAL NOT NULL, last_seen REAL NOT NULL,
    plan_job_id TEXT REFERENCES jobs(job_id), result_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE(project_id, fingerprint)
);
PRAGMA user_version = 7;
