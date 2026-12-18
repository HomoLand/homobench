import assert from "node:assert/strict";
import { createHash, timingSafeEqual as nodeTimingSafeEqual } from "node:crypto";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { describe, it, beforeEach } from "node:test";
import { fileURLToPath } from "node:url";

// Polyfill Cloudflare Workers' crypto.subtle.timingSafeEqual onto Node's WebCrypto
// so the exact unmodified Worker source executes in Node v24 tests.
if (typeof globalThis.crypto.subtle.timingSafeEqual !== "function") {
  Object.defineProperty(globalThis.crypto.subtle, "timingSafeEqual", {
    value(a, b) {
      const left = ArrayBuffer.isView(a)
        ? new Uint8Array(a.buffer, a.byteOffset, a.byteLength)
        : new Uint8Array(a);
      const right = ArrayBuffer.isView(b)
        ? new Uint8Array(b.buffer, b.byteOffset, b.byteLength)
        : new Uint8Array(b);
      if (left.byteLength !== right.byteLength) {
        return false;
      }
      return nodeTimingSafeEqual(left, right);
    },
    configurable: true,
    writable: true,
  });
}

const { default: worker } = await import("../src/index.ts");

const __dirname = dirname(fileURLToPath(import.meta.url));
const INIT_SQL = readFileSync(join(__dirname, "../migrations/0001_init.sql"), "utf8");
const MIGRATION_0002_SQL = readFileSync(
  join(__dirname, "../migrations/0002_auth_and_arena.sql"),
  "utf8",
);
const MIGRATION_0003_SQL = readFileSync(
  join(__dirname, "../migrations/0003_blob_fallback.sql"),
  "utf8",
);

class MockD1Statement {
  constructor(db, sql, params = []) {
    this.db = db;
    this.sql = sql;
    this.params = params;
  }

  bind(...values) {
    return new MockD1Statement(this.db, this.sql, values);
  }

  async first() {
    const stmt = this.db.prepare(this.sql);
    const row = stmt.get(...this.params);
    return row ?? null;
  }

  async all() {
    const stmt = this.db.prepare(this.sql);
    const results = stmt.all(...this.params);
    return { results, success: true, meta: {} };
  }

  async run() {
    const stmt = this.db.prepare(this.sql);
    const info = stmt.run(...this.params);
    return {
      results: [],
      success: true,
      meta: { changes: Number(info.changes ?? 0) },
    };
  }
}

class MockD1Database {
  constructor() {
    this.db = new DatabaseSync(":memory:");
    this.db.exec(INIT_SQL);
    this.db.exec(MIGRATION_0002_SQL);
    this.db.exec(MIGRATION_0003_SQL);
  }

  prepare(sql) {
    return new MockD1Statement(this.db, sql);
  }

  async batch(statements) {
    const results = [];
    this.db.exec("BEGIN");
    try {
      for (const stmt of statements) {
        results.push(await stmt.run());
      }
      this.db.exec("COMMIT");
      return results;
    } catch (err) {
      this.db.exec("ROLLBACK");
      throw err;
    }
  }
}

class MockR2Bucket {
  constructor() {
    this.store = new Map();
  }

  async put(key, value, options) {
    let bytes;
    if (typeof value === "string") {
      bytes = new TextEncoder().encode(value);
    } else if (ArrayBuffer.isView(value)) {
      bytes = new Uint8Array(value.buffer.slice(value.byteOffset, value.byteOffset + value.byteLength));
    } else {
      bytes = new Uint8Array(value.slice(0));
    }
    this.store.set(key, { bytes, options });
  }

  async get(key) {
    const entry = this.store.get(key);
    if (!entry) {
      return null;
    }
    return {
      async text() {
        return new TextDecoder("utf-8").decode(entry.bytes);
      },
      async arrayBuffer() {
        return entry.bytes.buffer.slice(
          entry.bytes.byteOffset,
          entry.bytes.byteOffset + entry.bytes.byteLength,
        );
      },
    };
  }

  async delete(key) {
    this.store.delete(key);
  }
}

function createMockAssets(basePayload) {
  const calls = [];
  return {
    calls,
    async fetch(input) {
      const req = typeof input === "string" ? new Request(input) : input;
      calls.push(req);
      const url = new URL(req.url);
      if (url.pathname === "/data/leaderboard.json" && basePayload !== null) {
        return new Response(JSON.stringify(basePayload), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.pathname === "/index.html" || url.pathname === "/") {
        return new Response("<html>Arena</html>", {
          status: 200,
          headers: { "Content-Type": "text/html" },
        });
      }
      return new Response("Not Found", { status: 404 });
    },
  };
}

function createExecutionContext() {
  const pending = [];
  return {
    pending,
    waitUntil(promise) {
      pending.push(Promise.resolve(promise));
    },
    async flush() {
      await Promise.all(pending);
    },
  };
}

function sha256(bytesOrString) {
  return createHash("sha256").update(bytesOrString).digest("hex");
}

function makeValidBundle(overrides = {}) {
  return {
    bundle_version: 1,
    submission_id: "sub_client_spoof_attempt",
    created_at: "2026-12-19T02:00:00Z",
    author: "AliceTester",
    notes: "test submission",
    mock: false,
    trust_tier: "official", // server must ignore and force pending
    track_hashes: {
      t2_parallel_hub: "a".repeat(64),
    },
    recipes: {
      "solo-helium-high": {
        schema_version: 2,
        id: "solo-helium-high",
        name: "Solo Helium High",
        topology: "solo",
        nodes: {
          code: { harness: "agy", model: "gemini-helium-high" },
        },
      },
    },
    runs: [
      {
        track_id: "t2_parallel_hub",
        track_kind: "coding",
        recipe_id: "solo-helium-high",
        recipe_fingerprint: "fp_helium_solo_1234",
        regrade_capable: true,
        claimed_score: {
          pass_rate: 1.0,
          wall_seconds: 77.55,
          shared_gemini_usd_eq: 0.222,
          estimated_total_usd: 0.222,
          external_astra_calls: 0,
          external_calls: 0,
          cleanliness: 1.0,
          review_f1: null,
          false_block_rate: null,
          finding_recall: null,
          optional_hit_rate: null,
        },
        calls: [
          {
            phase: "implement",
            harness: "agy",
            model: "gemini-helium-high",
            effort: "high",
            duration_seconds: 77.55,
            input_tokens: 48614,
            output_tokens: 18279,
            thinking_tokens: 6452,
            ok: true,
            external_quota: false,
          },
        ],
        changes: {
          added: {},
          modified: { "src/plugins/csv_parser.py": "print('ok')\n" },
          deleted: [],
        },
      },
    ],
    ...overrides,
  };
}

function makeBaseLeaderboard() {
  return {
    schema_version: 2,
    generated_at: "2026-12-19T01:00:00Z",
    source: "static",
    tracks: [
      { id: "t1_state_machine", title: "Track 1", kind: "coding" },
      { id: "t2_parallel_hub", title: "Track 2", kind: "coding" },
      { id: "t4_review_audit", title: "Track 4", kind: "review" },
    ],
    entries: [
      {
        entry_id: "static_1::t2_parallel_hub::solo-helium-high",
        submission_id: "static_1",
        created_at: "2026-12-19T01:00:00Z",
        author: "Official",
        trust_tier: "official",
        track_id: "t2_parallel_hub",
        track_kind: "coding",
        recipe_id: "solo-helium-high",
        recipe_name: "Solo Helium High",
        recipe_fingerprint: "fp_helium_solo_1234",
        topology: "solo",
        harnesses: ["agy"],
        models: ["gemini-helium-high"],
        recipe: {
          id: "solo-helium-high",
          topology: "solo",
          nodes: { code: { harness: "agy", model: "gemini-helium-high" } },
        },
        submission_count: 1,
        score: {
          pass_rate: 0.9,
          wall_seconds: 90.0,
          shared_gemini_usd_eq: 0.25,
          estimated_total_usd: 0.25,
          external_astra_calls: 0,
          external_calls: 0,
          cleanliness: 0.95,
          review_f1: null,
          false_block_rate: null,
          finding_recall: null,
          optional_hit_rate: null,
        },
        trace_notice: "Official baseline.",
        changed_lines: 600,
        reference_diff_lines: 600,
        failed_calls: 0,
        calls: [],
        unified_diff: "",
        case_results: [],
      },
      {
        entry_id: "static_t4::t4_review_audit::dual-review-cross",
        submission_id: "static_t4",
        created_at: "2026-12-19T01:00:00Z",
        author: "Official",
        trust_tier: "official",
        track_id: "t4_review_audit",
        track_kind: "review",
        recipe_id: "dual-review-cross",
        recipe_name: "Dual Review Cross",
        recipe_fingerprint: "fp_dual_review_9999",
        topology: "dual_review",
        harnesses: ["agy", "astra"],
        models: ["gemini-helium-xhigh", "gpt-6.3-astra"],
        recipe: {
          id: "dual-review-cross",
          topology: "dual_review",
          nodes: {},
          reviewers: [
            { harness: "agy", model: "gemini-helium-xhigh" },
            { harness: "astra", model: "gpt-6.3-astra", effort: "xhigh" },
          ],
        },
        submission_count: 1,
        score: {
          pass_rate: 1.0,
          wall_seconds: 120.0,
          shared_gemini_usd_eq: 0.12,
          estimated_total_usd: null,
          external_astra_calls: 3,
          external_calls: 3,
          cleanliness: null,
          review_f1: 1.0,
          false_block_rate: 0.0,
          finding_recall: 1.0,
          optional_hit_rate: 1.0,
        },
        trace_notice: "Official baseline.",
        changed_lines: 0,
        reference_diff_lines: 0,
        failed_calls: 0,
        calls: [],
        unified_diff: "",
        case_results: [],
      },
    ],
  };
}

describe("HomoBench Arena Worker API", () => {
  let env;
  let ctx;

  beforeEach(() => {
    env = {
      DB: new MockD1Database(),
      BUNDLES: new MockR2Bucket(),
      ASSETS: createMockAssets(makeBaseLeaderboard()),
      ADMIN_VERIFY_TOKEN: "super-secret-ci-token-123456",
      ALLOW_UNAUTHENTICATED_DEV: "true",
    };
    ctx = createExecutionContext();
  });

  it("handles health, CORS preflight, and static asset fallback", async () => {
    const healthRes = await worker.fetch(
      new Request("https://arena.example/api/health"),
      env,
      ctx,
    );
    assert.equal(healthRes.status, 200);
    assert.equal(healthRes.headers.get("Access-Control-Allow-Origin"), "*");
    const healthJson = await healthRes.json();
    assert.equal(healthJson.ok, true);
    assert.equal(healthJson.service, "homobench");

    const optionsRes = await worker.fetch(
      new Request("https://arena.example/api/submissions", { method: "OPTIONS" }),
      env,
      ctx,
    );
    assert.equal(optionsRes.status, 204);
    assert.match(optionsRes.headers.get("Access-Control-Allow-Methods") ?? "", /POST/);

    const assetRes = await worker.fetch(new Request("https://arena.example/"), env, ctx);
    assert.equal(assetRes.status, 200);
    assert.equal(await assetRes.text(), "<html>Arena</html>");
    assert.equal(env.ASSETS.calls.length, 1);
  });

  it("enforces strict 2 MB streaming cap (413) with and without Content-Length", async () => {
    const overLimit = 2_097_153;

    // 1. Rejected immediately via Content-Length header
    const headerReq = new Request("https://arena.example/api/submissions", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "Content-Length": String(overLimit),
      },
      body: JSON.stringify({ small: true }),
    });
    const headerRes = await worker.fetch(headerReq, env, ctx);
    assert.equal(headerRes.status, 413);

    // 2. Rejected while streaming chunks without Content-Length header
    let cancelled = false;
    let chunksSent = 0;
    const chunkSize = 512 * 1024;
    const stream = new ReadableStream({
      pull(controller) {
        chunksSent += 1;
        // Stream would send 10 chunks (5 MB) if not cancelled early
        if (chunksSent > 10) {
          controller.close();
          return;
        }
        controller.enqueue(new Uint8Array(chunkSize).fill(65));
      },
      cancel() {
        cancelled = true;
      },
    });
    const streamReq = new Request("https://arena.example/api/submissions", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: stream,
      duplex: "half",
    });
    const streamRes = await worker.fetch(streamReq, env, ctx);
    assert.equal(streamRes.status, 413);
    assert.equal(cancelled, true, "stream must be cancelled immediately upon exceeding 2 MB");
    assert.ok(chunksSent <= 5, `expected early abort, got ${chunksSent} chunks`);
  });

  it("rejects mock bundles, mock harness calls, and mock backend calls (400)", async () => {
    const mockTop = makeValidBundle({ mock: true });
    const res1 = await worker.fetch(
      new Request("https://arena.example/api/submissions", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(mockTop),
      }),
      env,
      ctx,
    );
    assert.equal(res1.status, 400);

    const mockHarness = makeValidBundle();
    mockHarness.runs[0].calls[0].harness = "mock";
    const res2 = await worker.fetch(
      new Request("https://arena.example/api/submissions", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(mockHarness),
      }),
      env,
      ctx,
    );
    assert.equal(res2.status, 400);

    const mockBackend = makeValidBundle();
    delete mockBackend.runs[0].calls[0].harness;
    mockBackend.runs[0].calls[0].backend = "mock";
    const res3 = await worker.fetch(
      new Request("https://arena.example/api/submissions", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(mockBackend),
      }),
      env,
      ctx,
    );
    assert.equal(res3.status, 400);

    const missingMockFlag = makeValidBundle();
    delete missingMockFlag.mock;
    const res4 = await worker.fetch(
      new Request("https://arena.example/api/submissions", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(missingMockFlag),
      }),
      env,
      ctx,
    );
    assert.equal(res4.status, 400);
  });

  it("assigns server-side UUID + SHA-256, persists R2/D1, supports ?raw=1, and dispatches GitHub workflow", async () => {
    const dispatched = [];
    const originalFetch = globalThis.fetch;
    globalThis.fetch = async (url, init) => {
      dispatched.push({ url: String(url), init });
      return new Response(null, { status: 204 });
    };

    try {
      env.GITHUB_DISPATCH_TOKEN = "ghp_test_token";
      env.GITHUB_REPO = "owner/homobench";
      env.PUBLIC_API_BASE = "https://arena.example/";

      const rawBody = JSON.stringify(makeValidBundle(), null, 2);
      const expectedSha = sha256(rawBody);

      const postRes = await worker.fetch(
        new Request("https://arena.example/api/submissions", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: rawBody,
        }),
        env,
        ctx,
      );
      assert.equal(postRes.status, 202);
      const postJson = await postRes.json();

      assert.match(postJson.submission_id, /^sub_[0-9a-f]{16}$/);
      assert.notEqual(postJson.submission_id, "sub_client_spoof_attempt");
      assert.equal(postJson.bundle_sha256, expectedSha);
      assert.equal(postJson.trust_tier, "pending");

      await ctx.flush();
      assert.equal(dispatched.length, 1);
      assert.equal(dispatched[0].url, "https://api.github.com/repos/owner/homobench/dispatches");
      const dispatchBody = JSON.parse(dispatched[0].init.body);
      assert.equal(dispatchBody.event_type, "regrade_submission");
      assert.deepEqual(dispatchBody.client_payload, {
        submission_id: postJson.submission_id,
        bundle_sha256: expectedSha,
        api_base: "https://arena.example",
      });

      // Default GET returns JSON wrapper with metadata + bundle
      const getRes = await worker.fetch(
        new Request(`https://arena.example/api/submissions/${postJson.submission_id}`),
        env,
        ctx,
      );
      assert.equal(getRes.status, 200);
      assert.equal(getRes.headers.get("X-HomoBench-Bundle-Sha256"), expectedSha);
      const getJson = await getRes.json();
      assert.equal(getJson.submission_id, postJson.submission_id);
      assert.equal(getJson.bundle_sha256, expectedSha);
      assert.equal(getJson.trust_tier, "pending");
      assert.equal(getJson.raw_bundle_url, `/api/submissions/${postJson.submission_id}?raw=1`);
      assert.equal(getJson.bundle.author, "AliceTester");

      // ?raw=1 returns exact raw R2 bytes whose SHA-256 equals bundle_sha256
      const rawRes = await worker.fetch(
        new Request(`https://arena.example/api/submissions/${postJson.submission_id}?raw=1`),
        env,
        ctx,
      );
      assert.equal(rawRes.status, 200);
      assert.equal(rawRes.headers.get("X-HomoBench-Bundle-Sha256"), expectedSha);
      const downloadedRaw = new Uint8Array(await rawRes.arrayBuffer());
      assert.equal(sha256(downloadedRaw), expectedSha);
      assert.equal(new TextDecoder("utf-8").decode(downloadedRaw), rawBody);

      // Missing submission returns 404
      const missingRes = await worker.fetch(
        new Request("https://arena.example/api/submissions/sub_doesnotexist0000"),
        env,
        ctx,
      );
      assert.equal(missingRes.status, 404);
    } finally {
      globalThis.fetch = originalFetch;
    }
  });

  it("enforces constant-time bearer auth (503 unset, 401 invalid) and CAS verify semantics", async () => {
    // 1. 503 when ADMIN_VERIFY_TOKEN is unset
    const unsetEnv = { ...env, ADMIN_VERIFY_TOKEN: undefined };
    const unsetRes = await worker.fetch(
      new Request("https://arena.example/api/admin/verify", {
        method: "POST",
        headers: { Authorization: "Bearer anything", "Content-Type": "application/json" },
        body: "{}",
      }),
      unsetEnv,
      ctx,
    );
    assert.equal(unsetRes.status, 503);

    // 2. 401 when bearer header is missing or wrong token
    const missingAuthRes = await worker.fetch(
      new Request("https://arena.example/api/admin/verify", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}",
      }),
      env,
      ctx,
    );
    assert.equal(missingAuthRes.status, 401);

    const badAuthRes = await worker.fetch(
      new Request("https://arena.example/api/admin/verify", {
        method: "POST",
        headers: {
          Authorization: "Bearer wrong-token",
          "Content-Type": "application/json",
        },
        body: "{}",
      }),
      env,
      ctx,
    );
    assert.equal(badAuthRes.status, 401);

    // Create a real submission to verify
    const subRes = await worker.fetch(
      new Request("https://arena.example/api/submissions", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(makeValidBundle()),
      }),
      env,
      ctx,
    );
    const { submission_id, bundle_sha256 } = await subRes.json();

    // 3. 404 for unknown submission
    const notFoundRes = await worker.fetch(
      new Request("https://arena.example/api/admin/verify", {
        method: "POST",
        headers: {
          Authorization: `Bearer ${env.ADMIN_VERIFY_TOKEN}`,
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          submission_id: "sub_0000000000000000",
          bundle_sha256,
          trust_tier: "diff-verified",
          verified_entries: [],
        }),
      }),
      env,
      ctx,
    );
    assert.equal(notFoundRes.status, 404);

    // 4. 409 for digest mismatch
    const mismatchRes = await worker.fetch(
      new Request("https://arena.example/api/admin/verify", {
        method: "POST",
        headers: {
          Authorization: `Bearer ${env.ADMIN_VERIFY_TOKEN}`,
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          submission_id,
          bundle_sha256: "f".repeat(64),
          trust_tier: "diff-verified",
          verified_entries: [],
        }),
      }),
      env,
      ctx,
    );
    assert.equal(mismatchRes.status, 409);

    // 5. 200 CAS upgrade from pending -> diff-verified
    const verifiedEntry = {
      entry_id: `${submission_id}::t2_parallel_hub::solo-helium-high`,
      submission_id,
      created_at: "2026-12-19T02:00:00Z",
      author: "AliceTester",
      trust_tier: "diff-verified",
      track_id: "t2_parallel_hub",
      track_kind: "coding",
      recipe_id: "solo-helium-high",
      recipe_name: "Solo Helium High",
      recipe_fingerprint: "fp_helium_solo_1234",
      topology: "solo",
      harnesses: ["agy"],
      models: ["gemini-helium-high"],
      recipe: {
        id: "solo-helium-high",
        topology: "solo",
        nodes: { code: { harness: "agy", model: "gemini-helium-high" } },
      },
      submission_count: 1,
      score: {
        pass_rate: 1.0,
        wall_seconds: 77.55,
        shared_gemini_usd_eq: 0.222,
        estimated_total_usd: 0.222,
        external_astra_calls: 0,
        external_calls: 0,
        cleanliness: 0.99,
        review_f1: null,
        false_block_rate: null,
        finding_recall: null,
        optional_hit_rate: null,
      },
      trace_notice: "Regraded by CI.",
      changed_lines: 640,
      reference_diff_lines: 608,
      failed_calls: 0,
      calls: [],
      unified_diff: "--- a/x\n+++ b/x\n",
      case_results: [],
    };

    const verifyBody = JSON.stringify({
      submission_id,
      bundle_sha256,
      trust_tier: "diff-verified",
      verified_entries: [verifiedEntry],
    });

    const upgradeRes = await worker.fetch(
      new Request("https://arena.example/api/admin/verify", {
        method: "POST",
        headers: {
          Authorization: `Bearer ${env.ADMIN_VERIFY_TOKEN}`,
          "Content-Type": "application/json",
        },
        body: verifyBody,
      }),
      env,
      ctx,
    );
    assert.equal(upgradeRes.status, 200);
    const upgradeJson = await upgradeRes.json();
    assert.equal(upgradeJson.trust_tier, "diff-verified");
    assert.equal(upgradeJson.idempotent, false);
    assert.equal(upgradeJson.entries_count, 1);

    // 6. Idempotent 200 replay with same digest & tier
    const replayRes = await worker.fetch(
      new Request("https://arena.example/api/admin/verify", {
        method: "POST",
        headers: {
          Authorization: `Bearer ${env.ADMIN_VERIFY_TOKEN}`,
          "Content-Type": "application/json",
        },
        body: verifyBody,
      }),
      env,
      ctx,
    );
    assert.equal(replayRes.status, 200);
    const replayJson = await replayRes.json();
    assert.equal(replayJson.idempotent, true);
    assert.equal(replayJson.trust_tier, "diff-verified");

    // 7. 409 if attempting to change an already-finalized submission to a different tier
    const changeTierRes = await worker.fetch(
      new Request("https://arena.example/api/admin/verify", {
        method: "POST",
        headers: {
          Authorization: `Bearer ${env.ADMIN_VERIFY_TOKEN}`,
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          submission_id,
          bundle_sha256,
          trust_tier: "rejected",
        }),
      }),
      env,
      ctx,
    );
    assert.equal(changeTierRes.status, 409);
  });

  it("merges hybrid leaderboard (ASSETS base + D1 verified override), counts fingerprints, and filters", async () => {
    // Submit a pending run (should NOT appear without ?include_pending=1)
    const pendingRes = await worker.fetch(
      new Request("https://arena.example/api/submissions", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(makeValidBundle({ author: "PendingUser" })),
      }),
      env,
      ctx,
    );
    const pendingSub = await pendingRes.json();

    const defaultBoardRes = await worker.fetch(
      new Request("https://arena.example/api/leaderboard"),
      env,
      ctx,
    );
    assert.equal(defaultBoardRes.status, 200);
    const defaultBoard = await defaultBoardRes.json();
    assert.equal(defaultBoard.schema_version, 2);
    assert.equal(defaultBoard.source, "hybrid");
    assert.equal(defaultBoard.entries.length, 2, "pending must be excluded by default");

    // ?include_pending=1 exposes the pending entry and bumps submission_count for fp_helium_solo_1234
    const withPendingRes = await worker.fetch(
      new Request("https://arena.example/api/leaderboard?include_pending=1"),
      env,
      ctx,
    );
    const withPending = await withPendingRes.json();
    assert.equal(withPending.entries.length, 3);
    const heliumPending = withPending.entries.find((e) => e.submission_id === pendingSub.submission_id);
    assert.ok(heliumPending);
    assert.equal(heliumPending.trust_tier, "pending");
    assert.equal(heliumPending.submission_count, 2);

    // Verify a D1 entry with the SAME entry_id as the static base entry -> D1 MUST override!
    const overrideSubRes = await worker.fetch(
      new Request("https://arena.example/api/submissions", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(makeValidBundle({ author: "OverrideUser" })),
      }),
      env,
      ctx,
    );
    const overrideSub = await overrideSubRes.json();

    const verifyOverrideRes = await worker.fetch(
      new Request("https://arena.example/api/admin/verify", {
        method: "POST",
        headers: {
          Authorization: `Bearer ${env.ADMIN_VERIFY_TOKEN}`,
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          submission_id: overrideSub.submission_id,
          bundle_sha256: overrideSub.bundle_sha256,
          trust_tier: "diff-verified",
          verified_entries: [
            {
              entry_id: "static_1::t2_parallel_hub::solo-helium-high",
              submission_id: overrideSub.submission_id,
              created_at: "2026-12-19T02:10:00Z",
              author: "OverrideUser",
              trust_tier: "diff-verified",
              track_id: "t2_parallel_hub",
              track_kind: "coding",
              recipe_id: "solo-helium-high",
              recipe_name: "Solo Helium High (CI Regraded)",
              recipe_fingerprint: "fp_helium_solo_1234",
              topology: "solo",
              harnesses: ["agy"],
              models: ["gemini-helium-high"],
              recipe: {
                id: "solo-helium-high",
                topology: "solo",
                nodes: { code: { harness: "agy", model: "gemini-helium-high" } },
              },
              submission_count: 1,
              score: {
                pass_rate: 1.0,
                wall_seconds: 70.0,
                shared_gemini_usd_eq: 0.21,
                estimated_total_usd: 0.21,
                external_astra_calls: 0,
                external_calls: 0,
                cleanliness: 1.0,
                review_f1: null,
                false_block_rate: null,
                finding_recall: null,
                optional_hit_rate: null,
              },
              trace_notice: "Regraded by CI.",
              changed_lines: 610,
              reference_diff_lines: 608,
              failed_calls: 0,
              calls: [],
              unified_diff: "",
              case_results: [],
            },
          ],
        }),
      }),
      env,
      ctx,
    );
    assert.equal(verifyOverrideRes.status, 200);

    // Confirm D1 override replaced static_1 entry_id
    const mergedRes = await worker.fetch(
      new Request("https://arena.example/api/leaderboard"),
      env,
      ctx,
    );
    const merged = await mergedRes.json();
    assert.equal(merged.entries.length, 2);
    const overridden = merged.entries.find(
      (e) => e.entry_id === "static_1::t2_parallel_hub::solo-helium-high",
    );
    assert.equal(overridden.trust_tier, "diff-verified");
    assert.equal(overridden.author, "OverrideUser");
    assert.equal(overridden.score.pass_rate, 1.0);

    // Filters: track, harness, topology, tier
    const trackFiltered = await (
      await worker.fetch(new Request("https://arena.example/api/leaderboard?track=t4_review_audit"), env, ctx)
    ).json();
    assert.equal(trackFiltered.entries.length, 1);
    assert.equal(trackFiltered.entries[0].track_id, "t4_review_audit");

    const harnessFiltered = await (
      await worker.fetch(new Request("https://arena.example/api/leaderboard?harness=astra"), env, ctx)
    ).json();
    assert.equal(harnessFiltered.entries.length, 1);
    assert.equal(harnessFiltered.entries[0].topology, "dual_review");

    const topologyFiltered = await (
      await worker.fetch(new Request("https://arena.example/api/leaderboard?topology=solo"), env, ctx)
    ).json();
    assert.equal(topologyFiltered.entries.length, 1);
    assert.equal(topologyFiltered.entries[0].topology, "solo");

    const tierFiltered = await (
      await worker.fetch(new Request("https://arena.example/api/leaderboard?tier=diff-verified"), env, ctx)
    ).json();
    assert.equal(tierFiltered.entries.length, 1);
    assert.equal(tierFiltered.entries[0].trust_tier, "diff-verified");
  });

  it("removes pending entries when a submission is finalized as rejected", async () => {
    const subRes = await worker.fetch(
      new Request("https://arena.example/api/submissions", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(makeValidBundle()),
      }),
      env,
      ctx,
    );
    const { submission_id, bundle_sha256 } = await subRes.json();

    const rejectRes = await worker.fetch(
      new Request("https://arena.example/api/admin/verify", {
        method: "POST",
        headers: {
          Authorization: `Bearer ${env.ADMIN_VERIFY_TOKEN}`,
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          submission_id,
          bundle_sha256,
          trust_tier: "rejected",
        }),
      }),
      env,
      ctx,
    );
    assert.equal(rejectRes.status, 200);
    const rejectJson = await rejectRes.json();
    assert.equal(rejectJson.trust_tier, "rejected");
    assert.equal(rejectJson.entries_count, 0);

    const boardRes = await worker.fetch(
      new Request("https://arena.example/api/leaderboard?include_pending=1"),
      env,
      ctx,
    );
    const board = await boardRes.json();
    assert.equal(board.entries.some((e) => e.submission_id === submission_id), false);
  });
});

function extractSetCookies(response) {
  if (typeof response.headers.getSetCookie === "function") {
    return response.headers.getSetCookie();
  }
  const combined = response.headers.get("Set-Cookie");
  return combined ? [combined] : [];
}

function cookiePairFromSetCookies(setCookies, name) {
  for (const header of setCookies) {
    const firstPart = header.split(";")[0]?.trim() ?? "";
    if (firstPart.startsWith(`${name}=`)) {
      return firstPart;
    }
  }
  return null;
}

describe("HomoBench Arena Worker v0.3 (Auth, Tea, Turing)", () => {
  let env;
  let ctx;

  beforeEach(() => {
    env = {
      DB: new MockD1Database(),
      BUNDLES: new MockR2Bucket(),
      ASSETS: createMockAssets(makeBaseLeaderboard()),
      ADMIN_VERIFY_TOKEN: "super-secret-ci-token-123456",
      GITHUB_CLIENT_ID: "Iv1.testclientid123",
      GITHUB_CLIENT_SECRET: "test-github-client-secret",
      SESSION_SECRET: "test-session-secret-0123456789abcdef",
    };
    ctx = createExecutionContext();
  });

  it("completes GitHub Web OAuth flow, /api/auth/me, CSRF guard, and /api/auth/logout", async () => {
    // 1. Unconfigured OAuth returns 503 cleanly
    const unconfEnv = {
      ...env,
      GITHUB_CLIENT_ID: undefined,
      GITHUB_CLIENT_SECRET: undefined,
      SESSION_SECRET: undefined,
    };
    const unconfRes = await worker.fetch(
      new Request("https://arena.example/api/auth/github/login"),
      unconfEnv,
      ctx,
    );
    assert.equal(unconfRes.status, 503);
    const unconfMe = await (
      await worker.fetch(new Request("https://arena.example/api/auth/me"), unconfEnv, ctx)
    ).json();
    assert.equal(unconfMe.authenticated, false);
    assert.equal(unconfMe.oauth_configured, false);

    // 2. Login redirects to GitHub with signed HttpOnly state cookie
    const loginRes = await worker.fetch(
      new Request("https://arena.example/api/auth/github/login"),
      env,
      ctx,
    );
    assert.equal(loginRes.status, 302);
    const location = new URL(loginRes.headers.get("Location"));
    assert.equal(location.origin + location.pathname, "https://github.com/login/oauth/authorize");
    assert.equal(location.searchParams.get("client_id"), env.GITHUB_CLIENT_ID);
    const stateParam = location.searchParams.get("state");
    assert.ok(stateParam);
    const loginCookies = extractSetCookies(loginRes);
    const stateCookie = cookiePairFromSetCookies(loginCookies, "homobench_oauth_state");
    assert.ok(stateCookie);
    assert.ok(loginCookies.some((c) => /HttpOnly/i.test(c) && /SameSite=Lax/i.test(c) && /Secure/i.test(c)));

    // 3. Mismatched CSRF state is rejected with 400
    const badStateRes = await worker.fetch(
      new Request("https://arena.example/api/auth/github/callback?code=ghcode&state=wrongstate", {
        headers: { Cookie: stateCookie },
      }),
      env,
      ctx,
    );
    assert.equal(badStateRes.status, 400);

    // 4. Valid callback exchanges code, fetches /user, upserts D1 users, sets session cookie
    const fetchCalls = [];
    const originalFetch = globalThis.fetch;
    globalThis.fetch = async (url, init) => {
      const target = String(url);
      fetchCalls.push({ url: target, headers: new Headers(init?.headers) });
      if (target === "https://github.com/login/oauth/access_token") {
        return new Response(JSON.stringify({ access_token: "gho_web_token_abc" }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (target === "https://api.github.com/user") {
        assert.equal(new Headers(init?.headers).get("User-Agent"), "homobench-arena/0.3");
        return new Response(
          JSON.stringify({
            id: 114514,
            login: "ShimokitaDev",
            avatar_url: "https://avatars.githubusercontent.com/u/114514?v=4",
            html_url: "https://github.com/ShimokitaDev",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      throw new Error(`Unexpected fetch: ${target}`);
    };

    try {
      const callbackRes = await worker.fetch(
        new Request(
          `https://arena.example/api/auth/github/callback?code=ghcode_ok&state=${encodeURIComponent(stateParam)}`,
          { headers: { Cookie: stateCookie } },
        ),
        env,
        ctx,
      );
      assert.equal(callbackRes.status, 302);
      assert.equal(callbackRes.headers.get("Location"), "/");
      const callbackCookies = extractSetCookies(callbackRes);
      const sessionCookie = cookiePairFromSetCookies(callbackCookies, "homobench_session");
      assert.ok(sessionCookie);

      // Verify user row persisted in D1
      const userRow = await env.DB.prepare("SELECT * FROM users WHERE github_id = ?")
        .bind("114514")
        .first();
      assert.equal(userRow.github_login, "ShimokitaDev");

      // /api/auth/me returns authenticated user
      const meRes = await worker.fetch(
        new Request("https://arena.example/api/auth/me", {
          headers: { Cookie: sessionCookie },
        }),
        env,
        ctx,
      );
      assert.equal(meRes.status, 200);
      const meJson = await meRes.json();
      assert.equal(meJson.authenticated, true);
      assert.equal(meJson.oauth_configured, true);
      assert.equal(meJson.user.github_login, "ShimokitaDev");
      assert.equal(meJson.user.profile_url, "https://github.com/ShimokitaDev");

      // /api/auth/logout clears session cookie
      const logoutRes = await worker.fetch(
        new Request("https://arena.example/api/auth/logout", { method: "POST" }),
        env,
        ctx,
      );
      assert.equal(logoutRes.status, 200);
      const logoutCookies = extractSetCookies(logoutRes);
      assert.ok(logoutCookies.some((c) => /homobench_session=/.test(c) && /Max-Age=0/.test(c)));
    } finally {
      globalThis.fetch = originalFetch;
    }
  });

  it("handles CLI Device Flow and enforces GitHub author stamping on POST /api/submissions", async () => {
    const originalFetch = globalThis.fetch;
    let pollStep = 0;
    globalThis.fetch = async (url, init) => {
      const target = String(url);
      if (target === "https://github.com/login/device/code") {
        return new Response(
          JSON.stringify({
            device_code: "dev_code_xyz",
            user_code: "ABCD-1234",
            verification_uri: "https://github.com/login/device",
            expires_in: 900,
            interval: 5,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (target === "https://github.com/login/oauth/access_token") {
        pollStep += 1;
        if (pollStep === 1) {
          return new Response(JSON.stringify({ error: "authorization_pending" }), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }
        if (pollStep === 2) {
          return new Response(JSON.stringify({ error: "slow_down", interval: 10 }), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }
        return new Response(JSON.stringify({ access_token: "gho_cli_token_999" }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (target === "https://api.github.com/user") {
        assert.equal(new Headers(init?.headers).get("User-Agent"), "homobench-arena/0.3");
        return new Response(
          JSON.stringify({
            id: 424242,
            login: "TeaMaster",
            avatar_url: "https://avatars.githubusercontent.com/u/424242?v=4",
            html_url: "https://github.com/TeaMaster",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      throw new Error(`Unexpected fetch: ${target}`);
    };

    try {
      // 1. Device start
      const startRes = await worker.fetch(
        new Request("https://arena.example/api/auth/device/start", { method: "POST" }),
        env,
        ctx,
      );
      assert.equal(startRes.status, 200);
      const startJson = await startRes.json();
      assert.equal(startJson.user_code, "ABCD-1234");
      assert.equal(startJson.device_code, "dev_code_xyz");

      // 2. Poll pending -> slow_down -> authorized
      const pendingJson = await (
        await worker.fetch(
          new Request("https://arena.example/api/auth/device/poll", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ device_code: "dev_code_xyz" }),
          }),
          env,
          ctx,
        )
      ).json();
      assert.equal(pendingJson.status, "pending");

      const slowJson = await (
        await worker.fetch(
          new Request("https://arena.example/api/auth/device/poll", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ device_code: "dev_code_xyz" }),
          }),
          env,
          ctx,
        )
      ).json();
      assert.equal(slowJson.status, "slow_down");

      const authRes = await worker.fetch(
        new Request("https://arena.example/api/auth/device/poll", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ device_code: "dev_code_xyz" }),
        }),
        env,
        ctx,
      );
      assert.equal(authRes.status, 200);
      const authJson = await authRes.json();
      assert.equal(authJson.status, "authorized");
      assert.ok(authJson.token);
      assert.equal(authJson.user.github_login, "TeaMaster");

      // 3. Unauthenticated submission MUST be rejected with 401 when OAuth is configured
      const forgedBundle = makeValidBundle({ author: "EvilForger" });
      forgedBundle.runs[0].claimed_score.passed_tests = 24;
      forgedBundle.runs[0].claimed_score.total_tests = 32;
      forgedBundle.runs[0].claimed_score.timed_out = true;

      const unauthSubRes = await worker.fetch(
        new Request("https://arena.example/api/submissions", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(forgedBundle),
        }),
        env,
        ctx,
      );
      assert.equal(unauthSubRes.status, 401);
      const unauthErr = await unauthSubRes.json();
      assert.match(unauthErr.error, /homobench login/);

      // 4. REQUIRE_GITHUB_AUTH=true also blocks even when CLIENT_ID is unset
      const forceAuthRes = await worker.fetch(
        new Request("https://arena.example/api/submissions", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(forgedBundle),
        }),
        { ...env, GITHUB_CLIENT_ID: undefined, REQUIRE_GITHUB_AUTH: "true" },
        ctx,
      );
      assert.equal(forceAuthRes.status, 401);

      // 5. Authenticated CLI submission authoritatively overwrites author with GitHub identity
      const okSubRes = await worker.fetch(
        new Request("https://arena.example/api/submissions", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Authorization: `Bearer ${authJson.token}`,
          },
          body: JSON.stringify(forgedBundle),
        }),
        env,
        ctx,
      );
      assert.equal(okSubRes.status, 202);
      const okSubJson = await okSubRes.json();
      assert.equal(okSubJson.author, "TeaMaster");
      assert.equal(okSubJson.author_github_login, "TeaMaster");
      assert.equal(okSubJson.author_profile_url, "https://github.com/TeaMaster");

      const getSubJson = await (
        await worker.fetch(
          new Request(`https://arena.example/api/submissions/${okSubJson.submission_id}`),
          env,
          ctx,
        )
      ).json();
      assert.equal(getSubJson.author, "TeaMaster");
      assert.equal(getSubJson.author_github_login, "TeaMaster");
      assert.equal(getSubJson.author_avatar_url, "https://avatars.githubusercontent.com/u/424242?v=4");
      assert.equal(getSubJson.author_profile_url, "https://github.com/TeaMaster");

      // Check leaderboard entry stamped + test counts / timeout persisted in D1 columns
      const boardJson = await (
        await worker.fetch(
          new Request("https://arena.example/api/leaderboard?include_pending=1"),
          env,
          ctx,
        )
      ).json();
      const entry = boardJson.entries.find((e) => e.submission_id === okSubJson.submission_id);
      assert.ok(entry);
      assert.equal(entry.author, "TeaMaster");
      assert.equal(entry.author_github_login, "TeaMaster");
      assert.equal(entry.score.passed_tests, 24);
      assert.equal(entry.score.total_tests, 32);
      assert.equal(entry.score.timed_out, true);

      // CI verify must preserve verified GitHub author even if verify payload passes another author
      const verifyRes = await worker.fetch(
        new Request("https://arena.example/api/admin/verify", {
          method: "POST",
          headers: {
            Authorization: `Bearer ${env.ADMIN_VERIFY_TOKEN}`,
            "Content-Type": "application/json",
          },
          body: JSON.stringify({
            submission_id: okSubJson.submission_id,
            bundle_sha256: okSubJson.bundle_sha256,
            trust_tier: "diff-verified",
            verified_entries: [{ ...entry, author: "SpoofedVerifierAuthor", trust_tier: "diff-verified" }],
          }),
        }),
        env,
        ctx,
      );
      assert.equal(verifyRes.status, 200);

      const verifiedBoard = await (
        await worker.fetch(new Request("https://arena.example/api/leaderboard"), env, ctx)
      ).json();
      const verifiedEntry = verifiedBoard.entries.find(
        (e) => e.submission_id === okSubJson.submission_id,
      );
      assert.equal(verifiedEntry.author, "TeaMaster");
      assert.equal(verifiedEntry.author_github_login, "TeaMaster");
      assert.equal(verifiedEntry.score.passed_tests, 24);
      assert.equal(verifiedEntry.score.total_tests, 32);
      assert.equal(verifiedEntry.score.timed_out, true);
    } finally {
      globalThis.fetch = originalFetch;
    }
  });

  it("persists atomic Tea offerings counters via GET/POST /api/tea", async () => {
    const initial = await (
      await worker.fetch(new Request("https://arena.example/api/tea"), env, ctx)
    ).json();
    assert.deepEqual(initial, { target_key: "global", count: 0, total: 0 });

    const first = await (
      await worker.fetch(
        new Request("https://arena.example/api/tea", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({}),
        }),
        env,
        ctx,
      )
    ).json();
    assert.deepEqual(first, { target_key: "global", count: 1, total: 1 });

    const second = await (
      await worker.fetch(
        new Request("https://arena.example/api/tea", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ target_key: "global" }),
        }),
        env,
        ctx,
      )
    ).json();
    assert.deepEqual(second, { target_key: "global", count: 2, total: 2 });

    const leader = await (
      await worker.fetch(
        new Request("https://arena.example/api/tea", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ target_key: "entry:top-1" }),
        }),
        env,
        ctx,
      )
    ).json();
    assert.deepEqual(leader, { target_key: "entry:top-1", count: 1, total: 3 });

    const longEntryKey = "sub_20261219abcdef::t5_mini_kv_engine::cross-neon-plan-deepseek-code-astra-review";
    const entryTea = await (
      await worker.fetch(
        new Request("https://arena.example/api/tea", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ target_key: longEntryKey }),
        }),
        env,
        ctx,
      )
    ).json();
    assert.deepEqual(entryTea, { target_key: longEntryKey, count: 1, total: 4 });

    const allTea = await (
      await worker.fetch(new Request("https://arena.example/api/tea?all=1"), env, ctx)
    ).json();
    assert.equal(allTea.total, 4);
    assert.equal(allTea.counts.global, 2);
    assert.equal(allTea.counts["entry:top-1"], 1);
    assert.equal(allTea.counts[longEntryKey], 1);

    const badKey = await worker.fetch(
      new Request("https://arena.example/api/tea", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ target_key: "bad key with spaces; DROP TABLE" }),
      }),
      env,
      ctx,
    );
    assert.equal(badKey.status, 400);
  });

  it("serves anonymous Turing matchups (encrypted reveal_token) and tallies blind votes", async () => {
    const turingBase = makeBaseLeaderboard();
    turingBase.tracks.push({ id: "t6_homo_turing", title: "说人话擂台", kind: "turing" });
    turingBase.entries.push(
      {
        entry_id: "t6_alpha::t6_homo_turing::solo-helium-high",
        submission_id: "t6_alpha",
        created_at: "2026-12-19T03:00:00Z",
        author: "Alice",
        author_github_login: "alice",
        trust_tier: "official",
        track_id: "t6_homo_turing",
        track_kind: "turing",
        recipe_id: "solo-helium-high",
        recipe_name: "Solo Helium High",
        recipe_fingerprint: "fp_t6_helium",
        topology: "solo",
        harnesses: ["agy"],
        models: ["gemini-helium-high"],
        recipe: {
          id: "solo-helium-high",
          topology: "solo",
          nodes: { code: { harness: "agy", model: "gemini-helium-high" } },
        },
        submission_count: 1,
        score: {
          pass_rate: 0.92,
          wall_seconds: 12.3,
          shared_gemini_usd_eq: 0.01,
          estimated_total_usd: 0.01,
          external_astra_calls: 0,
          external_calls: 0,
          cleanliness: null,
          review_f1: null,
          false_block_rate: null,
          finding_recall: null,
          optional_hit_rate: null,
          turing_fact_retention: 1.0,
          turing_anti_slop: 0.95,
          turing_meme_balance: 0.85,
        },
        trace_notice: "Official turing baseline.",
        changed_lines: 0,
        reference_diff_lines: 0,
        failed_calls: 0,
        calls: [],
        unified_diff: "",
        case_results: [
          {
            id: "scene_01_lockfile_rant",
            expected_verdict: "",
            verdict: "PASS",
            required_hits: ["lockfile", "cache", "frozen"],
            optional_hits: [],
            response: "凌晨两点终于把 lockfile 冲突和 CI 脏缓存理顺了，上 --frozen-lockfile 一把绿，先喝红茶压压惊（确信）。",
          },
        ],
      },
      {
        entry_id: "t6_beta::t6_homo_turing::pi-deepseek-v4",
        submission_id: "t6_beta",
        created_at: "2026-12-19T03:01:00Z",
        author: "Bob",
        author_github_login: "bob",
        trust_tier: "official",
        track_id: "t6_homo_turing",
        track_kind: "turing",
        recipe_id: "pi-deepseek-v4",
        recipe_name: "Pi DeepSeek V4",
        recipe_fingerprint: "fp_t6_deepseek",
        topology: "solo",
        harnesses: ["pi"],
        models: ["deepseek-v4-pro"],
        recipe: {
          id: "pi-deepseek-v4",
          topology: "solo",
          nodes: { code: { harness: "pi", model: "deepseek-v4-pro" } },
        },
        submission_count: 1,
        score: {
          pass_rate: 0.88,
          wall_seconds: 18.0,
          shared_gemini_usd_eq: null,
          estimated_total_usd: 0.02,
          external_astra_calls: 0,
          external_calls: 1,
          cleanliness: null,
          review_f1: null,
          false_block_rate: null,
          finding_recall: null,
          optional_hit_rate: null,
          turing_fact_retention: 1.0,
          turing_anti_slop: 0.9,
          turing_meme_balance: 0.78,
        },
        trace_notice: "Official turing baseline.",
        changed_lines: 0,
        reference_diff_lines: 0,
        failed_calls: 0,
        calls: [],
        unified_diff: "",
        case_results: [
          {
            id: "scene_01_lockfile_rant",
            expected_verdict: "",
            verdict: "PASS",
            required_hits: ["lockfile", "cache", "frozen"],
            optional_hits: [],
            response: "修到两点半，真凶是 lockfile 冲突叠加 CI 缓存脏了，清缓存加 --frozen-lockfile 总算过线，压力马斯内。",
          },
        ],
      },
    );
    env.ASSETS = createMockAssets(turingBase);

    // 1. Missing SESSION_SECRET fails closed with 503
    const noSecretRes = await worker.fetch(
      new Request("https://arena.example/api/turing/matchup?scene_id=scene_01_lockfile_rant"),
      { ...env, SESSION_SECRET: undefined },
      ctx,
    );
    assert.equal(noSecretRes.status, 503);

    // 2. Matchup hides all identifying fields and encrypts reveal_token
    const matchupRes = await worker.fetch(
      new Request("https://arena.example/api/turing/matchup?scene_id=scene_01_lockfile_rant"),
      env,
      ctx,
    );
    assert.equal(matchupRes.status, 200);
    const matchupRaw = await matchupRes.text();
    assert.ok(!matchupRaw.includes("helium"));
    assert.ok(!matchupRaw.includes("deepseek"));
    assert.ok(!matchupRaw.includes("t6_alpha"));
    assert.ok(!matchupRaw.includes("t6_beta"));
    const matchup = JSON.parse(matchupRaw);
    assert.equal(matchup.scene_id, "scene_01_lockfile_rant");
    assert.equal(matchup.left.slot, "A");
    assert.equal(matchup.right.slot, "B");
    assert.notEqual(matchup.left.text, matchup.right.text);
    assert.ok(matchup.reveal_token);

    // Even base64-decoding each half of reveal_token must NOT leak plaintext entry IDs
    const decodedParts = matchup.reveal_token
      .split(".")
      .map((p) => Buffer.from(p, "base64url").toString("utf8"))
      .join("");
    assert.ok(!decodedParts.includes("t6_alpha"));
    assert.ok(!decodedParts.includes("t6_beta"));

    // 3. Tampered token rejected with 400
    const tamperedRes = await worker.fetch(
      new Request("https://arena.example/api/turing/vote", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ reveal_token: `${matchup.reveal_token}x`, choice: "A" }),
      }),
      env,
      ctx,
    );
    assert.equal(tamperedRes.status, 400);

    // 4. Valid vote records D1 row, reveals A & B identities, and tallies stats
    const voteRes = await worker.fetch(
      new Request("https://arena.example/api/turing/vote", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ reveal_token: matchup.reveal_token, choice: "A" }),
      }),
      env,
      ctx,
    );
    assert.equal(voteRes.status, 200);
    const voteJson = await voteRes.json();
    assert.equal(voteJson.choice, "A");
    assert.equal(voteJson.winner_entry_id, voteJson.revealed.A.entry_id);
    assert.notEqual(voteJson.revealed.A.entry_id, voteJson.revealed.B.entry_id);
    assert.ok(voteJson.revealed.A.models.length > 0);
    assert.equal(voteJson.stats.total_votes, 1);

    // 5. Replaying same reveal_token returns 409 Conflict
    const replayRes = await worker.fetch(
      new Request("https://arena.example/api/turing/vote", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ reveal_token: matchup.reveal_token, choice: "B" }),
      }),
      env,
      ctx,
    );
    assert.equal(replayRes.status, 409);

    // 6. Second matchup vote increments tally and verifies D1 persistence
    const matchup2 = await (
      await worker.fetch(
        new Request("https://arena.example/api/turing/matchup?scene_id=scene_01_lockfile_rant"),
        env,
        ctx,
      )
    ).json();
    const vote2 = await (
      await worker.fetch(
        new Request("https://arena.example/api/turing/vote", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ reveal_token: matchup2.reveal_token, choice: "B" }),
        }),
        env,
        ctx,
      )
    ).json();
    assert.equal(vote2.stats.total_votes, 2);
    const sumWins = vote2.stats.entries.reduce((acc, item) => acc + item.wins, 0);
    assert.equal(sumWins, 2);

    // 7. Fail-closed check: missing SESSION_SECRET without ALLOW_UNAUTHENTICATED_DEV returns 503
    const turingBundle = makeValidBundle({ author: "TuringTester" });
    turingBundle.runs[0].track_id = "t6_homo_turing";
    turingBundle.runs[0].track_kind = "turing";
    turingBundle.runs[0].scene_responses = {
      scene_01_lockfile_rant: "凌晨两点修完 lockfile 冲突与 CI 脏缓存，先喝红茶。",
    };
    turingBundle.runs[0].claimed_score.turing_fact_retention = 1.0;
    turingBundle.runs[0].claimed_score.turing_anti_slop = 0.92;
    turingBundle.runs[0].claimed_score.turing_meme_balance = 0.88;
    const failClosedRes = await worker.fetch(
      new Request("https://arena.example/api/submissions", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(turingBundle),
      }),
      { ...env, GITHUB_CLIENT_ID: undefined, SESSION_SECRET: undefined },
      ctx,
    );
    assert.equal(failClosedRes.status, 503);

    // 8. Explicit ALLOW_UNAUTHENTICATED_DEV=true allows local dev submission and D1 accepts track_kind='turing'
    const turingSubRes = await worker.fetch(
      new Request("https://arena.example/api/submissions", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(turingBundle),
      }),
      { ...env, GITHUB_CLIENT_ID: undefined, SESSION_SECRET: undefined, ALLOW_UNAUTHENTICATED_DEV: "true" },
      ctx,
    );
    assert.equal(turingSubRes.status, 202);
    const turingSubJson = await turingSubRes.json();

    // 9. Public /api/leaderboard redacts T6 response text to preserve blind PK integrity
    const lbRes = await worker.fetch(
      new Request("https://arena.example/api/leaderboard?track=t6_homo_turing"),
      env,
      ctx,
    );
    assert.equal(lbRes.status, 200);
    const lbJson = await lbRes.json();
    assert.ok(lbJson.entries.length >= 2);
    for (const entry of lbJson.entries) {
      for (const c of entry.case_results) {
        assert.equal(c.response, "", "public /api/leaderboard must redact T6 blind responses");
      }
    }

    // 10. Public GET /api/submissions/:id redacts T6 scene_responses
    const pubSubRes = await worker.fetch(
      new Request(`https://arena.example/api/submissions/${turingSubJson.submission_id}`),
      env,
      ctx,
    );
    assert.equal(pubSubRes.status, 200);
    const pubSubJson = await pubSubRes.json();
    assert.deepEqual(pubSubJson.bundle.runs[0].scene_responses, {});

    // 11. D1 blob fallback works seamlessly when env.BUNDLES (R2) is omitted
    const d1OnlyEnv = { ...env, BUNDLES: undefined, ALLOW_UNAUTHENTICATED_DEV: "true" };
    const healthD1 = await worker.fetch(new Request("https://arena.example/api/health"), d1OnlyEnv, ctx);
    assert.equal(healthD1.status, 200);
    assert.equal((await healthD1.json()).storage_backend, "d1");

    const d1Payload = JSON.stringify(makeValidBundle());
    const d1Post = await worker.fetch(
      new Request("https://arena.example/api/submissions", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: d1Payload,
      }),
      d1OnlyEnv,
      ctx,
    );
    assert.equal(d1Post.status, 202);
    const d1Sub = await d1Post.json();
    const d1Raw = await worker.fetch(
      new Request(`https://arena.example/api/submissions/${d1Sub.submission_id}?raw=1`),
      d1OnlyEnv,
      ctx,
    );
    assert.equal(d1Raw.status, 200);
    assert.equal(await d1Raw.text(), d1Payload);
    const d1Get = await worker.fetch(
      new Request(`https://arena.example/api/submissions/${d1Sub.submission_id}`),
      d1OnlyEnv,
      ctx,
    );
    assert.equal(d1Get.status, 200);
    assert.equal((await d1Get.json()).submission_id, d1Sub.submission_id);
  });
});
