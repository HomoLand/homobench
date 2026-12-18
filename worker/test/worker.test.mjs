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
    assert.equal(healthJson.service, "homobench-arena");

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
