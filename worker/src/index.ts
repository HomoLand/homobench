/**
 * HomoBench Arena v0.2 Cloudflare Worker API.
 * Zero-dependency ES module serving:
 * - GET  /api/health
 * - GET  /api/leaderboard
 * - GET  /api/submissions/:id  (JSON wrapper, or exact raw R2 bytes with ?raw=1)
 * - POST /api/submissions
 * - POST /api/admin/verify
 * - Fallback non-/api/* delegated to env.ASSETS
 */

import type {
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
  TrackInfo,
  TrackKind,
  TrustTier,
  WorkerHandler,
} from "./types.ts";
import {
  DEFAULT_TRACE_NOTICE,
  MAX_BUNDLE_BYTES,
  isRecord,
  isValidSubmissionId,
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
];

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

function inferTrackKind(trackId: string, explicit?: TrackKind, hasReviewSignals = false): TrackKind {
  if (explicit === "coding" || explicit === "review") {
    return explicit;
  }
  const known = DEFAULT_TRACKS.find((t) => t.id === trackId);
  if (known) {
    return known.kind;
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
): LeaderboardEntry[] {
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
    const hasReviewSignals =
      run.claimed_score.review_f1 !== null ||
      (run.case_results !== undefined && run.case_results.length > 0) ||
      (run.case_responses !== undefined && Object.keys(run.case_responses).length > 0);
    const trackKind = inferTrackKind(run.track_id, run.track_kind, hasReviewSignals);
    const entryId = `${submissionId}::${run.track_id}::${run.recipe_id}`;

    entries.push({
      entry_id: entryId,
      submission_id: submissionId,
      created_at: createdAt,
      author: bundle.author,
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
      payload_json
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
    JSON.stringify(entry),
  );
}

function isLeaderboardEntryRecord(value: unknown): value is LeaderboardEntry {
  return (
    isRecord(value) &&
    typeof value.entry_id === "string" &&
    typeof value.submission_id === "string" &&
    typeof value.track_id === "string" &&
    (value.track_kind === "coding" || value.track_kind === "review") &&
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

async function fetchStaticLeaderboardBase(
  request: Request,
  env: Env,
): Promise<{ tracks: TrackInfo[]; entries: LeaderboardEntry[] }> {
  try {
    const assetUrl = new URL("/data/leaderboard.json", request.url);
    const assetRes = await env.ASSETS.fetch(new Request(assetUrl.toString(), { method: "GET" }));
    if (!assetRes.ok) {
      return { tracks: [...DEFAULT_TRACKS], entries: [] };
    }
    const parsed: unknown = await assetRes.json();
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
          (item.kind === "coding" || item.kind === "review")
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
  } catch (error) {
    logEvent("error", "static_leaderboard_fetch_failed", {
      error: error instanceof Error ? error.message : String(error),
    });
    return { tracks: [...DEFAULT_TRACKS], entries: [] };
  }
}

function handleHealth(): Response {
  return jsonResponse({
    ok: true,
    service: "homobench-arena",
    timestamp: new Date().toISOString(),
  });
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

      const sql = `SELECT entry_id, submission_id, track_id, track_kind, recipe_id, recipe_fingerprint, topology, harnesses_json, models_json, trust_tier, pass_rate, wall_seconds, estimated_total_usd, payload_json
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
      });
    } catch (error) {
      logEvent("error", "entry_payload_parse_failed", {
        entry_id: row.entry_id,
        error: error instanceof Error ? error.message : String(error),
      });
    }
  }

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
    filteredEntries.push({
      ...entry,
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
    tracks: Array.from(tracksById.values()),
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
    `SELECT id, bundle_sha256, author, trust_tier, created_at, verified_at, raw_r2_key, bundle_size_bytes
     FROM submissions
     WHERE id = ?`,
  )
    .bind(submissionId)
    .first<SubmissionRow>();

  if (!row) {
    return errorResponse(404, "Submission not found.");
  }

  const object = await env.BUNDLES.get(row.raw_r2_key);
  if (!object) {
    logEvent("error", "r2_bundle_missing", {
      submission_id: row.id,
      raw_r2_key: row.raw_r2_key,
    });
    return errorResponse(404, "Submission bundle object not found.");
  }

  const url = new URL(request.url);
  const rawMode = url.searchParams.get("raw") === "1";
  const metadataHeaders: Record<string, string> = {
    "X-HomoBench-Submission-Id": row.id,
    "X-HomoBench-Bundle-Sha256": row.bundle_sha256,
    "X-HomoBench-Trust-Tier": row.trust_tier,
  };

  if (rawMode) {
    const rawBytes = await object.arrayBuffer();
    return new Response(rawBytes, {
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
    bundle = JSON.parse(await object.text());
  } catch (error) {
    logEvent("error", "r2_bundle_corrupt", {
      submission_id: row.id,
      error: error instanceof Error ? error.message : String(error),
    });
    return errorResponse(500, "Stored submission bundle is not valid JSON.");
  }

  return jsonResponse(
    {
      submission_id: row.id,
      bundle_sha256: row.bundle_sha256,
      author: row.author,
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
  const bundleSha256 = await sha256Hex(bodyResult.bytes);
  // Always generate an immutable server-side submission ID; ignore any client-supplied value.
  const submissionId = `sub_${crypto.randomUUID().replaceAll("-", "").slice(0, 16)}`;
  const rawR2Key = `bundles/${submissionId}.json`;
  const createdAt = new Date().toISOString();

  await env.BUNDLES.put(rawR2Key, bodyResult.bytes, {
    httpMetadata: {
      contentType: "application/json; charset=utf-8",
    },
    customMetadata: {
      submission_id: submissionId,
      bundle_sha256: bundleSha256,
    },
  });

  const pendingEntries = buildPendingEntries(bundle, submissionId, createdAt);
  const statements: D1PreparedStatement[] = [
    env.DB.prepare(
      `INSERT INTO submissions (
        id,
        bundle_sha256,
        author,
        trust_tier,
        created_at,
        verified_at,
        raw_r2_key,
        bundle_size_bytes
      ) VALUES (?, ?, ?, 'pending', ?, NULL, ?, ?)`,
    ).bind(
      submissionId,
      bundleSha256,
      bundle.author,
      createdAt,
      rawR2Key,
      bodyResult.bytes.byteLength,
    ),
    ...pendingEntries.map((entry) => buildEntryInsertStatement(env, entry)),
  ];

  try {
    await env.DB.batch(statements);
  } catch (error) {
    ctx.waitUntil(
      env.BUNDLES.delete(rawR2Key).catch((cleanupError: unknown) => {
        logEvent("error", "r2_cleanup_failed", {
          submission_id: submissionId,
          raw_r2_key: rawR2Key,
          error: cleanupError instanceof Error ? cleanupError.message : String(cleanupError),
        });
      }),
    );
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
    `SELECT id, bundle_sha256, author, trust_tier, created_at, verified_at, raw_r2_key, bundle_size_bytes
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
      : (payload.verified_entries ?? []).map((entry) => ({
          ...entry,
          submission_id: existing.id,
          entry_id: entry.entry_id || `${existing.id}::${entry.track_id}::${entry.recipe_id}`,
          trust_tier: payload.trust_tier,
          author: entry.author || existing.author,
          created_at: entry.created_at || existing.created_at,
        }));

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
    ...entriesToInsert.map((entry) =>
      env.DB.prepare(
        `INSERT INTO entries (
          entry_id, submission_id, track_id, track_kind, recipe_id,
          recipe_fingerprint, topology, harnesses_json, models_json,
          trust_tier, pass_rate, wall_seconds, estimated_total_usd, payload_json
        )
        SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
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
        JSON.stringify(entry),
        payload.submission_id,
        payload.bundle_sha256,
      ),
    ),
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
        return handleHealth();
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
