-- HomoBench Arena v0.3 D1 migration: GitHub OAuth users, author stamping,
-- coding test counts/timeout metadata, Turing blind PK votes, and Tea offerings.

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS users (
  github_id TEXT PRIMARY KEY,
  github_login TEXT NOT NULL UNIQUE,
  avatar_url TEXT NOT NULL,
  profile_url TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

ALTER TABLE submissions ADD COLUMN author_github_login TEXT;
ALTER TABLE submissions ADD COLUMN author_avatar_url TEXT;
ALTER TABLE submissions ADD COLUMN author_profile_url TEXT;

-- Rebuild entries table to expand track_kind CHECK to include 'turing' and add
-- v0.3 columns (passed_tests, total_tests, timed_out, author_github_*).
-- Note: no other table holds a foreign key referencing entries.
CREATE TABLE IF NOT EXISTS entries_v3 (
  entry_id TEXT PRIMARY KEY,
  submission_id TEXT NOT NULL REFERENCES submissions(id) ON DELETE CASCADE,
  track_id TEXT NOT NULL,
  track_kind TEXT NOT NULL CHECK (track_kind IN ('coding', 'review', 'turing')),
  recipe_id TEXT NOT NULL,
  recipe_fingerprint TEXT NOT NULL,
  topology TEXT NOT NULL,
  harnesses_json TEXT NOT NULL,
  models_json TEXT NOT NULL,
  trust_tier TEXT NOT NULL CHECK (trust_tier IN ('pending', 'diff-verified', 'official', 'rejected')),
  pass_rate REAL NOT NULL,
  wall_seconds REAL NOT NULL,
  estimated_total_usd REAL,
  passed_tests INTEGER,
  total_tests INTEGER,
  timed_out INTEGER NOT NULL DEFAULT 0,
  author_github_login TEXT,
  author_avatar_url TEXT,
  author_profile_url TEXT,
  payload_json TEXT NOT NULL
);

INSERT INTO entries_v3 (
  entry_id,
  submission_id,
  track_id,
  track_kind,
  recipe_id,
  recipe_fingerprint,
  topology,
  harnesses_json,
  models_json,
  trust_tier,
  pass_rate,
  wall_seconds,
  estimated_total_usd,
  passed_tests,
  total_tests,
  timed_out,
  author_github_login,
  author_avatar_url,
  author_profile_url,
  payload_json
)
SELECT
  entry_id,
  submission_id,
  track_id,
  track_kind,
  recipe_id,
  recipe_fingerprint,
  topology,
  harnesses_json,
  models_json,
  trust_tier,
  pass_rate,
  wall_seconds,
  estimated_total_usd,
  NULL,
  NULL,
  0,
  NULL,
  NULL,
  NULL,
  payload_json
FROM entries;

DROP TABLE entries;
ALTER TABLE entries_v3 RENAME TO entries;

CREATE INDEX IF NOT EXISTS idx_entries_submission_id
  ON entries(submission_id);

CREATE INDEX IF NOT EXISTS idx_entries_track_tier
  ON entries(track_id, trust_tier);

CREATE INDEX IF NOT EXISTS idx_entries_topology
  ON entries(topology);

CREATE INDEX IF NOT EXISTS idx_entries_recipe_fingerprint
  ON entries(recipe_fingerprint);

CREATE TABLE IF NOT EXISTS turing_votes (
  id TEXT PRIMARY KEY,
  scene_id TEXT NOT NULL,
  left_entry_id TEXT NOT NULL,
  right_entry_id TEXT NOT NULL,
  winner_entry_id TEXT NOT NULL,
  voter_key TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_turing_votes_scene_winner
  ON turing_votes(scene_id, winner_entry_id);

CREATE TABLE IF NOT EXISTS tea_offerings (
  target_key TEXT PRIMARY KEY,
  count INTEGER NOT NULL DEFAULT 0,
  updated_at TEXT NOT NULL
);
