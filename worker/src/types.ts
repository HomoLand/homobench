/**
 * Strict TypeScript contracts for HomoBench Arena v0.3 Cloudflare Worker.
 * Matches SPEC_ARENA.md Section 5/6 and SPEC_V3.md upgrades.
 */

export type TrustTier = "pending" | "diff-verified" | "official" | "rejected";
export type FinalTrustTier = "diff-verified" | "official" | "rejected";
export type TrackKind = "coding" | "review" | "turing";

export interface AuthenticatedUser {
  github_id: string;
  github_login: string;
  avatar_url: string;
  profile_url: string;
}

export interface TrackInfo {
  id: string;
  title: string;
  kind: TrackKind;
}

export interface NodeSpec {
  harness: string;
  model: string;
  effort?: string | null;
  extra_args?: string[];
  command_template?: string[];
}

export interface RecipeSpec {
  schema_version?: number;
  id: string;
  name?: string;
  author?: string;
  description?: string;
  topology: string;
  nodes: Record<string, NodeSpec | null | undefined>;
  reviewers?: NodeSpec[];
}

export interface LeaderboardScore {
  pass_rate: number;
  wall_seconds: number;
  shared_gemini_usd_eq: number | null;
  estimated_total_usd: number | null;
  external_astra_calls: number;
  external_calls: number;
  cleanliness: number | null;
  review_f1: number | null;
  false_block_rate: number | null;
  finding_recall: number | null;
  optional_hit_rate: number | null;
  passed_tests?: number | null;
  total_tests?: number | null;
  timed_out?: boolean;
  turing_fact_retention?: number | null;
  turing_anti_slop?: number | null;
  turing_meme_balance?: number | null;
}

export interface CallTrace {
  phase: string;
  harness?: string;
  backend?: string;
  model: string;
  effort?: string | null;
  duration_seconds: number;
  input_tokens: number | null;
  output_tokens: number | null;
  thinking_tokens: number | null;
  cache_read_tokens?: number | null;
  reported_cost_usd?: number | null;
  ok: boolean;
  timed_out?: boolean;
  external_quota: boolean;
  raw_error?: string | null;
}

export interface CaseResultEntry {
  id: string;
  expected_verdict: string;
  verdict: string;
  required_hits: string[];
  optional_hits: string[];
  response: string;
  title?: string;
  fact_retention?: number | null;
  anti_slop_score?: number | null;
  meme_balance?: number | null;
  score?: number | null;
}

export interface LeaderboardEntry {
  entry_id: string;
  submission_id: string;
  created_at: string;
  author: string;
  author_github_login?: string | null;
  author_avatar_url?: string | null;
  author_profile_url?: string | null;
  trust_tier: TrustTier;
  track_id: string;
  track_kind: TrackKind;
  recipe_id: string;
  recipe_name: string;
  recipe_fingerprint: string;
  topology: string;
  harnesses: string[];
  models: string[];
  recipe: RecipeSpec;
  submission_count: number;
  score: LeaderboardScore;
  trace_notice: string;
  changed_lines: number;
  reference_diff_lines: number;
  failed_calls: number;
  calls: CallTrace[];
  unified_diff: string;
  case_results: CaseResultEntry[];
}

export interface LeaderboardPayload {
  schema_version: 2;
  generated_at: string;
  source: "static" | "hybrid";
  tracks: TrackInfo[];
  entries: LeaderboardEntry[];
}

export interface BundleRun {
  track_id: string;
  track_kind?: TrackKind;
  recipe_id: string;
  recipe_fingerprint: string;
  regrade_capable?: boolean;
  claimed_score: LeaderboardScore;
  calls: CallTrace[];
  workflow_violations?: string[];
  merge_conflicts?: string[];
  changes?: {
    added?: Record<string, string>;
    modified?: Record<string, string>;
    deleted?: string[];
  };
  case_responses?: Record<string, string>;
  scene_responses?: Record<string, string>;
  case_results?: CaseResultEntry[];
  changed_lines?: number;
  reference_diff_lines?: number;
  unified_diff?: string;
}

export interface SubmissionBundleV1 {
  bundle_version: 1;
  submission_id?: string;
  created_at?: string;
  author: string;
  notes?: string;
  mock: false;
  trust_tier?: TrustTier;
  environment?: Record<string, unknown>;
  track_hashes?: Record<string, string>;
  recipes: Record<string, RecipeSpec>;
  runs: BundleRun[];
}

export interface AdminVerifyRequest {
  submission_id: string;
  bundle_sha256: string;
  trust_tier: FinalTrustTier;
  verified_entries?: LeaderboardEntry[];
}

export interface SubmissionRow {
  id: string;
  bundle_sha256: string;
  author: string;
  author_github_login: string | null;
  author_avatar_url: string | null;
  author_profile_url: string | null;
  trust_tier: TrustTier;
  created_at: string;
  verified_at: string | null;
  raw_r2_key: string;
  bundle_size_bytes: number;
}

export interface EntryRow {
  entry_id: string;
  submission_id: string;
  track_id: string;
  track_kind: TrackKind;
  recipe_id: string;
  recipe_fingerprint: string;
  topology: string;
  harnesses_json: string;
  models_json: string;
  trust_tier: TrustTier;
  pass_rate: number;
  wall_seconds: number;
  estimated_total_usd: number | null;
  passed_tests: number | null;
  total_tests: number | null;
  timed_out: number;
  author_github_login: string | null;
  author_avatar_url: string | null;
  author_profile_url: string | null;
  payload_json: string;
}

export interface TeaOfferingRow {
  target_key: string;
  count: number;
  updated_at: string;
}

export interface TuringVoteRow {
  id: string;
  scene_id: string;
  left_entry_id: string;
  right_entry_id: string;
  winner_entry_id: string;
  voter_key: string;
  created_at: string;
}

/* Minimal structural Cloudflare Workers runtime bindings (mirrors wrangler.jsonc) */

export type D1BindValue = string | number | null;

export interface D1Meta {
  changes?: number;
}

export interface D1Result<T = Record<string, unknown>> {
  results: T[];
  success: boolean;
  meta: D1Meta;
}

export interface D1PreparedStatement {
  bind(...values: D1BindValue[]): D1PreparedStatement;
  first<T = Record<string, unknown>>(): Promise<T | null>;
  all<T = Record<string, unknown>>(): Promise<D1Result<T>>;
  run(): Promise<D1Result>;
}

export interface D1Database {
  prepare(query: string): D1PreparedStatement;
  batch(statements: D1PreparedStatement[]): Promise<D1Result[]>;
}

export interface R2PutOptions {
  httpMetadata?: {
    contentType?: string;
  };
  customMetadata?: Record<string, string>;
}

export interface R2ObjectBody {
  text(): Promise<string>;
  arrayBuffer(): Promise<ArrayBuffer>;
}

export interface R2Bucket {
  put(key: string, value: ArrayBuffer | ArrayBufferView | string, options?: R2PutOptions): Promise<unknown>;
  get(key: string): Promise<R2ObjectBody | null>;
  delete(key: string): Promise<void>;
}

export interface Fetcher {
  fetch(input: Request | string, init?: RequestInit): Promise<Response>;
}

export interface ExecutionContext {
  waitUntil(promise: Promise<unknown>): void;
}

export interface SubtleCryptoTimingSafe extends SubtleCrypto {
  timingSafeEqual(a: BufferSource, b: BufferSource): boolean;
}

/**
 * Worker environment bindings matching wrangler.jsonc plus secret/var names:
 * - DB: D1 binding "homobench-arena"
 * - BUNDLES: R2 binding "homobench-bundles"
 * - ASSETS: Static assets binding "../arena/dist"
 * - ADMIN_VERIFY_TOKEN: Wrangler secret for POST /api/admin/verify
 * - GITHUB_DISPATCH_TOKEN: Optional Wrangler secret for repository_dispatch
 * - GITHUB_REPO: Optional var ("owner/repo") for repository_dispatch
 * - PUBLIC_API_BASE: Optional var overriding callback API base URL
 * - GITHUB_CLIENT_ID: GitHub OAuth App Client ID (Web OAuth & CLI Device Flow)
 * - GITHUB_CLIENT_SECRET: GitHub OAuth App Client Secret (Web OAuth)
 * - SESSION_SECRET: High-entropy HMAC-SHA256/AES-GCM signing secret for sessions, CSRF state, and Turing tokens
 * - REQUIRE_GITHUB_AUTH: Optional var ("true" | "false") forcing GitHub auth on POST /api/submissions
 */
export interface Env {
  DB: D1Database;
  BUNDLES?: R2Bucket;
  ASSETS: Fetcher;
  ADMIN_VERIFY_TOKEN?: string;
  GITHUB_DISPATCH_TOKEN?: string;
  GITHUB_REPO?: string;
  PUBLIC_API_BASE?: string;
  STATIC_LEADERBOARD_URL?: string;
  GITHUB_CLIENT_ID?: string;
  GITHUB_CLIENT_SECRET?: string;
  SESSION_SECRET?: string;
  REQUIRE_GITHUB_AUTH?: string;
  ALLOW_UNAUTHENTICATED_DEV?: string;
}

export interface WorkerHandler {
  fetch(request: Request, env: Env, ctx: ExecutionContext): Promise<Response>;
}
