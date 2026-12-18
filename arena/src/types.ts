export type TrustTier = 'pending' | 'diff-verified' | 'official' | 'rejected';

export type TrackKind = 'coding' | 'review' | 'turing';

export type ThemeMode = 'tea' | 'vhs';

export type EffortLevel =
  | 'off'
  | 'minimal'
  | 'low'
  | 'medium'
  | 'high'
  | 'xhigh'
  | 'max';

export type Topology =
  | 'solo'
  | 'plan_code'
  | 'scout_plan_code'
  | 'plan_zerg'
  | 'pipeline_review'
  | 'dual_review';

export interface NodeSpec {
  harness: string;
  model: string;
  effort?: string | null;
  extra_args?: string[];
}

export interface RecipeNodes {
  scout?: NodeSpec;
  plan?: NodeSpec;
  code?: NodeSpec;
  review?: NodeSpec;
  rework?: NodeSpec;
}

export interface RecipeSpec {
  schema_version: number;
  id: string;
  name: string;
  author: string;
  description: string;
  topology: Topology;
  nodes: RecipeNodes;
  reviewers?: NodeSpec[];
}

export interface TrackSummary {
  id: string;
  title: string;
  kind: TrackKind;
}

export interface EntryScore {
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
  turing_score?: number | null;
}

export interface CallTrace {
  phase: string;
  harness: string;
  model: string;
  effort: string | null;
  duration_seconds: number;
  input_tokens: number | null;
  output_tokens: number | null;
  thinking_tokens: number | null;
  ok: boolean;
  external_quota: boolean;
}

export interface CaseResult {
  id: string;
  expected_verdict: string;
  verdict: string;
  required_hits: string[];
  optional_hits: string[];
  response?: string;
  scene_id?: string;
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
  topology: Topology | string;
  harnesses: string[];
  models: string[];
  recipe: RecipeSpec;
  submission_count: number;
  score: EntryScore;
  passed_tests?: number | null;
  total_tests?: number | null;
  timed_out?: boolean;
  trace_notice: string;
  changed_lines: number;
  reference_diff_lines: number;
  failed_calls: number;
  calls: CallTrace[];
  unified_diff: string;
  case_results: CaseResult[];
}

export interface LeaderboardPayload {
  schema_version: number;
  generated_at: string;
  source: 'static' | 'hybrid';
  tracks: TrackSummary[];
  entries: LeaderboardEntry[];
}

export interface SubmissionAcceptedResponse {
  submission_id: string;
  bundle_sha256: string;
  trust_tier: TrustTier;
}

export interface AuthUser {
  github_id: string;
  github_login: string;
  avatar_url: string;
  profile_url: string;
}

export interface AuthStatus {
  authenticated: boolean;
  user: AuthUser | null;
  oauth_configured: boolean;
  mode: 'api' | 'static';
}

export interface TeaMapStatus {
  counts: Record<string, number>;
  total: number;
  mode: 'api' | 'static';
}

export interface TeaStatus {
  target_key: string;
  count: number;
  total: number;
  mode: 'api' | 'static';
}

export interface TuringRevealInfo {
  entry_id: string;
  recipe_name: string;
  harnesses: string[];
  models: string[];
  author: string;
  author_github_login?: string | null;
  author_avatar_url?: string | null;
  author_profile_url?: string | null;
  fact_retention?: number | null;
  anti_slop_score?: number | null;
  meme_balance?: number | null;
  overall_score?: number | null;
}

export interface TuringMatchup {
  matchup_id: string;
  scene_id: string;
  scene_title: string;
  scene_prompt: string;
  left: { slot: 'A'; text: string };
  right: { slot: 'B'; text: string };
  reveal_token?: string;
  source: 'api' | 'static' | 'demo';
  _localReveal?: {
    A: TuringRevealInfo;
    B: TuringRevealInfo;
  };
}

export interface TuringVoteStats {
  total_votes: number;
  left_votes: number;
  right_votes: number;
}

export interface TuringVoteResponse {
  choice: 'A' | 'B';
  revealed: {
    A: TuringRevealInfo;
    B: TuringRevealInfo;
  };
  stats: TuringVoteStats;
  source: 'api' | 'static' | 'demo';
}

export interface LoadResult {
  payload: LeaderboardPayload;
  mode: 'api' | 'static';
  warning: string | null;
}

export type XAxisMetric = 'wall_seconds' | 'estimated_total_usd';
export type YAxisMetric = 'pass_rate' | 'review_f1';

export type SortColumn =
  | 'rank'
  | 'recipe_name'
  | 'topology'
  | 'harnesses'
  | 'pass_rate'
  | 'wall_seconds'
  | 'shared_gemini_usd_eq'
  | 'estimated_total_usd'
  | 'cleanliness'
  | 'review_f1'
  | 'trust_tier'
  | 'tea';
