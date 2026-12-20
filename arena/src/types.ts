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
export type YAxisMetric = 'pass_rate' | 'review_f1' | 'review_composite';

export type ChartViewMode = 'dual' | 'scorecard' | 'ternary';
export type XScaleMode = 'log' | 'linear';
export type ScorecardSortKey = 'quality' | 'balance' | 'speed' | 'cost';

export type QuickPickKind = 'quality' | 'balanced' | 'value' | 'budget';

export interface QuickPickItem {
  kind: QuickPickKind;
  badge: string;
  reason: string;
  row: CompositeRecipeRow;
}

export interface ScorecardRow {
  datum: ChartDatum;
  displayLabel: string;
  qualityScore: number;
  speedScore: number;
  costScore: number | null;
  balanceScore: number;
  isFrontier3D: boolean;
  isFrontierSpeed: boolean;
  isFrontierCost: boolean;
}

export type ModelFamily =
  | 'helium'
  | 'astra'
  | 'carbon'
  | 'neon'
  | 'claude'
  | 'open'
  | 'multi'
  | 'other';

export interface CompositeTrackBreakdown {
  track_id: string;
  weight: number;
  entry: LeaderboardEntry;
}

export interface CompositeRecipeRow {
  /** Stable composite identity: recipe_fingerprint (fallback recipe_id). */
  id: string;
  recipe_id: string;
  recipe_name: string;
  recipe_fingerprint: string;
  topology: Topology | string;
  harnesses: string[];
  models: string[];
  effort: string | null;
  base_model: string | null;
  family: ModelFamily;
  /** Representative entry (highest trust -> latest created_at -> lowest entry_id). */
  representative: LeaderboardEntry;
  /** Distinct authors across member entries. */
  authors: string[];
  /** Distinct trust tiers across member entries (e.g. ['diff-verified']). */
  trust_tiers: TrustTier[];
  /** Highest/strictest summary trust tier (lowest trust among members so partial pending never upgrades). */
  min_trust_tier: TrustTier;
  covered_count: number;
  core_total: number;
  is_full_suite: boolean;
  /** Difficulty-weighted pass_rate across covered engineering tracks. */
  weighted_score: number;
  /** Unweighted arithmetic mean pass_rate across covered engineering tracks. */
  unweighted_score: number;
  total_wall_seconds: number;
  /** Sum of estimated_total_usd ONLY when ALL covered tracks report finite non-null USD; else null. */
  total_estimated_usd: number | null;
  usd_covered_count: number;
  /** Mean of non-null cleanliness across covered tracks (review tracks excluded); null if none. */
  mean_cleanliness: number | null;
  any_timed_out: boolean;
  failed_calls_total: number;
  submission_count: number;
  /** Sorted in canonical track order. */
  tracks: CompositeTrackBreakdown[];
  /** All raw search aliases across members (recipe_name, recipe_id, authors, models, harnesses). */
  search_haystack: string;
}

export interface ChartDatum {
  /** Entry ID on single-track, or CompositeRecipeRow.id on All Bench. */
  id: string;
  label: string;
  short_label: string;
  family: ModelFamily;
  topology: string;
  harnesses: string[];
  models: string[];
  effort: string | null;
  /** Solo effort-sweep trajectory key (`harnesses::baseModel`), null if non-solo or no effort. */
  effort_group_key: string | null;
  y_val: number;
  wall_seconds: number;
  estimated_total_usd: number | null;
  timed_out: boolean;
  failed: boolean;
  is_composite: boolean;
  /** Extra display fields for tooltips. */
  subtitle: string;
  y_display: string;
  secondary_metric: string;
  /** Optional unweighted score for composite tooltip. */
  unweighted_score?: number | null;
  covered_label?: string;
}

export interface ChartRenderResult {
  frontierIds: Set<string>;
  frontierDimension: '2d' | '3d' | 'none';
  frontierSpeedIds?: Set<string>;
  frontierCostIds?: Set<string>;
  plottedCount: number;
  pricedCount: number;
  unpricedCount: number;
  excludedNullCostCount: number;
  excludedNullYCount: number;
  timedOutCount: number;
  effortFamilyCount: number;
  usedLogScale: boolean;
}

export type SortColumn =
  | 'rank'
  | 'recipe_name'
  | 'topology'
  | 'harnesses'
  | 'pass_rate'
  | 'weighted_score'
  | 'covered_count'
  | 'wall_seconds'
  | 'shared_gemini_usd_eq'
  | 'estimated_total_usd'
  | 'cleanliness'
  | 'review_f1'
  | 'trust_tier'
  | 'tea';
