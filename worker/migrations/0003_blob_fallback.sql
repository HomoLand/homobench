-- HomoBench v0.3 D1 fallback blob storage for deployments without R2 enabled.
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS submission_blobs (
  submission_id TEXT PRIMARY KEY REFERENCES submissions(id) ON DELETE CASCADE,
  raw_json TEXT NOT NULL,
  created_at TEXT NOT NULL
);
