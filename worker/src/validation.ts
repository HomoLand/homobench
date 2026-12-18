/**
 * Streaming body limiting, Web Crypto hashing / constant-time auth,
 * and strict request payload validation for HomoBench Arena v0.2.
 */

import type {
  AdminVerifyRequest,
  BundleRun,
  CallTrace,
  CaseResultEntry,
  FinalTrustTier,
  LeaderboardEntry,
  LeaderboardScore,
  NodeSpec,
  RecipeSpec,
  SubmissionBundleV1,
  SubtleCryptoTimingSafe,
  TrackKind,
} from "./types.ts";

export const MAX_BUNDLE_BYTES = 2_097_152; // 2 MiB strict ceiling
export const DEFAULT_TRACE_NOTICE =
  "Scores verified independently; wall clock, tokens, and model/harness trace are self-declared unless trust_tier is official.";

const SHA256_HEX_RE = /^[0-9a-f]{64}$/;
const SUBMISSION_ID_RE = /^[a-zA-Z0-9_-]{1,80}$/;
const SAFE_SLUG_RE = /^[a-zA-Z0-9][a-zA-Z0-9._-]{0,79}$/;
const BEARER_HEADER_RE = /^Bearer\s+(\S+)$/i;
const FINAL_TRUST_TIERS: ReadonlySet<FinalTrustTier> = new Set([
  "diff-verified",
  "official",
  "rejected",
]);
const TRACK_KINDS: ReadonlySet<TrackKind> = new Set(["coding", "review", "turing"]);
const TEA_TARGET_KEY_RE = /^[a-zA-Z0-9._:@-]{1,240}$/;

export type ValidationResult<T> =
  | { ok: true; value: T }
  | { ok: false; status: number; error: string };

export type BodyReadResult =
  | { ok: true; bytes: Uint8Array }
  | { ok: false; status: 413 | 400; error: string };

export type BearerAuthResult = "ok" | "unauthorized" | "misconfigured";

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isNonEmptyString(value: unknown, maxLen = 256): value is string {
  return typeof value === "string" && value.trim().length > 0 && value.length <= maxLen;
}

function isFiniteNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

function isNullableFiniteNumber(value: unknown): value is number | null {
  return value === null || value === undefined || isFiniteNumber(value);
}

function isMockValue(value: unknown): boolean {
  return typeof value === "string" && value.trim().toLowerCase() === "mock";
}

function toArrayBuffer(bytes: Uint8Array): ArrayBuffer {
  const copy = new Uint8Array(bytes.byteLength);
  copy.set(bytes);
  return copy.buffer;
}

/**
 * Streams request body while enforcing a hard byte cap BEFORE unbounded buffering.
 * Cancels the underlying reader immediately upon exceeding maxBytes.
 */
export async function readBodyWithLimit(
  request: Request,
  maxBytes: number = MAX_BUNDLE_BYTES,
): Promise<BodyReadResult> {
  const contentLengthHeader = request.headers.get("Content-Length");
  if (contentLengthHeader !== null) {
    const trimmed = contentLengthHeader.trim();
    if (/^\d+$/.test(trimmed)) {
      const declared = Number(trimmed);
      if (declared > maxBytes) {
        if (request.body) {
          await request.body.cancel().catch(() => {});
        }
        return {
          ok: false,
          status: 413,
          error: `Payload exceeds maximum allowed size of ${maxBytes} bytes.`,
        };
      }
    }
  }

  if (!request.body) {
    return { ok: true, bytes: new Uint8Array(0) };
  }

  const reader = request.body.getReader();
  const chunks: Uint8Array[] = [];
  let totalBytes = 0;

  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) {
        break;
      }
      if (!value || value.byteLength === 0) {
        continue;
      }
      totalBytes += value.byteLength;
      if (totalBytes > maxBytes) {
        await reader.cancel().catch(() => {});
        return {
          ok: false,
          status: 413,
          error: `Payload exceeds maximum allowed size of ${maxBytes} bytes.`,
        };
      }
      chunks.push(value);
    }
  } catch {
    return { ok: false, status: 400, error: "Failed to read request body." };
  } finally {
    reader.releaseLock();
  }

  const combined = new Uint8Array(totalBytes);
  let offset = 0;
  for (const chunk of chunks) {
    combined.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return { ok: true, bytes: combined };
}

/**
 * Computes lowercase SHA-256 hex digest over raw bytes using Web Crypto.
 */
export async function sha256Hex(bytes: Uint8Array): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", toArrayBuffer(bytes));
  const view = new Uint8Array(digest);
  let hex = "";
  for (let i = 0; i < view.length; i += 1) {
    hex += (view[i] ?? 0).toString(16).padStart(2, "0");
  }
  return hex;
}

/**
 * Constant-time bearer token check using SHA-256 + crypto.subtle.timingSafeEqual.
 * Never performs raw string equality on secrets or short-circuits on token length.
 */
export async function verifyBearerToken(
  authHeader: string | null,
  expectedSecret: string | undefined,
): Promise<BearerAuthResult> {
  if (!expectedSecret || expectedSecret.length === 0) {
    return "misconfigured";
  }

  const match = authHeader ? BEARER_HEADER_RE.exec(authHeader.trim()) : null;
  if (!match || !match[1]) {
    return "unauthorized";
  }

  const providedToken = match[1];
  const encoder = new TextEncoder();
  const [providedHash, expectedHash] = await Promise.all([
    crypto.subtle.digest("SHA-256", encoder.encode(providedToken)),
    crypto.subtle.digest("SHA-256", encoder.encode(expectedSecret)),
  ]);

  const subtle = crypto.subtle as SubtleCryptoTimingSafe;
  if (typeof subtle.timingSafeEqual === "function") {
    return subtle.timingSafeEqual(providedHash, expectedHash) ? "ok" : "unauthorized";
  }
  const a = new Uint8Array(providedHash);
  const b = new Uint8Array(expectedHash);
  let diff = a.byteLength ^ b.byteLength;
  for (let i = 0; i < a.byteLength; i += 1) {
    diff |= (a[i] ?? 0) ^ (b[i] ?? 0);
  }
  return diff === 0 ? "ok" : "unauthorized";
}

export function isValidSubmissionId(id: string): boolean {
  return SUBMISSION_ID_RE.test(id);
}

export function isValidTargetKey(key: string): boolean {
  return TEA_TARGET_KEY_RE.test(key);
}

function validateNodeSpec(node: unknown, label: string): ValidationResult<NodeSpec> {
  if (!isRecord(node)) {
    return { ok: false, status: 400, error: `${label} must be an object.` };
  }
  if (!isNonEmptyString(node.harness, 64)) {
    return { ok: false, status: 400, error: `${label}.harness must be a non-empty string.` };
  }
  if (isMockValue(node.harness)) {
    return { ok: false, status: 400, error: `Mock harness rejected at ${label}.` };
  }
  if (!isNonEmptyString(node.model, 160)) {
    return { ok: false, status: 400, error: `${label}.model must be a non-empty string.` };
  }
  if (node.effort !== undefined && node.effort !== null && typeof node.effort !== "string") {
    return { ok: false, status: 400, error: `${label}.effort must be a string or null.` };
  }
  return {
    ok: true,
    value: {
      harness: node.harness,
      model: node.model,
      effort: typeof node.effort === "string" ? node.effort : null,
      extra_args: Array.isArray(node.extra_args)
        ? node.extra_args.filter((item): item is string => typeof item === "string")
        : undefined,
      command_template: Array.isArray(node.command_template)
        ? node.command_template.filter((item): item is string => typeof item === "string")
        : undefined,
    },
  };
}

function validateRecipeSpec(recipe: unknown, label: string): ValidationResult<RecipeSpec> {
  if (!isRecord(recipe)) {
    return { ok: false, status: 400, error: `${label} must be an object.` };
  }
  if (!isNonEmptyString(recipe.id, 128)) {
    return { ok: false, status: 400, error: `${label}.id must be a non-empty string.` };
  }
  if (!isNonEmptyString(recipe.topology, 64)) {
    return { ok: false, status: 400, error: `${label}.topology must be a non-empty string.` };
  }
  if (!isRecord(recipe.nodes)) {
    return { ok: false, status: 400, error: `${label}.nodes must be an object.` };
  }

  const normalizedNodes: Record<string, NodeSpec | null> = {};
  for (const [nodeName, rawNode] of Object.entries(recipe.nodes)) {
    if (rawNode === null || rawNode === undefined) {
      normalizedNodes[nodeName] = null;
      continue;
    }
    const nodeCheck = validateNodeSpec(rawNode, `${label}.nodes.${nodeName}`);
    if (!nodeCheck.ok) {
      return nodeCheck;
    }
    normalizedNodes[nodeName] = nodeCheck.value;
  }

  const normalizedReviewers: NodeSpec[] = [];
  if (recipe.reviewers !== undefined) {
    if (!Array.isArray(recipe.reviewers)) {
      return { ok: false, status: 400, error: `${label}.reviewers must be an array.` };
    }
    if (recipe.reviewers.length > 4) {
      return { ok: false, status: 400, error: `${label}.reviewers exceeds maximum length of 4.` };
    }
    for (let i = 0; i < recipe.reviewers.length; i += 1) {
      const reviewerCheck = validateNodeSpec(recipe.reviewers[i], `${label}.reviewers[${i}]`);
      if (!reviewerCheck.ok) {
        return reviewerCheck;
      }
      normalizedReviewers.push(reviewerCheck.value);
    }
  }

  return {
    ok: true,
    value: {
      schema_version: typeof recipe.schema_version === "number" ? recipe.schema_version : undefined,
      id: recipe.id,
      name: typeof recipe.name === "string" ? recipe.name : undefined,
      author: typeof recipe.author === "string" ? recipe.author : undefined,
      description: typeof recipe.description === "string" ? recipe.description : undefined,
      topology: recipe.topology,
      nodes: normalizedNodes,
      reviewers: recipe.reviewers !== undefined ? normalizedReviewers : undefined,
    },
  };
}

function validateCallTrace(call: unknown, label: string): ValidationResult<CallTrace> {
  if (!isRecord(call)) {
    return { ok: false, status: 400, error: `${label} must be an object.` };
  }
  if (isMockValue(call.harness) || isMockValue(call.backend)) {
    return { ok: false, status: 400, error: `Mock calls are rejected (${label}).` };
  }
  if (call.harness !== undefined && typeof call.harness !== "string") {
    return { ok: false, status: 400, error: `${label}.harness must be a string.` };
  }
  if (call.backend !== undefined && typeof call.backend !== "string") {
    return { ok: false, status: 400, error: `${label}.backend must be a string.` };
  }
  if (!isNullableFiniteNumber(call.duration_seconds)) {
    return { ok: false, status: 400, error: `${label}.duration_seconds must be a finite number.` };
  }
  if (!isNullableFiniteNumber(call.input_tokens) || !isNullableFiniteNumber(call.output_tokens)) {
    return { ok: false, status: 400, error: `${label} token counts must be finite numbers or null.` };
  }

  return {
    ok: true,
    value: {
      phase: typeof call.phase === "string" ? call.phase : "run",
      harness: typeof call.harness === "string" ? call.harness : undefined,
      backend: typeof call.backend === "string" ? call.backend : undefined,
      model: typeof call.model === "string" ? call.model : "unknown",
      effort: typeof call.effort === "string" ? call.effort : null,
      duration_seconds: isFiniteNumber(call.duration_seconds) ? call.duration_seconds : 0,
      input_tokens: isFiniteNumber(call.input_tokens) ? call.input_tokens : null,
      output_tokens: isFiniteNumber(call.output_tokens) ? call.output_tokens : null,
      thinking_tokens: isFiniteNumber(call.thinking_tokens) ? call.thinking_tokens : null,
      cache_read_tokens: isFiniteNumber(call.cache_read_tokens) ? call.cache_read_tokens : null,
      ...(isFiniteNumber(call.reported_cost_usd) ? { reported_cost_usd: call.reported_cost_usd } : {}),
      ok: typeof call.ok === "boolean" ? call.ok : true,
      ...(typeof call.timed_out === "boolean" ? { timed_out: call.timed_out } : {}),
      external_quota: typeof call.external_quota === "boolean" ? call.external_quota : false,
      raw_error: typeof call.raw_error === "string" ? call.raw_error : null,
    },
  };
}

function validateScore(score: unknown, label: string): ValidationResult<LeaderboardScore> {
  if (!isRecord(score)) {
    return { ok: false, status: 400, error: `${label} must be an object.` };
  }
  if (!isFiniteNumber(score.pass_rate) || score.pass_rate < 0 || score.pass_rate > 1) {
    return { ok: false, status: 400, error: `${label}.pass_rate must be a number in [0, 1].` };
  }
  const wallSeconds = isFiniteNumber(score.wall_seconds) ? score.wall_seconds : 0;
  if (wallSeconds < 0) {
    return { ok: false, status: 400, error: `${label}.wall_seconds must be non-negative.` };
  }

  return {
    ok: true,
    value: {
      pass_rate: score.pass_rate,
      wall_seconds: wallSeconds,
      shared_gemini_usd_eq: isFiniteNumber(score.shared_gemini_usd_eq)
        ? score.shared_gemini_usd_eq
        : null,
      estimated_total_usd: isFiniteNumber(score.estimated_total_usd)
        ? score.estimated_total_usd
        : null,
      external_astra_calls: isFiniteNumber(score.external_astra_calls)
        ? score.external_astra_calls
        : 0,
      external_calls: isFiniteNumber(score.external_calls)
        ? score.external_calls
        : isFiniteNumber(score.external_astra_calls)
          ? score.external_astra_calls
          : 0,
      cleanliness: isFiniteNumber(score.cleanliness) ? score.cleanliness : null,
      review_f1: isFiniteNumber(score.review_f1) ? score.review_f1 : null,
      false_block_rate: isFiniteNumber(score.false_block_rate) ? score.false_block_rate : null,
      finding_recall: isFiniteNumber(score.finding_recall) ? score.finding_recall : null,
      optional_hit_rate: isFiniteNumber(score.optional_hit_rate) ? score.optional_hit_rate : null,
      ...(score.passed_tests !== undefined
        ? {
            passed_tests: isFiniteNumber(score.passed_tests) && score.passed_tests >= 0
              ? Math.floor(score.passed_tests)
              : null,
          }
        : {}),
      ...(score.total_tests !== undefined
        ? {
            total_tests: isFiniteNumber(score.total_tests) && score.total_tests >= 0
              ? Math.floor(score.total_tests)
              : null,
          }
        : {}),
      ...(typeof score.timed_out === "boolean" ? { timed_out: score.timed_out } : {}),
      ...(score.turing_fact_retention !== undefined
        ? {
            turing_fact_retention: isFiniteNumber(score.turing_fact_retention)
              ? score.turing_fact_retention
              : null,
          }
        : {}),
      ...(score.turing_anti_slop !== undefined
        ? {
            turing_anti_slop: isFiniteNumber(score.turing_anti_slop)
              ? score.turing_anti_slop
              : null,
          }
        : {}),
      ...(score.turing_meme_balance !== undefined
        ? {
            turing_meme_balance: isFiniteNumber(score.turing_meme_balance)
              ? score.turing_meme_balance
              : null,
          }
        : {}),
    },
  };
}

function validateCaseResults(value: unknown): CaseResultEntry[] {
  if (!Array.isArray(value)) {
    return [];
  }
  const results: CaseResultEntry[] = [];
  for (const item of value) {
    if (!isRecord(item) || typeof item.id !== "string") {
      continue;
    }
    results.push({
      id: item.id,
      expected_verdict: typeof item.expected_verdict === "string" ? item.expected_verdict : "",
      verdict: typeof item.verdict === "string" ? item.verdict : "",
      required_hits: Array.isArray(item.required_hits)
        ? item.required_hits.filter((x): x is string => typeof x === "string")
        : [],
      optional_hits: Array.isArray(item.optional_hits)
        ? item.optional_hits.filter((x): x is string => typeof x === "string")
        : [],
      response: typeof item.response === "string" ? item.response : "",
      ...(typeof item.title === "string" ? { title: item.title } : {}),
      ...(isFiniteNumber(item.fact_retention) ? { fact_retention: item.fact_retention } : {}),
      ...(isFiniteNumber(item.anti_slop_score) ? { anti_slop_score: item.anti_slop_score } : {}),
      ...(isFiniteNumber(item.meme_balance) ? { meme_balance: item.meme_balance } : {}),
      ...(isFiniteNumber(item.score) ? { score: item.score } : {}),
    });
  }
  return results;
}

/**
 * Validates Bundle v1 structure and unconditionally rejects mock runs or mock calls.
 */
export function validateSubmissionBundle(input: unknown): ValidationResult<SubmissionBundleV1> {
  if (!isRecord(input)) {
    return { ok: false, status: 400, error: "Bundle body must be a JSON object." };
  }
  if (input.bundle_version !== 1) {
    return { ok: false, status: 400, error: "Unsupported bundle_version; expected 1." };
  }
  if (input.mock === true) {
    return { ok: false, status: 400, error: "Mock bundles are rejected from the public arena." };
  }
  if (input.mock !== false) {
    return { ok: false, status: 400, error: 'Bundle field "mock" must be explicitly false.' };
  }
  if (!isNonEmptyString(input.author, 128)) {
    return { ok: false, status: 400, error: "Bundle field \"author\" must be a non-empty string." };
  }
  if (input.created_at !== undefined && typeof input.created_at !== "string") {
    return { ok: false, status: 400, error: "Bundle field \"created_at\" must be a string." };
  }
  if (!isRecord(input.recipes) || Object.keys(input.recipes).length === 0) {
    return { ok: false, status: 400, error: "Bundle field \"recipes\" must be a non-empty object." };
  }

  const recipes: Record<string, RecipeSpec> = {};
  for (const [recipeId, rawRecipe] of Object.entries(input.recipes)) {
    const recipeCheck = validateRecipeSpec(rawRecipe, `recipes.${recipeId}`);
    if (!recipeCheck.ok) {
      return recipeCheck;
    }
    recipes[recipeId] = recipeCheck.value;
  }

  if (!Array.isArray(input.runs) || input.runs.length === 0) {
    return { ok: false, status: 400, error: "Bundle field \"runs\" must be a non-empty array." };
  }

  const runs: BundleRun[] = [];
  for (let i = 0; i < input.runs.length; i += 1) {
    const rawRun = input.runs[i];
    const label = `runs[${i}]`;
    if (!isRecord(rawRun)) {
      return { ok: false, status: 400, error: `${label} must be an object.` };
    }
    if (!isNonEmptyString(rawRun.track_id, 80) || !SAFE_SLUG_RE.test(rawRun.track_id)) {
      return { ok: false, status: 400, error: `${label}.track_id must match safe identifier pattern.` };
    }
    if (!isNonEmptyString(rawRun.recipe_id, 80) || !SAFE_SLUG_RE.test(rawRun.recipe_id)) {
      return { ok: false, status: 400, error: `${label}.recipe_id must match safe identifier pattern.` };
    }
    if (!recipes[rawRun.recipe_id]) {
      return {
        ok: false,
        status: 400,
        error: `${label}.recipe_id "${rawRun.recipe_id}" is missing from bundle.recipes.`,
      };
    }
    if (!isNonEmptyString(rawRun.recipe_fingerprint, 128)) {
      return {
        ok: false,
        status: 400,
        error: `${label}.recipe_fingerprint must be a non-empty string.`,
      };
    }
    if (
      rawRun.track_kind !== undefined &&
      (typeof rawRun.track_kind !== "string" || !TRACK_KINDS.has(rawRun.track_kind as TrackKind))
    ) {
      return {
        ok: false,
        status: 400,
        error: `${label}.track_kind must be "coding", "review", or "turing".`,
      };
    }

    const scoreCheck = validateScore(rawRun.claimed_score, `${label}.claimed_score`);
    if (!scoreCheck.ok) {
      return scoreCheck;
    }

    if (!Array.isArray(rawRun.calls)) {
      return { ok: false, status: 400, error: `${label}.calls must be an array.` };
    }
    const calls: CallTrace[] = [];
    for (let j = 0; j < rawRun.calls.length; j += 1) {
      const callCheck = validateCallTrace(rawRun.calls[j], `${label}.calls[${j}]`);
      if (!callCheck.ok) {
        return callCheck;
      }
      calls.push(callCheck.value);
    }

    runs.push({
      track_id: rawRun.track_id,
      track_kind: rawRun.track_kind as TrackKind | undefined,
      recipe_id: rawRun.recipe_id,
      recipe_fingerprint: rawRun.recipe_fingerprint,
      regrade_capable: typeof rawRun.regrade_capable === "boolean" ? rawRun.regrade_capable : undefined,
      claimed_score: scoreCheck.value,
      calls,
      workflow_violations: Array.isArray(rawRun.workflow_violations)
        ? rawRun.workflow_violations.filter((x): x is string => typeof x === "string")
        : undefined,
      merge_conflicts: Array.isArray(rawRun.merge_conflicts)
        ? rawRun.merge_conflicts.filter((x): x is string => typeof x === "string")
        : undefined,
      changes: isRecord(rawRun.changes)
        ? (rawRun.changes as BundleRun["changes"])
        : undefined,
      case_responses: isRecord(rawRun.case_responses)
        ? (rawRun.case_responses as Record<string, string>)
        : undefined,
      scene_responses: isRecord(rawRun.scene_responses)
        ? (rawRun.scene_responses as Record<string, string>)
        : undefined,
      case_results: validateCaseResults(rawRun.case_results),
      changed_lines: isFiniteNumber(rawRun.changed_lines) ? rawRun.changed_lines : 0,
      reference_diff_lines: isFiniteNumber(rawRun.reference_diff_lines)
        ? rawRun.reference_diff_lines
        : 0,
      unified_diff: typeof rawRun.unified_diff === "string" ? rawRun.unified_diff : "",
    });
  }

  let trackHashes: Record<string, string> | undefined;
  if (input.track_hashes !== undefined) {
    if (!isRecord(input.track_hashes)) {
      return { ok: false, status: 400, error: "Bundle field \"track_hashes\" must be an object." };
    }
    trackHashes = {};
    for (const [k, v] of Object.entries(input.track_hashes)) {
      if (typeof v !== "string") {
        return {
          ok: false,
          status: 400,
          error: `track_hashes.${k} must be a string.`,
        };
      }
      trackHashes[k] = v;
    }
  }

  return {
    ok: true,
    value: {
      bundle_version: 1,
      created_at: typeof input.created_at === "string" ? input.created_at : undefined,
      author: input.author.trim(),
      notes: typeof input.notes === "string" ? input.notes : undefined,
      mock: false,
      environment: isRecord(input.environment) ? input.environment : undefined,
      track_hashes: trackHashes,
      recipes,
      runs,
    },
  };
}

function validateLeaderboardEntry(
  input: unknown,
  expectedSubmissionId: string,
  expectedTier: FinalTrustTier,
  label: string,
): ValidationResult<LeaderboardEntry> {
  if (!isRecord(input)) {
    return { ok: false, status: 400, error: `${label} must be an object.` };
  }
  if (!isNonEmptyString(input.entry_id, 320)) {
    return { ok: false, status: 400, error: `${label}.entry_id must be a non-empty string.` };
  }
  if (
    input.submission_id !== undefined &&
    input.submission_id !== expectedSubmissionId
  ) {
    return {
      ok: false,
      status: 400,
      error: `${label}.submission_id does not match request submission_id.`,
    };
  }
  if (!isNonEmptyString(input.track_id, 128)) {
    return { ok: false, status: 400, error: `${label}.track_id must be a non-empty string.` };
  }
  if (
    typeof input.track_kind !== "string" ||
    !TRACK_KINDS.has(input.track_kind as TrackKind)
  ) {
    return { ok: false, status: 400, error: `${label}.track_kind must be "coding", "review", or "turing".` };
  }
  if (!isNonEmptyString(input.recipe_id, 128)) {
    return { ok: false, status: 400, error: `${label}.recipe_id must be a non-empty string.` };
  }
  if (!isNonEmptyString(input.recipe_fingerprint, 128)) {
    return {
      ok: false,
      status: 400,
      error: `${label}.recipe_fingerprint must be a non-empty string.`,
    };
  }
  if (!isNonEmptyString(input.topology, 64)) {
    return { ok: false, status: 400, error: `${label}.topology must be a non-empty string.` };
  }

  const recipeCheck = validateRecipeSpec(input.recipe, `${label}.recipe`);
  if (!recipeCheck.ok) {
    return recipeCheck;
  }
  const scoreCheck = validateScore(input.score, `${label}.score`);
  if (!scoreCheck.ok) {
    return scoreCheck;
  }

  if (!Array.isArray(input.harnesses) || !input.harnesses.every((h) => typeof h === "string")) {
    return { ok: false, status: 400, error: `${label}.harnesses must be a string array.` };
  }
  if (input.harnesses.some((h) => isMockValue(h))) {
    return { ok: false, status: 400, error: `Mock harness rejected at ${label}.harnesses.` };
  }
  if (!Array.isArray(input.models) || !input.models.every((m) => typeof m === "string")) {
    return { ok: false, status: 400, error: `${label}.models must be a string array.` };
  }

  const calls: CallTrace[] = [];
  if (input.calls !== undefined) {
    if (!Array.isArray(input.calls)) {
      return { ok: false, status: 400, error: `${label}.calls must be an array.` };
    }
    for (let i = 0; i < input.calls.length; i += 1) {
      const callCheck = validateCallTrace(input.calls[i], `${label}.calls[${i}]`);
      if (!callCheck.ok) {
        return callCheck;
      }
      calls.push(callCheck.value);
    }
  }

  return {
    ok: true,
    value: {
      entry_id: input.entry_id,
      submission_id: expectedSubmissionId,
      created_at: typeof input.created_at === "string" ? input.created_at : new Date().toISOString(),
      author: typeof input.author === "string" ? input.author : "anonymous",
      author_github_login:
        typeof input.author_github_login === "string" ? input.author_github_login : null,
      author_avatar_url:
        typeof input.author_avatar_url === "string" ? input.author_avatar_url : null,
      author_profile_url:
        typeof input.author_profile_url === "string" ? input.author_profile_url : null,
      trust_tier: expectedTier,
      track_id: input.track_id,
      track_kind: input.track_kind as TrackKind,
      recipe_id: input.recipe_id,
      recipe_name:
        typeof input.recipe_name === "string" && input.recipe_name.length > 0
          ? input.recipe_name
          : recipeCheck.value.name ?? input.recipe_id,
      recipe_fingerprint: input.recipe_fingerprint,
      topology: input.topology,
      harnesses: input.harnesses,
      models: input.models,
      recipe: recipeCheck.value,
      submission_count: isFiniteNumber(input.submission_count) && input.submission_count >= 1
        ? input.submission_count
        : 1,
      score: scoreCheck.value,
      trace_notice:
        typeof input.trace_notice === "string" && input.trace_notice.length > 0
          ? input.trace_notice
          : DEFAULT_TRACE_NOTICE,
      changed_lines: isFiniteNumber(input.changed_lines) ? input.changed_lines : 0,
      reference_diff_lines: isFiniteNumber(input.reference_diff_lines)
        ? input.reference_diff_lines
        : 0,
      failed_calls: isFiniteNumber(input.failed_calls)
        ? input.failed_calls
        : calls.filter((c) => !c.ok).length,
      calls,
      unified_diff: typeof input.unified_diff === "string" ? input.unified_diff : "",
      case_results: validateCaseResults(input.case_results),
    },
  };
}

/**
 * Validates POST /api/admin/verify payload.
 */
export function validateAdminVerifyRequest(input: unknown): ValidationResult<AdminVerifyRequest> {
  if (!isRecord(input)) {
    return { ok: false, status: 400, error: "Request body must be a JSON object." };
  }
  if (!isNonEmptyString(input.submission_id, 80) || !isValidSubmissionId(input.submission_id)) {
    return { ok: false, status: 400, error: "Invalid submission_id." };
  }
  if (typeof input.bundle_sha256 !== "string" || !SHA256_HEX_RE.test(input.bundle_sha256)) {
    return {
      ok: false,
      status: 400,
      error: "bundle_sha256 must be a 64-character lowercase SHA-256 hex digest.",
    };
  }
  if (
    typeof input.trust_tier !== "string" ||
    !FINAL_TRUST_TIERS.has(input.trust_tier as FinalTrustTier)
  ) {
    return {
      ok: false,
      status: 400,
      error: 'trust_tier must be one of "diff-verified", "official", or "rejected".',
    };
  }

  const trustTier = input.trust_tier as FinalTrustTier;
  let verifiedEntries: LeaderboardEntry[] | undefined;

  if (input.verified_entries !== undefined) {
    if (!Array.isArray(input.verified_entries)) {
      return { ok: false, status: 400, error: "verified_entries must be an array." };
    }
    verifiedEntries = [];
    for (let i = 0; i < input.verified_entries.length; i += 1) {
      const entryCheck = validateLeaderboardEntry(
        input.verified_entries[i],
        input.submission_id,
        trustTier,
        `verified_entries[${i}]`,
      );
      if (!entryCheck.ok) {
        return entryCheck;
      }
      verifiedEntries.push(entryCheck.value);
    }
  }

  return {
    ok: true,
    value: {
      submission_id: input.submission_id,
      bundle_sha256: input.bundle_sha256,
      trust_tier: trustTier,
      verified_entries: verifiedEntries,
    },
  };
}
