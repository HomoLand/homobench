-- HomoBench Arena v0.2 D1 schema

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS submissions (
  id TEXT PRIMARY KEY,
  bundle_sha256 TEXT NOT NULL,
  author TEXT NOT NULL,
  trust_tier TEXT NOT NULL CHECK (trust_tier IN ('pending', 'diff-verified', 'official', 'rejected')),
  created_at TEXT NOT NULL,
  verified_at TEXT,
  raw_r2_key TEXT NOT NULL,
  bundle_size_bytes INTEGER NOT NULL CHECK (bundle_size_bytes >= 0)
);

CREATE TABLE IF NOT EXISTS entries (
  entry_id TEXT PRIMARY KEY,
  submission_id TEXT NOT NULL REFERENCES submissions(id) ON DELETE CASCADE,
  track_id TEXT NOT NULL,
  track_kind TEXT NOT NULL CHECK (track_kind IN ('coding', 'review')),
  recipe_id TEXT NOT NULL,
  recipe_fingerprint TEXT NOT NULL,
  topology TEXT NOT NULL,
  harnesses_json TEXT NOT NULL,
  models_json TEXT NOT NULL,
  trust_tier TEXT NOT NULL CHECK (trust_tier IN ('pending', 'diff-verified', 'official', 'rejected')),
  pass_rate REAL NOT NULL,
  wall_seconds REAL NOT NULL,
  estimated_total_usd REAL,
  payload_json TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_submissions_trust_tier
  ON submissions(trust_tier);

CREATE INDEX IF NOT EXISTS idx_submissions_created_at
  ON submissions(created_at DESC);

CREATE INDEX IF NOT EXISTS idx_entries_submission_id
  ON entries(submission_id);

CREATE INDEX IF NOT EXISTS idx_entries_track_tier
  ON entries(track_id, trust_tier);

CREATE INDEX IF NOT EXISTS idx_entries_topology
  ON entries(topology);

CREATE INDEX IF NOT EXISTS idx_entries_recipe_fingerprint
  ON entries(recipe_fingerprint);
