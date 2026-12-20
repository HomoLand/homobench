/**
 * HomoBench Arena v0.3 Cloudflare Worker API.
 * Zero-dependency ES module serving:
 * - GET  /api/health
 * - GET  /api/leaderboard
 * - GET  /api/submissions/:id  (JSON wrapper, or exact raw R2 bytes with ?raw=1)
 * - POST /api/submissions      (enforces GitHub auth when OAuth configured or REQUIRE_GITHUB_AUTH=true)
 * - POST /api/admin/verify
 * - GET  /api/auth/github/login
 * - GET  /api/auth/github/callback
 * - GET  /api/auth/me
 * - POST /api/auth/logout
 * - POST /api/auth/device/start
 * - POST /api/auth/device/poll
 * - GET  /api/tea
 * - POST /api/tea
 * - GET  /api/turing/matchup
 * - POST /api/turing/vote
 * - Fallback non-/api/* delegated to env.ASSETS
 */

import type {
  AuthenticatedUser,
  CallTrace,
  D1PreparedStatement,
  EntryRow,
  Env,
  ExecutionContext,
  LeaderboardEntry,
  LeaderboardPayload,
  RecipeSpec,
  SubmissionBundleV1,
  SubmissionRow,
  TeaOfferingRow,
  TrackInfo,
  TrackKind,
  TrustTier,
  TuringVoteRow,
  WorkerHandler,
} from "./types.ts";
import {
  decryptRevealToken,
  encryptRevealToken,
  handleAuthLogout,
  handleAuthMe,
  handleDevicePoll,
  handleDeviceStart,
  handleGitHubCallback,
  handleGitHubLogin,
  isSubmissionAuthRequired,
  resolveAuthenticatedUser,
} from "./auth.ts";
import {
  DEFAULT_TRACE_NOTICE,
  MAX_BUNDLE_BYTES,
  isRecord,
  isValidSubmissionId,
  isValidTargetKey,
  readBodyWithLimit,
  sha256Hex,
  validateAdminVerifyRequest,
  validateSubmissionBundle,
  verifyBearerToken,
} from "./validation.ts";

const DEFAULT_TRACKS: readonly TrackInfo[] = [
  {
    id: "t1_state_machine",
    title: "Tightly-Coupled Double-Entry Ledger & Hold Settlement Engine",
    kind: "coding",
  },
  {
    id: "t2_parallel_hub",
    title: "Decomposable Telemetry & Report Plugin Hub",
    kind: "coding",
  },
  {
    id: "t3_repo_debug",
    title: "MeterFlow Multi-Subsystem Cross-Layer Debugging",
    kind: "coding",
  },
  {
    id: "t4_review_audit",
    title: "Cross-File Code Review & False-Positive Trap Audit",
    kind: "review",
  },
  {
    id: "t5_mini_kv_engine",
    title: "MiniKV LSM-Tree, WAL & MVCC Transactional Storage Engine",
    kind: "coding",
  },
  {
    id: "t7_brownfield_feature_evolution",
    title: "Brownfield SaaS Billing, Proration, Credit-Note & Double-Entry Evolution",
    kind: "coding",
  },
  {
    id: "t8_consensus_chaos_engine",
    title: "Deterministic Raft-Lite Replicated KV Engine & Chaos Verifier",
    kind: "coding",
  },
  {
    id: "t9_optimizing_compiler",
    title: "Optimizing Compiler & 4-Register Allocator for Instrumented RegVM4",
    kind: "coding",
  },
  {
    id: "t10_cost_query_optimizer",
    title: "Cost-Based SQL Query Planner & Executor with Instrumented Scan Budgets",
    kind: "coding",
  },
  {
    id: "t11_perf_optimizer",
    title: "TracePerf Incremental Time-Series & Dependency Analytics Optimizer",
    kind: "coding",
  },
  {
    id: "t6_homo_turing",
    title: "说人话 / Homo 定型文拟人测试",
    kind: "turing",
  },
];

function compareTrackOrder(a: TrackInfo, b: TrackInfo): number {
  const aTuring = a.kind === "turing" ? 1 : 0;
  const bTuring = b.kind === "turing" ? 1 : 0;
  if (aTuring !== bTuring) return aTuring - bTuring;
  const aMatch = /^t(\d+)_/i.exec(a.id);
  const bMatch = /^t(\d+)_/i.exec(b.id);
  const aNum = aMatch ? Number(aMatch[1]) : 9999;
  const bNum = bMatch ? Number(bMatch[1]) : 9999;
  if (aNum !== bNum) return aNum - bNum;
  return a.id.localeCompare(b.id);
}

const TURING_SCENE_TITLES: Readonly<Record<string, string>> = {
  scene_01_lockfile_rant: "凌晨两点 lockfile 冲突与 CI 脏缓存吐槽",
  scene_02_overengineered_pr: "500 行过度设计 config.json 的 PR 锐评",
  scene_03_homelab_notice: "FNOS 停电重启 NFS 挂载恢复动态",
};

const MAX_SMALL_JSON_BYTES = 16 * 1024; // 16 KiB
const MAX_D1_BLOB_BYTES = 1_800_000; // 1.8 MB safe margin under D1's 2 MB row cap
const D1_BLOB_KEY_PREFIX = "d1://submission_blobs/";
const TURING_REVEAL_TTL_SECONDS = 60 * 60; // 1 hour

const CORS_HEADERS: Readonly<Record<string, string>> = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
  "Access-Control-Allow-Headers": "Content-Type, Authorization",
  "Access-Control-Max-Age": "86400",
};

const SUBMISSION_PATH_RE = /^\/api\/submissions\/([^/]+)$/;

function logEvent(
  level: "info" | "error",
  event: string,
  fields: Record<string, unknown>,
): void {
  const payload = JSON.stringify({
    level,
    event,
    timestamp: new Date().toISOString(),
    ...fields,
  });
  if (level === "error") {
    console.error(payload);
  } else {
    console.log(payload);
  }
}

function jsonResponse(
  body: unknown,
  status = 200,
  extraHeaders?: Record<string, string>,
): Response {
  const headers = new Headers({
    "Content-Type": "application/json; charset=utf-8",
    "Cache-Control": "no-store",
    ...CORS_HEADERS,
    ...extraHeaders,
  });
  return new Response(JSON.stringify(body), { status, headers });
}

function errorResponse(status: number, message: string, code?: string): Response {
  return jsonResponse(code ? { error: message, code } : { error: message }, status);
}

function decodeUtf8Json(bytes: Uint8Array): { ok: true; value: unknown } | { ok: false; error: string } {
  let text: string;
  try {
    text = new TextDecoder("utf-8", { fatal: true }).decode(bytes);
  } catch {
    return { ok: false, error: "Request body must be valid UTF-8." };
  }
  try {
    return { ok: true, value: JSON.parse(text) };
  } catch {
    return { ok: false, error: "Request body must be valid JSON." };
  }
}

function collectRecipeHarnessesAndModels(
  recipe: RecipeSpec,
  calls: CallTrace[],
): { harnesses: string[]; models: string[] } {
  const harnessSet = new Set<string>();
  const modelSet = new Set<string>();

  for (const call of calls) {
    const h = (call.harness ?? call.backend ?? "").trim();
    if (h) {
      harnessSet.add(h);
    }
    if (call.model && call.model !== "unknown") {
      modelSet.add(call.model);
    }
  }

  if (harnessSet.size === 0 || modelSet.size === 0) {
    for (const node of Object.values(recipe.nodes)) {
      if (!node) {
        continue;
      }
      if (node.harness) {
        harnessSet.add(node.harness);
      }
      if (node.model) {
        modelSet.add(node.model);
      }
    }
    for (const reviewer of recipe.reviewers ?? []) {
      if (reviewer.harness) {
        harnessSet.add(reviewer.harness);
      }
      if (reviewer.model) {
        modelSet.add(reviewer.model);
      }
    }
  }

  return {
    harnesses: Array.from(harnessSet).sort(),
    models: Array.from(modelSet).sort(),
  };
}

function inferTrackKind(
  trackId: string,
  explicit?: TrackKind,
  hasReviewSignals = false,
  hasTuringSignals = false,
): TrackKind {
  if (explicit === "coding" || explicit === "review" || explicit === "turing") {
    return explicit;
  }
  const known = DEFAULT_TRACKS.find((t) => t.id === trackId);
  if (known) {
    return known.kind;
  }
  if (hasTuringSignals || trackId.includes("turing")) {
    return "turing";
  }
  if (hasReviewSignals || trackId.includes("review")) {
    return "review";
  }
  return "coding";
}

function buildPendingEntries(
  bundle: SubmissionBundleV1,
  submissionId: string,
  createdAt: string,
  authUser: AuthenticatedUser | null,
): LeaderboardEntry[] {
  const author = authUser ? authUser.github_login : bundle.author;
  const entries: LeaderboardEntry[] = [];
  for (const run of bundle.runs) {
    const recipe = bundle.recipes[run.recipe_id];
    if (!recipe) {
      continue;
    }
    const normalizedCalls: CallTrace[] = run.calls.map((call) => ({
      ...call,
      harness: call.harness ?? call.backend ?? "unknown",
    }));
    const { harnesses, models } = collectRecipeHarnessesAndModels(recipe, normalizedCalls);
    const hasTuringSignals =
      (run.scene_responses !== undefined && Object.keys(run.scene_responses).length > 0) ||
      (run.claimed_score.turing_fact_retention !== undefined &&
        run.claimed_score.turing_fact_retention !== null) ||
      (run.claimed_score.turing_anti_slop !== undefined &&
        run.claimed_score.turing_anti_slop !== null) ||
      (run.claimed_score.turing_meme_balance !== undefined &&
        run.claimed_score.turing_meme_balance !== null);
    const hasReviewSignals =
      !hasTuringSignals &&
      (run.claimed_score.review_f1 !== null ||
        (run.case_results !== undefined && run.case_results.length > 0) ||
        (run.case_responses !== undefined && Object.keys(run.case_responses).length > 0));
    const trackKind = inferTrackKind(run.track_id, run.track_kind, hasReviewSignals, hasTuringSignals);
    const entryId = `${submissionId}::${run.track_id}::${run.recipe_id}`;

    entries.push({
      entry_id: entryId,
      submission_id: submissionId,
      created_at: createdAt,
      author,
      author_github_login: authUser?.github_login ?? null,
      author_avatar_url: authUser?.avatar_url ?? null,
      author_profile_url: authUser?.profile_url ?? null,
      trust_tier: "pending",
      track_id: run.track_id,
      track_kind: trackKind,
      recipe_id: run.recipe_id,
      recipe_name: recipe.name ?? run.recipe_id,
      recipe_fingerprint: run.recipe_fingerprint,
      topology: recipe.topology,
      harnesses,
      models,
      recipe,
      submission_count: 1,
      score: run.claimed_score,
      trace_notice: DEFAULT_TRACE_NOTICE,
      changed_lines: run.changed_lines ?? 0,
      reference_diff_lines: run.reference_diff_lines ?? 0,
      failed_calls: normalizedCalls.filter((c) => !c.ok).length,
      calls: normalizedCalls,
      unified_diff: run.unified_diff ?? "",
      case_results: run.case_results ?? [],
    });
  }
  return entries;
}

function buildEntryInsertStatement(env: Env, entry: LeaderboardEntry): D1PreparedStatement {
  const passedTests =
    typeof entry.score.passed_tests === "number" ? Math.floor(entry.score.passed_tests) : null;
  const totalTests =
    typeof entry.score.total_tests === "number" ? Math.floor(entry.score.total_tests) : null;
  const timedOut = entry.score.timed_out === true ? 1 : 0;

  return env.DB.prepare(
    `INSERT INTO entries (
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
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    ON CONFLICT(entry_id) DO UPDATE SET
      track_id = excluded.track_id,
      track_kind = excluded.track_kind,
      recipe_id = excluded.recipe_id,
      recipe_fingerprint = excluded.recipe_fingerprint,
      topology = excluded.topology,
      harnesses_json = excluded.harnesses_json,
      models_json = excluded.models_json,
      trust_tier = excluded.trust_tier,
      pass_rate = excluded.pass_rate,
      wall_seconds = excluded.wall_seconds,
      estimated_total_usd = excluded.estimated_total_usd,
      passed_tests = excluded.passed_tests,
      total_tests = excluded.total_tests,
      timed_out = excluded.timed_out,
      author_github_login = excluded.author_github_login,
      author_avatar_url = excluded.author_avatar_url,
      author_profile_url = excluded.author_profile_url,
      payload_json = excluded.payload_json
    WHERE entries.submission_id = excluded.submission_id`,
  ).bind(
    entry.entry_id,
    entry.submission_id,
    entry.track_id,
    entry.track_kind,
    entry.recipe_id,
    entry.recipe_fingerprint,
    entry.topology,
    JSON.stringify(entry.harnesses),
    JSON.stringify(entry.models),
    entry.trust_tier,
    entry.score.pass_rate,
    entry.score.wall_seconds,
    entry.score.estimated_total_usd,
    passedTests,
    totalTests,
    timedOut,
    entry.author_github_login ?? null,
    entry.author_avatar_url ?? null,
    entry.author_profile_url ?? null,
    JSON.stringify(entry),
  );
}

function isTrackKind(value: unknown): value is TrackKind {
  return value === "coding" || value === "review" || value === "turing";
}

function isLeaderboardEntryRecord(value: unknown): value is LeaderboardEntry {
  return (
    isRecord(value) &&
    typeof value.entry_id === "string" &&
    typeof value.submission_id === "string" &&
    typeof value.track_id === "string" &&
    isTrackKind(value.track_kind) &&
    typeof value.recipe_id === "string" &&
    typeof value.recipe_fingerprint === "string" &&
    typeof value.topology === "string" &&
    Array.isArray(value.harnesses) &&
    Array.isArray(value.models) &&
    isRecord(value.score) &&
    typeof value.score.pass_rate === "number" &&
    typeof value.score.wall_seconds === "number"
  );
}

function parseStaticLeaderboardPayload(
  parsed: unknown,
): { tracks: TrackInfo[]; entries: LeaderboardEntry[] } {
  if (!isRecord(parsed)) {
    return { tracks: [...DEFAULT_TRACKS], entries: [] };
  }

  const tracks: TrackInfo[] = [];
  if (Array.isArray(parsed.tracks)) {
    for (const item of parsed.tracks) {
      if (
        isRecord(item) &&
        typeof item.id === "string" &&
        typeof item.title === "string" &&
        (item.kind === "coding" || item.kind === "review" || item.kind === "turing")
      ) {
        tracks.push({ id: item.id, title: item.title, kind: item.kind });
      }
    }
  }

  const entries: LeaderboardEntry[] = [];
  if (Array.isArray(parsed.entries)) {
    for (const item of parsed.entries) {
      if (isLeaderboardEntryRecord(item)) {
        entries.push(item);
      }
    }
  }

  return {
    tracks: tracks.length > 0 ? tracks : [...DEFAULT_TRACKS],
    entries,
  };
}

async function fetchStaticLeaderboardBase(
  request: Request,
  env: Env,
): Promise<{ tracks: TrackInfo[]; entries: LeaderboardEntry[] }> {
  try {
    const assetUrl = new URL("/data/leaderboard.json", request.url);
    const assetRes = await env.ASSETS.fetch(new Request(assetUrl.toString(), { method: "GET" }));
    if (assetRes.ok) {
      const base = parseStaticLeaderboardPayload(await assetRes.json());
      if (base.entries.length > 0) {
        return base;
      }
    }
  } catch (error) {
    logEvent("error", "static_leaderboard_asset_fetch_failed", {
      error: error instanceof Error ? error.message : String(error),
    });
  }

  const remoteUrl = env.STATIC_LEADERBOARD_URL?.trim();
  if (remoteUrl && remoteUrl.startsWith("https://")) {
    try {
      const init = {
        method: "GET",
        headers: {
          Accept: "application/json",
          "User-Agent": "homobench-worker/0.5",
        },
        cf: { cacheTtl: 300, cacheEverything: true },
      } as RequestInit;
      const remoteRes = await fetch(remoteUrl, init);
      if (remoteRes.ok) {
        return parseStaticLeaderboardPayload(await remoteRes.json());
      }
      logEvent("error", "static_leaderboard_remote_status", {
        status: remoteRes.status,
      });
    } catch (error) {
      logEvent("error", "static_leaderboard_remote_fetch_failed", {
        error: error instanceof Error ? error.message : String(error),
      });
    }
  }

  return { tracks: [...DEFAULT_TRACKS], entries: [] };
}

function handleHealth(env: Env): Response {
  return jsonResponse({
    ok: true,
    service: "homobench",
    storage_backend: env.BUNDLES ? "r2" : "d1",
    github_oauth_configured: Boolean(env.GITHUB_CLIENT_ID && env.SESSION_SECRET),
    timestamp: new Date().toISOString(),
  });
}

async function loadHybridEntries(
  request: Request,
  env: Env,
  options: {
    allowedTiers: TrustTier[];
    trackFilter?: string | null;
    topologyFilter?: string | null;
  },
): Promise<{ tracksById: Map<string, TrackInfo>; merged: Map<string, LeaderboardEntry> }> {
  const { allowedTiers, trackFilter = null, topologyFilter = null } = options;

  const [base, d1Result] = await Promise.all([
    fetchStaticLeaderboardBase(request, env),
    (async () => {
      const placeholders = allowedTiers.map(() => "?").join(", ");
      const clauses = [`trust_tier IN (${placeholders})`];
      const binds: (string | number | null)[] = [...allowedTiers];

      if (trackFilter) {
        clauses.push("track_id = ?");
        binds.push(trackFilter);
      }
      if (topologyFilter) {
        clauses.push("topology = ?");
        binds.push(topologyFilter);
      }

      const sql = `SELECT entry_id, submission_id, track_id, track_kind, recipe_id, recipe_fingerprint, topology, harnesses_json, models_json, trust_tier, pass_rate, wall_seconds, estimated_total_usd, passed_tests, total_tests, timed_out, author_github_login, author_avatar_url, author_profile_url, payload_json
        FROM entries
        WHERE ${clauses.join(" AND ")}`;

      return env.DB.prepare(sql).bind(...binds).all<EntryRow>();
    })(),
  ]);

  const merged = new Map<string, LeaderboardEntry>();
  for (const entry of base.entries) {
    merged.set(entry.entry_id, entry);
  }

  for (const row of d1Result.results) {
    try {
      const parsed = JSON.parse(row.payload_json) as LeaderboardEntry;
      const mergedScore = {
        ...parsed.score,
        ...(row.passed_tests !== null && row.passed_tests !== undefined
          ? { passed_tests: row.passed_tests }
          : {}),
        ...(row.total_tests !== null && row.total_tests !== undefined
          ? { total_tests: row.total_tests }
          : {}),
        ...(row.timed_out === 1 ? { timed_out: true } : {}),
      };
      merged.set(row.entry_id, {
        ...parsed,
        entry_id: row.entry_id,
        submission_id: row.submission_id,
        track_id: row.track_id,
        track_kind: row.track_kind,
        recipe_id: row.recipe_id,
        recipe_fingerprint: row.recipe_fingerprint,
        topology: row.topology,
        trust_tier: row.trust_tier,
        author_github_login: row.author_github_login ?? parsed.author_github_login ?? null,
        author_avatar_url: row.author_avatar_url ?? parsed.author_avatar_url ?? null,
        author_profile_url: row.author_profile_url ?? parsed.author_profile_url ?? null,
        score: mergedScore,
      });
    } catch (error) {
      logEvent("error", "entry_payload_parse_failed", {
        entry_id: row.entry_id,
        error: error instanceof Error ? error.message : String(error),
      });
    }
  }

  const tracksById = new Map<string, TrackInfo>();
  for (const track of base.tracks) {
    tracksById.set(track.id, track);
  }
  for (const entry of merged.values()) {
    if (!tracksById.has(entry.track_id)) {
      tracksById.set(entry.track_id, {
        id: entry.track_id,
        title: entry.track_id,
        kind: entry.track_kind,
      });
    }
  }

  return { tracksById, merged };
}

async function handleGetLeaderboard(request: Request, env: Env): Promise<Response> {
  const url = new URL(request.url);
  const trackFilter = url.searchParams.get("track")?.trim() || null;
  const harnessFilter = url.searchParams.get("harness")?.trim().toLowerCase() || null;
  const topologyFilter = url.searchParams.get("topology")?.trim() || null;
  const tierFilter = url.searchParams.get("tier")?.trim() || null;
  const includePendingParam = url.searchParams.get("include_pending");
  const includePending = includePendingParam === "1" || includePendingParam === "true";

  const allowedTiers: TrustTier[] = includePending
    ? ["diff-verified", "official", "pending"]
    : ["diff-verified", "official"];

  const { tracksById, merged } = await loadHybridEntries(request, env, {
    allowedTiers,
    trackFilter,
    topologyFilter,
  });

  // Compute submission_count per recipe_fingerprint using distinct submission_id values.
  const submissionsByFingerprint = new Map<string, Set<string>>();
  for (const entry of merged.values()) {
    let subs = submissionsByFingerprint.get(entry.recipe_fingerprint);
    if (!subs) {
      subs = new Set<string>();
      submissionsByFingerprint.set(entry.recipe_fingerprint, subs);
    }
    subs.add(entry.submission_id);
  }

  const filteredEntries: LeaderboardEntry[] = [];
  for (const entry of merged.values()) {
    if (trackFilter && entry.track_id !== trackFilter) {
      continue;
    }
    if (topologyFilter && entry.topology !== topologyFilter) {
      continue;
    }
    if (tierFilter && entry.trust_tier !== tierFilter) {
      continue;
    }
    if (
      harnessFilter &&
      !entry.harnesses.some((h) => h.toLowerCase() === harnessFilter)
    ) {
      continue;
    }
    const count = submissionsByFingerprint.get(entry.recipe_fingerprint)?.size ?? 1;
    const isTuring = entry.track_kind === "turing" || entry.track_id === "t6_homo_turing";
    const safeCases = isTuring
      ? (entry.case_results ?? []).map((c) => ({ ...c, response: "" }))
      : entry.case_results;
    filteredEntries.push({
      ...entry,
      case_results: safeCases,
      submission_count: Math.max(1, count),
    });
  }

  filteredEntries.sort((a, b) => {
    if (b.score.pass_rate !== a.score.pass_rate) {
      return b.score.pass_rate - a.score.pass_rate;
    }
    return a.score.wall_seconds - b.score.wall_seconds;
  });

  const payload: LeaderboardPayload = {
    schema_version: 2,
    generated_at: new Date().toISOString(),
    source: "hybrid",
    tracks: Array.from(tracksById.values()).sort(compareTrackOrder),
    entries: filteredEntries,
  };

  return jsonResponse(payload, 200);
}

async function handleGetSubmission(
  request: Request,
  env: Env,
  rawId: string,
): Promise<Response> {
  let submissionId: string;
  try {
    submissionId = decodeURIComponent(rawId);
  } catch {
    return errorResponse(400, "Invalid submission ID encoding.");
  }

  if (!isValidSubmissionId(submissionId)) {
    return errorResponse(400, "Invalid submission ID format.");
  }

  const row = await env.DB.prepare(
    `SELECT id, bundle_sha256, author, author_github_login, author_avatar_url, author_profile_url, trust_tier, created_at, verified_at, raw_r2_key, bundle_size_bytes
     FROM submissions
     WHERE id = ?`,
  )
    .bind(submissionId)
    .first<SubmissionRow>();

  if (!row) {
    return errorResponse(404, "Submission not found.");
  }

  let rawBytes: ArrayBuffer | null = null;
  let rawText: string | null = null;
  if (row.raw_r2_key.startsWith(D1_BLOB_KEY_PREFIX) || !env.BUNDLES) {
    const blobRow = await env.DB.prepare(
      "SELECT raw_json FROM submission_blobs WHERE submission_id = ?",
    )
      .bind(row.id)
      .first<{ raw_json: string }>();
    if (!blobRow) {
      logEvent("error", "d1_bundle_missing", {
        submission_id: row.id,
        raw_r2_key: row.raw_r2_key,
      });
      return errorResponse(404, "Submission bundle object not found.");
    }
    rawText = blobRow.raw_json;
    const encoded = new TextEncoder().encode(rawText);
    rawBytes = encoded.buffer.slice(encoded.byteOffset, encoded.byteOffset + encoded.byteLength);
  } else {
    const object = await env.BUNDLES.get(row.raw_r2_key);
    if (!object) {
      logEvent("error", "r2_bundle_missing", {
        submission_id: row.id,
        raw_r2_key: row.raw_r2_key,
      });
      return errorResponse(404, "Submission bundle object not found.");
    }
    const urlCheck = new URL(request.url);
    if (urlCheck.searchParams.get("raw") === "1") {
      rawBytes = await object.arrayBuffer();
    } else {
      rawText = await object.text();
    }
  }

  const url = new URL(request.url);
  const rawMode = url.searchParams.get("raw") === "1";
  const metadataHeaders: Record<string, string> = {
    "X-HomoBench-Submission-Id": row.id,
    "X-HomoBench-Bundle-Sha256": row.bundle_sha256,
    "X-HomoBench-Trust-Tier": row.trust_tier,
  };

  if (rawMode) {
    // Secret-free CI downloads ?raw=1 only for pending submissions; finalized raw bundles require admin auth
    // so T6 blind-arena response texts cannot be correlated with model identities before voting.
    if (row.trust_tier !== "pending") {
      const adminAuth = await verifyBearerToken(
        request.headers.get("Authorization"),
        env.ADMIN_VERIFY_TOKEN,
      );
      if (adminAuth !== "ok") {
        return errorResponse(403, "Raw bundle download is restricted after verification.");
      }
    }
    return new Response(rawBytes ?? new Uint8Array(), {
      status: 200,
      headers: new Headers({
        "Content-Type": "application/json; charset=utf-8",
        "Cache-Control": "no-store",
        ...CORS_HEADERS,
        ...metadataHeaders,
      }),
    });
  }

  let bundle: unknown;
  try {
    bundle = JSON.parse(rawText ?? new TextDecoder("utf-8").decode(rawBytes ?? new Uint8Array()));
  } catch (error) {
    logEvent("error", "r2_bundle_corrupt", {
      submission_id: row.id,
      error: error instanceof Error ? error.message : String(error),
    });
    return errorResponse(500, "Stored submission bundle is not valid JSON.");
  }

  // Redact T6 Turing response texts on public JSON inspection so blind PK identities stay isolated.
  if (isRecord(bundle) && Array.isArray(bundle.runs)) {
    bundle = {
      ...bundle,
      runs: bundle.runs.map((run) => {
        if (!isRecord(run)) return run;
        if (run.track_kind === "turing" || run.track_id === "t6_homo_turing") {
          return {
            ...run,
            scene_responses: {},
            case_results: Array.isArray(run.case_results)
              ? run.case_results.map((c) => (isRecord(c) ? { ...c, response: "" } : c))
              : [],
          };
        }
        return run;
      }),
    };
  }

  return jsonResponse(
    {
      submission_id: row.id,
      bundle_sha256: row.bundle_sha256,
      author: row.author,
      author_github_login: row.author_github_login,
      author_avatar_url: row.author_avatar_url,
      author_profile_url: row.author_profile_url,
      trust_tier: row.trust_tier,
      created_at: row.created_at,
      verified_at: row.verified_at,
      raw_r2_key: row.raw_r2_key,
      bundle_size_bytes: row.bundle_size_bytes,
      raw_bundle_url: `/api/submissions/${row.id}?raw=1`,
      bundle,
    },
    200,
    metadataHeaders,
  );
}

async function dispatchRegradeWorkflow(
  env: Env,
  requestOrigin: string,
  submissionId: string,
  bundleSha256: string,
): Promise<void> {
  const token = env.GITHUB_DISPATCH_TOKEN;
  const repo = env.GITHUB_REPO;
  if (!token || !repo) {
    return;
  }

  const apiBase = (env.PUBLIC_API_BASE || requestOrigin).replace(/\/+$/, "");
  const dispatchUrl = `https://api.github.com/repos/${repo}/dispatches`;

  try {
    const res = await fetch(dispatchUrl, {
      method: "POST",
      headers: {
        Authorization: `Bearer ${token}`,
        Accept: "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "homobench-arena-worker/0.2.0",
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        event_type: "regrade_submission",
        client_payload: {
          submission_id: submissionId,
          bundle_sha256: bundleSha256,
          api_base: apiBase,
        },
      }),
    });

    logEvent(res.ok ? "info" : "error", "github_dispatch_completed", {
      submission_id: submissionId,
      repo,
      status: res.status,
    });
  } catch (error) {
    logEvent("error", "github_dispatch_failed", {
      submission_id: submissionId,
      repo,
      error: error instanceof Error ? error.message : String(error),
    });
  }
}

async function handleCreateSubmission(
  request: Request,
  env: Env,
  ctx: ExecutionContext,
): Promise<Response> {
  const needsAuth = isSubmissionAuthRequired(env);
  if (needsAuth && !env.SESSION_SECRET) {
    return errorResponse(
      503,
      "GitHub submission auth is not configured (set SESSION_SECRET/GITHUB_CLIENT_ID or ALLOW_UNAUTHENTICATED_DEV=true for local dev).",
    );
  }
  const mayHaveAuth = Boolean(
    env.SESSION_SECRET &&
      (request.headers.get("Authorization") ||
        request.headers.get("Cookie")?.includes("homobench_session=")),
  );
  const authUser = needsAuth || mayHaveAuth ? await resolveAuthenticatedUser(request, env) : null;
  if (needsAuth && !authUser) {
    return errorResponse(
      401,
      "GitHub authentication required. Sign in on the web or run `python -m homobench login`.",
    );
  }

  const bodyResult = await readBodyWithLimit(request, MAX_BUNDLE_BYTES);
  if (!bodyResult.ok) {
    return errorResponse(bodyResult.status, bodyResult.error);
  }

  const parsed = decodeUtf8Json(bodyResult.bytes);
  if (!parsed.ok) {
    return errorResponse(400, parsed.error);
  }

  const validated = validateSubmissionBundle(parsed.value);
  if (!validated.ok) {
    return errorResponse(validated.status, validated.error);
  }

  const bundle = validated.value;
  const authoritativeAuthor = authUser ? authUser.github_login : bundle.author;
  const bundleSha256 = await sha256Hex(bodyResult.bytes);
  // Always generate an immutable server-side submission ID; ignore any client-supplied value.
  const submissionId = `sub_${crypto.randomUUID().replaceAll("-", "").slice(0, 16)}`;
  const useR2 = Boolean(env.BUNDLES);
  if (!useR2 && bodyResult.bytes.byteLength > MAX_D1_BLOB_BYTES) {
    return errorResponse(
      413,
      `Bundle exceeds D1 fallback limit (${MAX_D1_BLOB_BYTES} bytes); enable R2 for larger uploads.`,
    );
  }
  const rawR2Key = useR2
    ? `bundles/${submissionId}.json`
    : `${D1_BLOB_KEY_PREFIX}${submissionId}`;
  const createdAt = new Date().toISOString();

  if (env.BUNDLES) {
    await env.BUNDLES.put(rawR2Key, bodyResult.bytes, {
      httpMetadata: {
        contentType: "application/json; charset=utf-8",
      },
      customMetadata: {
        submission_id: submissionId,
        bundle_sha256: bundleSha256,
        ...(authUser ? { author_github_login: authUser.github_login } : {}),
      },
    });
  }

  const pendingEntries = buildPendingEntries(bundle, submissionId, createdAt, authUser);
  const statements: D1PreparedStatement[] = [
    env.DB.prepare(
      `INSERT INTO submissions (
        id,
        bundle_sha256,
        author,
        author_github_login,
        author_avatar_url,
        author_profile_url,
        trust_tier,
        created_at,
        verified_at,
        raw_r2_key,
        bundle_size_bytes
      ) VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, NULL, ?, ?)`,
    ).bind(
      submissionId,
      bundleSha256,
      authoritativeAuthor,
      authUser?.github_login ?? null,
      authUser?.avatar_url ?? null,
      authUser?.profile_url ?? null,
      createdAt,
      rawR2Key,
      bodyResult.bytes.byteLength,
    ),
    ...(useR2
      ? []
      : [
          env.DB.prepare(
            `INSERT INTO submission_blobs (submission_id, raw_json, created_at) VALUES (?, ?, ?)`,
          ).bind(submissionId, new TextDecoder("utf-8").decode(bodyResult.bytes), createdAt),
        ]),
    ...pendingEntries.map((entry) => buildEntryInsertStatement(env, entry)),
  ];

  try {
    await env.DB.batch(statements);
  } catch (error) {
    if (env.BUNDLES) {
      ctx.waitUntil(
        env.BUNDLES.delete(rawR2Key).catch((cleanupError: unknown) => {
          logEvent("error", "r2_cleanup_failed", {
            submission_id: submissionId,
            raw_r2_key: rawR2Key,
            error: cleanupError instanceof Error ? cleanupError.message : String(cleanupError),
          });
        }),
      );
    }
    logEvent("error", "submission_d1_insert_failed", {
      submission_id: submissionId,
      error: error instanceof Error ? error.message : String(error),
    });
    return errorResponse(500, "Failed to persist submission metadata.");
  }

  if (env.GITHUB_DISPATCH_TOKEN && env.GITHUB_REPO) {
    const requestOrigin = new URL(request.url).origin;
    ctx.waitUntil(dispatchRegradeWorkflow(env, requestOrigin, submissionId, bundleSha256));
  }

  logEvent("info", "submission_created", {
    submission_id: submissionId,
    bundle_sha256: bundleSha256,
    bundle_size_bytes: bodyResult.bytes.byteLength,
    entries_count: pendingEntries.length,
  });

  return jsonResponse(
    {
      submission_id: submissionId,
      bundle_sha256: bundleSha256,
      trust_tier: "pending",
      author: authoritativeAuthor,
      author_github_login: authUser?.github_login ?? null,
      author_avatar_url: authUser?.avatar_url ?? null,
      author_profile_url: authUser?.profile_url ?? null,
    },
    202,
  );
}

async function handleAdminVerify(request: Request, env: Env): Promise<Response> {
  const authResult = await verifyBearerToken(
    request.headers.get("Authorization"),
    env.ADMIN_VERIFY_TOKEN,
  );
  if (authResult === "misconfigured") {
    return errorResponse(503, "Verification endpoint is not configured.");
  }
  if (authResult === "unauthorized") {
    return errorResponse(401, "Unauthorized.");
  }

  const bodyResult = await readBodyWithLimit(request, MAX_BUNDLE_BYTES);
  if (!bodyResult.ok) {
    return errorResponse(bodyResult.status, bodyResult.error);
  }

  const parsed = decodeUtf8Json(bodyResult.bytes);
  if (!parsed.ok) {
    return errorResponse(400, parsed.error);
  }

  const validated = validateAdminVerifyRequest(parsed.value);
  if (!validated.ok) {
    return errorResponse(validated.status, validated.error);
  }

  const payload = validated.value;
  const existing = await env.DB.prepare(
    `SELECT id, bundle_sha256, author, author_github_login, author_avatar_url, author_profile_url, trust_tier, created_at, verified_at, raw_r2_key, bundle_size_bytes
     FROM submissions
     WHERE id = ?`,
  )
    .bind(payload.submission_id)
    .first<SubmissionRow>();

  if (!existing) {
    return errorResponse(404, "Submission not found.");
  }
  if (existing.bundle_sha256 !== payload.bundle_sha256) {
    return errorResponse(409, "bundle_sha256 digest mismatch.");
  }
  if (existing.trust_tier !== "pending") {
    if (existing.trust_tier === payload.trust_tier) {
      return jsonResponse({
        submission_id: existing.id,
        bundle_sha256: existing.bundle_sha256,
        trust_tier: existing.trust_tier,
        idempotent: true,
        verified_at: existing.verified_at,
      });
    }
    return errorResponse(
      409,
      `Submission already finalized as "${existing.trust_tier}".`,
    );
  }

  const verifiedAt = new Date().toISOString();
  const entriesToInsert: LeaderboardEntry[] =
    payload.trust_tier === "rejected"
      ? []
      : (payload.verified_entries ?? []).map((entry) => {
          const hasVerifiedGitHub = Boolean(existing.author_github_login);
          return {
            ...entry,
            submission_id: existing.id,
            entry_id: entry.entry_id || `${existing.id}::${entry.track_id}::${entry.recipe_id}`,
            trust_tier: payload.trust_tier,
            author: hasVerifiedGitHub ? existing.author : entry.author || existing.author,
            author_github_login: existing.author_github_login ?? null,
            author_avatar_url: existing.author_avatar_url ?? null,
            author_profile_url: existing.author_profile_url ?? null,
            created_at: entry.created_at || existing.created_at,
          };
        });

  // Single atomic D1 batch: conditional DELETE + conditional INSERTs + CAS UPDATE.
  // If the CAS predicate is false, 0 rows are touched across every statement; if any statement fails,
  // the entire batch rolls back so retries can safely recover.
  const atomicStatements: D1PreparedStatement[] = [
    env.DB.prepare(
      `DELETE FROM entries
       WHERE submission_id = ?
         AND EXISTS (
           SELECT 1 FROM submissions
           WHERE id = ? AND bundle_sha256 = ? AND trust_tier = 'pending'
         )`,
    ).bind(existing.id, payload.submission_id, payload.bundle_sha256),
    ...entriesToInsert.map((entry) => {
      const passedTests =
        typeof entry.score.passed_tests === "number" ? Math.floor(entry.score.passed_tests) : null;
      const totalTests =
        typeof entry.score.total_tests === "number" ? Math.floor(entry.score.total_tests) : null;
      const timedOut = entry.score.timed_out === true ? 1 : 0;

      return env.DB.prepare(
        `INSERT INTO entries (
          entry_id, submission_id, track_id, track_kind, recipe_id,
          recipe_fingerprint, topology, harnesses_json, models_json,
          trust_tier, pass_rate, wall_seconds, estimated_total_usd,
          passed_tests, total_tests, timed_out,
          author_github_login, author_avatar_url, author_profile_url,
          payload_json
        )
        SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
        WHERE EXISTS (
          SELECT 1 FROM submissions
          WHERE id = ? AND bundle_sha256 = ? AND trust_tier = 'pending'
        )`,
      ).bind(
        entry.entry_id,
        entry.submission_id,
        entry.track_id,
        entry.track_kind,
        entry.recipe_id,
        entry.recipe_fingerprint,
        entry.topology,
        JSON.stringify(entry.harnesses),
        JSON.stringify(entry.models),
        entry.trust_tier,
        entry.score.pass_rate,
        entry.score.wall_seconds,
        entry.score.estimated_total_usd,
        passedTests,
        totalTests,
        timedOut,
        entry.author_github_login ?? null,
        entry.author_avatar_url ?? null,
        entry.author_profile_url ?? null,
        JSON.stringify(entry),
        payload.submission_id,
        payload.bundle_sha256,
      );
    }),
    env.DB.prepare(
      `UPDATE submissions
       SET trust_tier = ?, verified_at = ?
       WHERE id = ? AND bundle_sha256 = ? AND trust_tier = 'pending'`,
    ).bind(payload.trust_tier, verifiedAt, payload.submission_id, payload.bundle_sha256),
  ];

  const batchResults = await env.DB.batch(atomicStatements);
  const casResult = batchResults[batchResults.length - 1];

  if (!casResult || (casResult.meta.changes ?? 0) !== 1) {
    const reread = await env.DB.prepare(
      `SELECT id, bundle_sha256, trust_tier, verified_at FROM submissions WHERE id = ?`,
    )
      .bind(payload.submission_id)
      .first<Pick<SubmissionRow, "id" | "bundle_sha256" | "trust_tier" | "verified_at">>();

    if (!reread) {
      return errorResponse(404, "Submission not found.");
    }
    if (reread.bundle_sha256 !== payload.bundle_sha256) {
      return errorResponse(409, "bundle_sha256 digest mismatch.");
    }
    if (reread.trust_tier === payload.trust_tier) {
      return jsonResponse({
        submission_id: reread.id,
        bundle_sha256: reread.bundle_sha256,
        trust_tier: reread.trust_tier,
        idempotent: true,
        verified_at: reread.verified_at,
      });
    }
    return errorResponse(
      409,
      `Submission already finalized as "${reread.trust_tier}".`,
    );
  }

  logEvent("info", "submission_verified", {
    submission_id: existing.id,
    bundle_sha256: existing.bundle_sha256,
    trust_tier: payload.trust_tier,
    entries_count: entriesToInsert.length,
  });

  return jsonResponse({
    submission_id: existing.id,
    bundle_sha256: existing.bundle_sha256,
    trust_tier: payload.trust_tier,
    idempotent: false,
    verified_at: verifiedAt,
    entries_count: entriesToInsert.length,
  });
}

async function readTeaCounts(env: Env, targetKey: string): Promise<{ count: number; total: number }> {
  const [targetRow, totalRow] = await Promise.all([
    env.DB.prepare("SELECT count FROM tea_offerings WHERE target_key = ?")
      .bind(targetKey)
      .first<Pick<TeaOfferingRow, "count">>(),
    env.DB.prepare("SELECT COALESCE(SUM(count), 0) AS total FROM tea_offerings").first<{
      total: number | null;
    }>(),
  ]);
  return {
    count: Number(targetRow?.count ?? 0),
    total: Number(totalRow?.total ?? 0),
  };
}

async function readAllTeaCounts(env: Env): Promise<{ counts: Record<string, number>; total: number }> {
  const [rowsRes, totalRow] = await Promise.all([
    env.DB.prepare(
      "SELECT target_key, count FROM tea_offerings ORDER BY count DESC, updated_at DESC LIMIT 500",
    ).all<Pick<TeaOfferingRow, "target_key" | "count">>(),
    env.DB.prepare("SELECT COALESCE(SUM(count), 0) AS total FROM tea_offerings").first<{
      total: number | null;
    }>(),
  ]);
  const counts: Record<string, number> = {};
  for (const row of rowsRes.results) {
    counts[row.target_key] = Number(row.count ?? 0);
  }
  return { counts, total: Number(totalRow?.total ?? 0) };
}

async function handleGetTea(request: Request, env: Env): Promise<Response> {
  const url = new URL(request.url);
  const allParam = url.searchParams.get("all");
  if (allParam === "1" || allParam === "true") {
    const { counts, total } = await readAllTeaCounts(env);
    return jsonResponse({ counts, total });
  }
  const rawKey = url.searchParams.get("target_key")?.trim() || "global";
  if (!isValidTargetKey(rawKey)) {
    return errorResponse(400, "Invalid target_key.");
  }
  const { count, total } = await readTeaCounts(env, rawKey);
  return jsonResponse({ target_key: rawKey, count, total });
}

async function handlePostTea(request: Request, env: Env): Promise<Response> {
  let targetKey = "global";
  const bodyResult = await readBodyWithLimit(request, MAX_SMALL_JSON_BYTES);
  if (!bodyResult.ok) {
    return errorResponse(bodyResult.status, bodyResult.error);
  }
  if (bodyResult.bytes.byteLength > 0) {
    const parsed = decodeUtf8Json(bodyResult.bytes);
    if (!parsed.ok) {
      return errorResponse(400, parsed.error);
    }
    if (!isRecord(parsed.value)) {
      return errorResponse(400, "Request body must be a JSON object.");
    }
    if (parsed.value.target_key !== undefined) {
      if (typeof parsed.value.target_key !== "string" || !isValidTargetKey(parsed.value.target_key.trim())) {
        return errorResponse(400, "Invalid target_key.");
      }
      targetKey = parsed.value.target_key.trim();
    }
  }

  const now = new Date().toISOString();
  await env.DB.prepare(
    `INSERT INTO tea_offerings (target_key, count, updated_at)
     VALUES (?, 1, ?)
     ON CONFLICT(target_key) DO UPDATE SET
       count = count + 1,
       updated_at = excluded.updated_at`,
  )
    .bind(targetKey, now)
    .run();

  const { count, total } = await readTeaCounts(env, targetKey);
  return jsonResponse({ target_key: targetKey, count, total });
}

function getCryptoRandomIndex(length: number): number {
  const buf = new Uint32Array(1);
  crypto.getRandomValues(buf);
  return (buf[0] ?? 0) % length;
}

function extractTuringSceneMap(
  entries: LeaderboardEntry[],
): Map<string, Array<{ entry: LeaderboardEntry; text: string }>> {
  const byScene = new Map<string, Array<{ entry: LeaderboardEntry; text: string }>>();
  for (const entry of entries) {
    if (entry.track_id !== "t6_homo_turing" && entry.track_kind !== "turing") {
      continue;
    }
    for (const item of entry.case_results ?? []) {
      const sceneId = item.id?.trim();
      const text = typeof item.response === "string" ? item.response.trim() : "";
      if (!sceneId || !text) {
        continue;
      }
      let list = byScene.get(sceneId);
      if (!list) {
        list = [];
        byScene.set(sceneId, list);
      }
      if (!list.some((x) => x.entry.entry_id === entry.entry_id)) {
        list.push({ entry, text });
      }
    }
  }
  return byScene;
}

function toRevealedIdentity(entry: LeaderboardEntry, sceneId?: string) {
  const sceneCase = sceneId
    ? (entry.case_results ?? []).find((c) => c.id === sceneId)
    : undefined;
  return {
    entry_id: entry.entry_id,
    recipe_id: entry.recipe_id,
    recipe_name: entry.recipe_name,
    harnesses: entry.harnesses,
    models: entry.models,
    author: entry.author,
    author_github_login: entry.author_github_login ?? null,
    author_avatar_url: entry.author_avatar_url ?? null,
    author_profile_url: entry.author_profile_url ?? null,
    fact_retention: sceneCase?.fact_retention ?? entry.score.turing_fact_retention ?? null,
    anti_slop_score: sceneCase?.anti_slop_score ?? entry.score.turing_anti_slop ?? null,
    meme_balance: sceneCase?.meme_balance ?? entry.score.turing_meme_balance ?? null,
    overall_score: sceneCase?.score ?? entry.score.pass_rate,
    score: entry.score,
  };
}

async function handleGetTuringMatchup(request: Request, env: Env): Promise<Response> {
  if (!env.SESSION_SECRET) {
    return errorResponse(503, "Turing arena signing secret (SESSION_SECRET) is not configured.");
  }

  const url = new URL(request.url);
  const requestedSceneId = url.searchParams.get("scene_id")?.trim() || null;
  const { merged } = await loadHybridEntries(request, env, {
    allowedTiers: ["diff-verified", "official"],
  });

  const sceneMap = extractTuringSceneMap(Array.from(merged.values()));
  const eligibleScenes = Array.from(sceneMap.entries())
    .filter(([, candidates]) => candidates.length >= 2)
    .map(([id]) => id)
    .sort();

  if (eligibleScenes.length === 0) {
    return errorResponse(404, "Not enough t6_homo_turing entries to form a matchup yet.");
  }

  let sceneId: string;
  if (requestedSceneId) {
    if (!eligibleScenes.includes(requestedSceneId)) {
      return errorResponse(
        404,
        `Not enough t6_homo_turing entries for scene "${requestedSceneId}".`,
      );
    }
    sceneId = requestedSceneId;
  } else {
    sceneId = eligibleScenes[getCryptoRandomIndex(eligibleScenes.length)]!;
  }

  const candidates = sceneMap.get(sceneId) ?? [];
  const firstIdx = getCryptoRandomIndex(candidates.length);
  let secondIdx = getCryptoRandomIndex(candidates.length - 1);
  if (secondIdx >= firstIdx) {
    secondIdx += 1;
  }

  const left = candidates[firstIdx]!;
  const right = candidates[secondIdx]!;
  const matchupId = `tm_${crypto.randomUUID().replaceAll("-", "").slice(0, 16)}`;
  const exp = Math.floor(Date.now() / 1000) + TURING_REVEAL_TTL_SECONDS;

  const revealToken = await encryptRevealToken(
    {
      matchup_id: matchupId,
      scene_id: sceneId,
      left_entry_id: left.entry.entry_id,
      right_entry_id: right.entry.entry_id,
      exp,
    },
    env.SESSION_SECRET,
  );

  return jsonResponse({
    matchup_id: matchupId,
    scene_id: sceneId,
    scene_title: TURING_SCENE_TITLES[sceneId] ?? sceneId,
    available_scenes: eligibleScenes.map((id) => ({
      id,
      title: TURING_SCENE_TITLES[id] ?? id,
    })),
    left: { slot: "A", text: left.text },
    right: { slot: "B", text: right.text },
    reveal_token: revealToken,
  });
}

async function handlePostTuringVote(request: Request, env: Env): Promise<Response> {
  if (!env.SESSION_SECRET) {
    return errorResponse(503, "Turing arena signing secret (SESSION_SECRET) is not configured.");
  }

  const bodyResult = await readBodyWithLimit(request, MAX_SMALL_JSON_BYTES);
  if (!bodyResult.ok) {
    return errorResponse(bodyResult.status, bodyResult.error);
  }
  const parsed = decodeUtf8Json(bodyResult.bytes);
  if (!parsed.ok) {
    return errorResponse(400, parsed.error);
  }
  if (!isRecord(parsed.value)) {
    return errorResponse(400, "Request body must be a JSON object.");
  }
  const revealToken = parsed.value.reveal_token;
  const choice = parsed.value.choice;
  if (typeof revealToken !== "string" || revealToken.trim().length === 0) {
    return errorResponse(400, "reveal_token is required.");
  }
  if (choice !== "A" && choice !== "B") {
    return errorResponse(400, 'choice must be "A" or "B".');
  }

  const revealPayload = await decryptRevealToken(revealToken.trim(), env.SESSION_SECRET);
  if (!revealPayload) {
    return errorResponse(400, "Invalid, tampered, or expired reveal_token.");
  }

  const { merged } = await loadHybridEntries(request, env, {
    allowedTiers: ["diff-verified", "official"],
  });
  const leftEntry = merged.get(revealPayload.left_entry_id);
  const rightEntry = merged.get(revealPayload.right_entry_id);
  if (!leftEntry || !rightEntry) {
    return errorResponse(404, "One or both matchup entries are no longer available.");
  }

  const winnerEntryId = choice === "A" ? leftEntry.entry_id : rightEntry.entry_id;
  const authUser = await resolveAuthenticatedUser(request, env);
  const voterSource = authUser
    ? `gh:${authUser.github_id}`
    : `anon:${request.headers.get("CF-Connecting-IP") ?? "unknown"}:${request.headers.get("User-Agent") ?? "unknown"}`;
  const voterKey = (await sha256Hex(new TextEncoder().encode(voterSource))).slice(0, 24);
  const createdAt = new Date().toISOString();

  const insertResult = await env.DB.prepare(
    `INSERT OR IGNORE INTO turing_votes (
      id, scene_id, left_entry_id, right_entry_id, winner_entry_id, voter_key, created_at
    ) VALUES (?, ?, ?, ?, ?, ?, ?)`,
  )
    .bind(
      revealPayload.matchup_id,
      revealPayload.scene_id,
      leftEntry.entry_id,
      rightEntry.entry_id,
      winnerEntryId,
      voterKey,
      createdAt,
    )
    .run();

  if ((insertResult.meta.changes ?? 0) !== 1) {
    return errorResponse(409, "A vote has already been recorded for this matchup.");
  }

  const votesResult = await env.DB.prepare(
    `SELECT left_entry_id, right_entry_id, winner_entry_id
     FROM turing_votes
     WHERE scene_id = ?`,
  )
    .bind(revealPayload.scene_id)
    .all<Pick<TuringVoteRow, "left_entry_id" | "right_entry_id" | "winner_entry_id">>();

  const tally = new Map<string, { wins: number; appearances: number }>();
  for (const vote of votesResult.results) {
    for (const entryId of [vote.left_entry_id, vote.right_entry_id]) {
      let row = tally.get(entryId);
      if (!row) {
        row = { wins: 0, appearances: 0 };
        tally.set(entryId, row);
      }
      row.appearances += 1;
      if (vote.winner_entry_id === entryId) {
        row.wins += 1;
      }
    }
  }

  const entryStats = Array.from(tally.entries())
    .map(([entryId, counts]) => ({
      entry_id: entryId,
      wins: counts.wins,
      appearances: counts.appearances,
      win_rate: counts.appearances > 0 ? Number((counts.wins / counts.appearances).toFixed(4)) : 0,
    }))
    .sort((a, b) => b.wins - a.wins || b.win_rate - a.win_rate);

  const leftWins = tally.get(leftEntry.entry_id)?.wins ?? 0;
  const rightWins = tally.get(rightEntry.entry_id)?.wins ?? 0;

  return jsonResponse({
    matchup_id: revealPayload.matchup_id,
    scene_id: revealPayload.scene_id,
    choice,
    winner_entry_id: winnerEntryId,
    revealed: {
      A: toRevealedIdentity(leftEntry, revealPayload.scene_id),
      B: toRevealedIdentity(rightEntry, revealPayload.scene_id),
    },
    stats: {
      scene_id: revealPayload.scene_id,
      total_votes: votesResult.results.length,
      left_votes: leftWins,
      right_votes: rightWins,
      winner_entry_id: winnerEntryId,
      entries: entryStats,
    },
  });
}

const handler: WorkerHandler = {
  async fetch(request: Request, env: Env, ctx: ExecutionContext): Promise<Response> {
    const url = new URL(request.url);
    const { pathname } = url;

    if (!pathname.startsWith("/api/")) {
      return env.ASSETS.fetch(request);
    }

    if (request.method === "OPTIONS") {
      return new Response(null, { status: 204, headers: CORS_HEADERS });
    }

    try {
      if (pathname === "/api/health") {
        if (request.method !== "GET") {
          return errorResponse(405, "Method not allowed.");
        }
        return handleHealth(env);
      }

      if (pathname === "/api/auth/github/login") {
        if (request.method !== "GET") {
          return errorResponse(405, "Method not allowed.");
        }
        return await handleGitHubLogin(request, env);
      }

      if (pathname === "/api/auth/github/callback") {
        if (request.method !== "GET") {
          return errorResponse(405, "Method not allowed.");
        }
        return await handleGitHubCallback(request, env);
      }

      if (pathname === "/api/auth/me") {
        if (request.method !== "GET") {
          return errorResponse(405, "Method not allowed.");
        }
        return await handleAuthMe(request, env);
      }

      if (pathname === "/api/auth/logout") {
        if (request.method !== "POST") {
          return errorResponse(405, "Method not allowed.");
        }
        return handleAuthLogout(request);
      }

      if (pathname === "/api/auth/device/start") {
        if (request.method !== "POST") {
          return errorResponse(405, "Method not allowed.");
        }
        return await handleDeviceStart(env);
      }

      if (pathname === "/api/auth/device/poll") {
        if (request.method !== "POST") {
          return errorResponse(405, "Method not allowed.");
        }
        return await handleDevicePoll(request, env);
      }

      if (pathname === "/api/tea") {
        if (request.method === "GET") {
          return await handleGetTea(request, env);
        }
        if (request.method === "POST") {
          return await handlePostTea(request, env);
        }
        return errorResponse(405, "Method not allowed.");
      }

      if (pathname === "/api/turing/matchup") {
        if (request.method !== "GET") {
          return errorResponse(405, "Method not allowed.");
        }
        return await handleGetTuringMatchup(request, env);
      }

      if (pathname === "/api/turing/vote") {
        if (request.method !== "POST") {
          return errorResponse(405, "Method not allowed.");
        }
        return await handlePostTuringVote(request, env);
      }

      if (pathname === "/api/leaderboard") {
        if (request.method !== "GET") {
          return errorResponse(405, "Method not allowed.");
        }
        return await handleGetLeaderboard(request, env);
      }

      if (pathname === "/api/submissions") {
        if (request.method !== "POST") {
          return errorResponse(405, "Method not allowed.");
        }
        return await handleCreateSubmission(request, env, ctx);
      }

      if (pathname === "/api/admin/verify") {
        if (request.method !== "POST") {
          return errorResponse(405, "Method not allowed.");
        }
        return await handleAdminVerify(request, env);
      }

      const submissionMatch = SUBMISSION_PATH_RE.exec(pathname);
      if (submissionMatch && submissionMatch[1]) {
        if (request.method !== "GET") {
          return errorResponse(405, "Method not allowed.");
        }
        return await handleGetSubmission(request, env, submissionMatch[1]);
      }

      return errorResponse(404, "API route not found.");
    } catch (error) {
      logEvent("error", "unhandled_worker_error", {
        method: request.method,
        path: pathname,
        error: error instanceof Error ? error.message : String(error),
      });
      return errorResponse(500, "Internal server error.");
    }
  },
};

export default handler;
