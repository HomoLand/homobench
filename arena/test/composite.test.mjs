import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { describe, it } from 'node:test';
import { fileURLToPath } from 'node:url';
import path from 'node:path';

import {
  CORE_ENGINEERING_TRACKS,
  MODEL_FAMILY_META,
  TRACK_WEIGHTS,
  aggregateCompositeRecipes,
  compareTrackOrder,
  compositeRowToChartDatum,
  computePareto2D,
  computePareto3D,
  computeQuickPicks,
  computeScorecardRows,
  computeTernaryCoords,
  disambiguateChartLabels,
  entryToChartDatum,
  formatReadableModelSummary,
  getModelFamily,
  getReviewCompositeScore,
  getTrackWeight,
  getYValue,
  shortRecipeLabel,
} from '../src/data.ts';

function makeEntry(overrides = {}) {
  const trackId = overrides.track_id ?? 't1_state_machine';
  const trackKind =
    overrides.track_kind ??
    (trackId === 't4_review_audit'
      ? 'review'
      : trackId === 't6_homo_turing'
        ? 'turing'
        : 'coding');
  const recipeId = overrides.recipe_id ?? 'solo-helium-high';
  const recipeName = overrides.recipe_name ?? 'Solo Helium (high)';
  const fingerprint = overrides.recipe_fingerprint ?? `fp-${recipeId}`;
  const topology = overrides.topology ?? 'solo';
  const harnesses = overrides.harnesses ?? ['agy'];
  const models = overrides.models ?? ['gemini-helium-high'];

  const baseScore = {
    pass_rate: 0.9,
    wall_seconds: 100,
    shared_gemini_usd_eq: 0.1,
    estimated_total_usd: 0.25,
    external_astra_calls: 0,
    external_calls: 0,
    cleanliness: trackKind === 'review' ? null : 0.95,
    review_f1: trackKind === 'review' ? 0.88 : null,
    false_block_rate: trackKind === 'review' ? 0.0 : null,
    finding_recall: trackKind === 'review' ? 0.9 : null,
    optional_hit_rate: null,
    passed_tests: trackKind === 'review' ? null : 9,
    total_tests: trackKind === 'review' ? null : 10,
    timed_out: false,
  };

  return {
    entry_id: overrides.entry_id ?? `${recipeId}__${trackId}`,
    submission_id: overrides.submission_id ?? `sub_${recipeId}_${trackId}`,
    created_at: overrides.created_at ?? '2026-12-10T00:00:00Z',
    author: overrides.author ?? 'alice',
    author_github_login: overrides.author_github_login ?? 'alice',
    author_avatar_url: null,
    author_profile_url: null,
    trust_tier: overrides.trust_tier ?? 'diff-verified',
    track_id: trackId,
    track_kind: trackKind,
    recipe_id: recipeId,
    recipe_name: recipeName,
    recipe_fingerprint: fingerprint,
    topology,
    harnesses,
    models,
    recipe: overrides.recipe ?? {
      schema_version: 1,
      id: recipeId,
      name: recipeName,
      author: overrides.author ?? 'alice',
      description: 'test recipe',
      topology,
      nodes: {
        [trackKind === 'review' ? 'review' : 'code']: {
          harness: harnesses[0] ?? 'agy',
          model: models[0] ?? 'gemini-helium-high',
          effort: overrides.effort ?? 'high',
        },
      },
    },
    submission_count: overrides.submission_count ?? 1,
    score: { ...baseScore, ...(overrides.score ?? {}) },
    passed_tests: 'passed_tests' in overrides ? overrides.passed_tests : baseScore.passed_tests,
    total_tests: 'total_tests' in overrides ? overrides.total_tests : baseScore.total_tests,
    timed_out: overrides.timed_out ?? false,
    trace_notice: '',
    changed_lines: 10,
    reference_diff_lines: 10,
    failed_calls: overrides.failed_calls ?? 0,
    calls: overrides.calls ?? [],
    unified_diff: '',
    case_results: [],
  };
}

function makeSuiteEntries(recipeId, overrides = {}, trackIds = CORE_ENGINEERING_TRACKS) {
  return trackIds.map((trackId, idx) =>
    makeEntry({
      recipe_id: recipeId,
      recipe_fingerprint: overrides.recipe_fingerprint ?? `fp-${recipeId}`,
      recipe_name: overrides.recipe_name ?? recipeId,
      track_id: trackId,
      entry_id: `${recipeId}__${trackId}`,
      created_at: overrides.created_at ?? `2026-12-10T0${idx}:00:00Z`,
      ...overrides,
    }),
  );
}

describe('constants, ordering, family & short labels', () => {
  it('locks 10 core engineering tracks including t11_perf_optimizer and excluding t6_homo_turing', () => {
    assert.equal(CORE_ENGINEERING_TRACKS.length, 10);
    assert.equal(CORE_ENGINEERING_TRACKS.includes('t11_perf_optimizer'), true);
    assert.equal(CORE_ENGINEERING_TRACKS.includes('t6_homo_turing'), false);
    assert.equal(getTrackWeight('t1_state_machine'), 1.0);
    assert.equal(getTrackWeight('t5_mini_kv_engine'), 1.5);
    assert.equal(getTrackWeight('t9_optimizing_compiler'), 3.0);
    assert.equal(getTrackWeight('t10_cost_query_optimizer'), 3.0);
    assert.equal(getTrackWeight('t11_perf_optimizer'), 3.0);
    assert.equal(getTrackWeight('t99_future_track'), 1.5);
    assert.equal(TRACK_WEIGHTS.t10_cost_query_optimizer, 3.0);
    assert.equal(TRACK_WEIGHTS.t11_perf_optimizer, 3.0);
  });

  it('orders tracks numerically and always puts turing last', () => {
    const items = [
      { id: 't11_perf_optimizer', kind: 'coding' },
      { id: 't10_cost_query_optimizer', kind: 'coding' },
      { id: 't6_homo_turing', kind: 'turing' },
      { id: 't2_parallel_hub', kind: 'coding' },
      { id: 't1_state_machine', kind: 'coding' },
      { id: 't9_optimizing_compiler', kind: 'coding' },
    ];
    items.sort(compareTrackOrder);
    assert.deepEqual(
      items.map((x) => x.id),
      [
        't1_state_machine',
        't2_parallel_hub',
        't9_optimizing_compiler',
        't10_cost_query_optimizer',
        't11_perf_optimizer',
        't6_homo_turing',
      ],
    );
  });

  it('maps model families and short labels cleanly', () => {
    assert.equal(getModelFamily(['gemini-helium-high'], 'solo'), 'helium');
    assert.equal(getModelFamily(['gpt-6.3-astra'], 'solo'), 'astra');
    assert.equal(getModelFamily(['gemini-4-carbon-medium'], 'solo'), 'carbon');
    assert.equal(getModelFamily(['gemini-4-neon-xhigh'], 'solo'), 'neon');
    assert.equal(getModelFamily(['claude-opus-5-5-high'], 'solo'), 'claude');
    assert.equal(getModelFamily(['opencode-go/deepseek-v4.1-flash'], 'solo'), 'open');
    assert.equal(getModelFamily(['gemini-helium-high', 'gpt-6.3-astra'], 'pipeline_review'), 'multi');
    assert.equal(getModelFamily(['custom-local-model'], 'solo'), 'other');
    assert.equal(MODEL_FAMILY_META.helium.cssVar, '--fam-helium');
    assert.equal(MODEL_FAMILY_META.open.cssVar, '--fam-open');

    assert.equal(shortRecipeLabel('Solo Helium (high)', 'high'), 'Helium-H');
    assert.equal(shortRecipeLabel('Codex Astra (xhigh)', 'xhigh'), 'Astra-XH');
    assert.equal(shortRecipeLabel('AGY Carbon (medium)', 'medium'), 'Carbon-M');
    assert.equal(shortRecipeLabel('Pi DeepSeek V4.1 Flash', 'high'), 'DeepSeek-F');
    assert.equal(shortRecipeLabel('Pi DeepSeek V4.1 Flash High', 'high'), 'DeepSeek-F');
    assert.equal(shortRecipeLabel('Pi Qwen4 Max', 'high'), 'Qwen4-Max');
    assert.equal(shortRecipeLabel('Pi Qwen4 Max High', 'high'), 'Qwen4-Max');
    assert.ok(shortRecipeLabel('Neon Plan + Helium Zerg + Astra Review', null).length <= 18);
  });
});

describe('Group 1: fullSuite vs partial vs t6_homo_turing and unknown tracks', () => {
  it('separates fullSuite and partial dynamically and ignores t6 & unknown tracks', () => {
    const total = CORE_ENGINEERING_TRACKS.length;
    const oneLess = total - 1;
    const full = makeSuiteEntries('recipe-full');
    const partialTracks = CORE_ENGINEERING_TRACKS.slice(0, oneLess);
    const partialSuite = makeSuiteEntries('recipe-partial', {}, partialTracks);
    const t6ForPartial = makeEntry({
      recipe_id: 'recipe-partial',
      recipe_fingerprint: 'fp-recipe-partial',
      track_id: 't6_homo_turing',
      track_kind: 'turing',
      score: { pass_rate: 1.0, wall_seconds: 5, estimated_total_usd: 0.01 },
    });
    const unknownForPartial = makeEntry({
      recipe_id: 'recipe-partial',
      recipe_fingerprint: 'fp-recipe-partial',
      track_id: 't99_experimental_sandbox',
      track_kind: 'coding',
      score: { pass_rate: 1.0, wall_seconds: 5, estimated_total_usd: 0.01 },
    });
    const t6ForFull = makeEntry({
      recipe_id: 'recipe-full',
      recipe_fingerprint: 'fp-recipe-full',
      track_id: 't6_homo_turing',
      track_kind: 'turing',
      score: { pass_rate: 0.0, wall_seconds: 9999, estimated_total_usd: 99 },
    });

    const { fullSuite, partial } = aggregateCompositeRecipes([
      ...full,
      t6ForFull,
      ...partialSuite,
      t6ForPartial,
      unknownForPartial,
    ]);

    assert.equal(fullSuite.length, 1);
    assert.equal(fullSuite[0].recipe_id, 'recipe-full');
    assert.equal(fullSuite[0].covered_count, total);
    assert.equal(fullSuite[0].core_total, total);
    assert.equal(fullSuite[0].is_full_suite, true);
    assert.equal(fullSuite[0].total_wall_seconds, total * 100);

    assert.equal(partial.length, 1);
    assert.equal(partial[0].recipe_id, 'recipe-partial');
    assert.equal(partial[0].covered_count, oneLess);
    assert.equal(partial[0].core_total, total);
    assert.equal(partial[0].is_full_suite, false);
    assert.equal(partial[0].tracks.some((t) => t.track_id === 't6_homo_turing'), false);
    assert.equal(partial[0].tracks.some((t) => t.track_id === 't99_experimental_sandbox'), false);
  });

  it('computes weighted score using review_composite for review tracks and excludes review cleanliness', () => {
    const entries = [
      makeEntry({
        recipe_id: 'weighted-test',
        track_id: 't1_state_machine',
        score: { pass_rate: 1.0, cleanliness: 0.8, wall_seconds: 10, estimated_total_usd: 1 },
      }),
      makeEntry({
        recipe_id: 'weighted-test',
        track_id: 't4_review_audit',
        track_kind: 'review',
        score: {
          pass_rate: 0.0,
          review_f1: 0.6,
          finding_recall: 0.8,
          cleanliness: 0.1,
          wall_seconds: 20,
          estimated_total_usd: 2,
        },
      }),
      makeEntry({
        recipe_id: 'weighted-test',
        track_id: 't9_optimizing_compiler',
        score: { pass_rate: 0.5, cleanliness: 0.6, wall_seconds: 30, estimated_total_usd: 3 },
      }),
    ];

    const { partial } = aggregateCompositeRecipes(entries);
    assert.equal(partial.length, 1);
    const row = partial[0];
    // Review composite: 0.5 * 0.6 + 0.5 * 0.8 = 0.7 (not pass_rate 0.0)
    // Weights: t1=1, t4=1, t9=3 -> sum=5; weighted=(1*1 + 1*0.7 + 3*0.5)/5 = 3.2/5 = 0.64
    assert.ok(Math.abs(row.weighted_score - 0.64) < 1e-12);
    // Unweighted: (1 + 0.7 + 0.5)/3 = 2.2/3
    assert.ok(Math.abs(row.unweighted_score - 2.2 / 3) < 1e-12);
    // Review track t4 cleanliness (0.1) MUST be excluded -> mean(0.8, 0.6) = 0.7
    assert.ok(Math.abs(row.mean_cleanliness - 0.7) < 1e-12);
  });

  it('computes getReviewCompositeScore with proper fallbacks', () => {
    assert.ok(
      Math.abs(
        getReviewCompositeScore({ pass_rate: 0.2, review_f1: 0.6, finding_recall: 0.8 }) - 0.7,
      ) < 1e-12,
    );
    assert.equal(
      getReviewCompositeScore({ pass_rate: 0.2, review_f1: 0.6, finding_recall: null }),
      0.6,
    );
    assert.equal(
      getReviewCompositeScore({ pass_rate: 0.4, review_f1: null, finding_recall: 0.9 }),
      0.4,
    );
    assert.equal(
      getReviewCompositeScore({ pass_rate: Number.NaN, review_f1: null, finding_recall: null }),
      null,
    );
  });
});

describe('Group 2: Deterministic dedupe & trust boundaries', () => {
  it('dedupes by trustRank DESC -> created_at DESC -> entry_id ASC', () => {
    const entries = [
      // Trust tie-break: official beats newer diff-verified and pending
      makeEntry({
        recipe_id: 'dedupe',
        track_id: 't1_state_machine',
        entry_id: 'e-pending',
        trust_tier: 'pending',
        created_at: '2026-12-19T00:00:00Z',
        score: { pass_rate: 1.0 },
      }),
      makeEntry({
        recipe_id: 'dedupe',
        track_id: 't1_state_machine',
        entry_id: 'e-diff',
        trust_tier: 'diff-verified',
        created_at: '2026-12-18T00:00:00Z',
        score: { pass_rate: 0.8 },
      }),
      makeEntry({
        recipe_id: 'dedupe',
        track_id: 't1_state_machine',
        entry_id: 'e-official',
        trust_tier: 'official',
        created_at: '2026-12-10T00:00:00Z',
        score: { pass_rate: 0.75 },
      }),
      makeEntry({
        recipe_id: 'dedupe',
        track_id: 't1_state_machine',
        entry_id: 'e-rejected',
        trust_tier: 'rejected',
        created_at: '2026-12-20T00:00:00Z',
        score: { pass_rate: 1.0 },
      }),
      // Timestamp tie-break within same trust tier
      makeEntry({
        recipe_id: 'dedupe',
        track_id: 't2_parallel_hub',
        entry_id: 'e-old',
        trust_tier: 'diff-verified',
        created_at: '2026-12-10T00:00:00Z',
        score: { pass_rate: 0.2 },
      }),
      makeEntry({
        recipe_id: 'dedupe',
        track_id: 't2_parallel_hub',
        entry_id: 'e-new',
        trust_tier: 'diff-verified',
        created_at: '2026-12-15T00:00:00Z',
        score: { pass_rate: 0.6 },
      }),
      // entry_id ASC tie-break when trust and created_at are identical
      makeEntry({
        recipe_id: 'dedupe',
        track_id: 't3_repo_debug',
        entry_id: 'entry-z',
        trust_tier: 'diff-verified',
        created_at: '2026-12-15T00:00:00Z',
        score: { pass_rate: 0.1 },
      }),
      makeEntry({
        recipe_id: 'dedupe',
        track_id: 't3_repo_debug',
        entry_id: 'entry-a',
        trust_tier: 'diff-verified',
        created_at: '2026-12-15T00:00:00Z',
        score: { pass_rate: 0.9 },
      }),
    ];

    const { partial } = aggregateCompositeRecipes(entries, { includePending: true });
    assert.equal(partial.length, 1);
    const tracks = new Map(partial[0].tracks.map((t) => [t.track_id, t.entry.entry_id]));
    assert.equal(tracks.get('t1_state_machine'), 'e-official');
    assert.equal(tracks.get('t2_parallel_hub'), 'e-new');
    assert.equal(tracks.get('t3_repo_debug'), 'entry-a');
    assert.equal(partial[0].min_trust_tier, 'diff-verified');
  });

  it('never lets pending elevate a recipe into fullSuite unless allowPendingForPrimary is true', () => {
    const total = CORE_ENGINEERING_TRACKS.length;
    const oneLess = total - 1;
    const verifiedExceptLast = makeSuiteEntries(
      'pending-gap',
      { trust_tier: 'diff-verified' },
      CORE_ENGINEERING_TRACKS.slice(0, oneLess),
    );
    const onePending = makeEntry({
      recipe_id: 'pending-gap',
      recipe_fingerprint: 'fp-pending-gap',
      track_id: CORE_ENGINEERING_TRACKS[oneLess],
      trust_tier: 'pending',
    });

    const defaultRes = aggregateCompositeRecipes([...verifiedExceptLast, onePending]);
    assert.equal(defaultRes.fullSuite.length, 0);
    assert.equal(defaultRes.partial[0].covered_count, oneLess);

    const includedRes = aggregateCompositeRecipes([...verifiedExceptLast, onePending], {
      includePending: true,
    });
    assert.equal(includedRes.fullSuite.length, 0);
    assert.equal(includedRes.partial.length, 1);
    assert.equal(includedRes.partial[0].covered_count, total);
    assert.equal(includedRes.partial[0].is_full_suite, false);
    assert.equal(includedRes.partial[0].min_trust_tier, 'pending');

    const allowedRes = aggregateCompositeRecipes([...verifiedExceptLast, onePending], {
      allowPendingForPrimary: true,
    });
    assert.equal(allowedRes.fullSuite.length, 1);
    assert.equal(allowedRes.fullSuite[0].is_full_suite, true);
    assert.equal(allowedRes.fullSuite[0].min_trust_tier, 'pending');
  });
});

describe('Group 3: Strict missing USD vs genuine $0 cost', () => {
  it('returns null when partially or fully missing USD, and preserves exact 0 when all are $0', () => {
    const partialMissing = makeSuiteEntries('partial-usd').map((e, i) =>
      i === 4 ? { ...e, score: { ...e.score, estimated_total_usd: null } } : e,
    );
    const allMissing = makeSuiteEntries('no-usd').map((e) => ({
      ...e,
      score: { ...e.score, estimated_total_usd: null },
    }));
    const zeroCost = makeSuiteEntries('free-usd').map((e) => ({
      ...e,
      score: { ...e.score, estimated_total_usd: 0 },
    }));

    const { fullSuite } = aggregateCompositeRecipes([
      ...partialMissing,
      ...allMissing,
      ...zeroCost,
    ]);
    const byId = new Map(fullSuite.map((r) => [r.recipe_id, r]));

    assert.equal(byId.get('partial-usd').total_estimated_usd, null);
    assert.equal(byId.get('partial-usd').usd_covered_count, CORE_ENGINEERING_TRACKS.length - 1);

    assert.equal(byId.get('no-usd').total_estimated_usd, null);
    assert.equal(byId.get('no-usd').usd_covered_count, 0);

    assert.strictEqual(byId.get('free-usd').total_estimated_usd, 0);
    assert.equal(byId.get('free-usd').usd_covered_count, CORE_ENGINEERING_TRACKS.length);
  });
});

describe('Group 4: Ternary anti-degeneracy (single point, constant y, wall=0, all unpriced)', () => {
  it('handles single point and wall=0 / usd=0 without NaN or Infinity', () => {
    const single = computeTernaryCoords([{ id: 'only', y: 0.8, wall: 0, usd: 0 }]);
    assert.equal(single.priced.length, 1);
    assert.equal(single.rail.length, 0);
    assert.equal(single.priced[0].qNorm, 0.5);
    assert.equal(single.priced[0].sNorm, 0.5);
    assert.equal(single.priced[0].cNorm, 0.5);
    assert.ok(Number.isFinite(single.priced[0].wQ));
    assert.ok(Number.isFinite(single.priced[0].wS));
    assert.ok(Number.isFinite(single.priced[0].wC));
    assert.ok(Math.abs(single.priced[0].wQ + single.priced[0].wS + single.priced[0].wC - 1) < 1e-12);
    assert.deepEqual([...single.frontier3D], ['only']);
  });

  it('normalizes equal quality to 0.5 without division by zero, and handles wall=0 safely', () => {
    const res = computeTernaryCoords([
      { id: 'a', y: 0.9, wall: 0, usd: 0 },
      { id: 'b', y: 0.9, wall: 10, usd: 0.1 },
      { id: 'c', y: 0.9, wall: 100, usd: 1.0 },
      { id: 'u', y: 0.9, wall: 20, usd: null },
    ]);

    assert.equal(res.priced.length, 3);
    assert.equal(res.rail.length, 1);
    for (const p of res.priced) {
      assert.equal(p.qNorm, 0.5);
      assert.ok(Number.isFinite(p.sNorm) && p.sNorm >= 0.08 && p.sNorm <= 1);
      assert.ok(Number.isFinite(p.cNorm) && p.cNorm >= 0.08 && p.cNorm <= 1);
      assert.ok(Math.abs(p.wQ + p.wS + p.wC - 1) < 1e-12);
    }
    assert.equal(res.rail[0].id, 'u');
    assert.equal(res.rail[0].qNorm, 0.5);
    assert.ok(Number.isFinite(res.rail[0].railT));
    // Real $0 and wall=0 strictly dominate b and c
    assert.deepEqual([...res.frontier3D], ['a']);
  });

  it('leaves frontier3D empty when all items are unpriced', () => {
    const res = computeTernaryCoords([
      { id: 'quality-biased', y: 0.9, wall: 50, usd: null },
      { id: 'speed-biased', y: 0.5, wall: 10, usd: null },
      { id: 'strong-balanced', y: 0.9, wall: 10, usd: null },
    ]);
    assert.equal(res.priced.length, 0);
    assert.equal(res.rail.length, 3);
    assert.equal(res.frontier3D.size, 0);
    const byId = new Map(res.rail.map((r) => [r.id, r]));
    assert.ok(byId.get('quality-biased').railT > byId.get('speed-biased').railT);
    assert.ok(byId.get('strong-balanced').strength > byId.get('quality-biased').strength);
  });
});

describe('Group 5: 2D and 3D Pareto frontier ties & strict dominance', () => {
  it('computes 2D Pareto frontier keeping exact ties and excluding strictly dominated points', () => {
    const frontier = computePareto2D([
      { id: 'p1', x: 10, y: 0.8 },
      { id: 'p1-tie', x: 10, y: 0.8 },
      { id: 'dom-by-x', x: 15, y: 0.8 },
      { id: 'dom-by-y', x: 10, y: 0.7 },
      { id: 'dom-both', x: 20, y: 0.5 },
      { id: 'p2', x: 20, y: 0.95 },
    ]);
    assert.deepEqual([...frontier].sort(), ['p1', 'p1-tie', 'p2']);
  });

  it('computes 3D Pareto frontier keeping exact ties and trade-offs', () => {
    const frontier = computePareto3D([
      { id: 'best-fast', y: 0.8, wall: 10, usd: 2.0 },
      { id: 'best-fast-tie', y: 0.8, wall: 10, usd: 2.0 },
      { id: 'best-cheap', y: 0.8, wall: 30, usd: 0.0 },
      { id: 'best-smart', y: 0.95, wall: 50, usd: 5.0 },
      { id: 'dom-1', y: 0.8, wall: 15, usd: 2.5 },
      { id: 'dom-2', y: 0.75, wall: 10, usd: 2.0 },
      { id: 'dom-3', y: 0.8, wall: 30, usd: 0.1 },
    ]);
    assert.deepEqual([...frontier].sort(), [
      'best-cheap',
      'best-fast',
      'best-fast-tie',
      'best-smart',
    ]);
  });
});

describe('ChartDatum adapters & real leaderboard smoke check', () => {
  it('converts composite rows and single entries with effort_group_key and null guards', () => {
    const reviewEntry = makeEntry({
      recipe_id: 'opus-review',
      track_id: 't4_review_audit',
      track_kind: 'review',
      models: ['claude-opus-5-5-high'],
      effort: 'high',
      passed_tests: null,
      total_tests: null,
      score: { pass_rate: 1 / 3, review_f1: 0, finding_recall: 0.85, estimated_total_usd: 0.5, passed_tests: null, total_tests: null },
    });
    const datumComposite = entryToChartDatum(reviewEntry, 'review_composite');
    assert.ok(datumComposite !== null);
    assert.ok(Math.abs(datumComposite.y_val - 0.425) < 1e-12);
    assert.equal(datumComposite.y_display, '42.5%');
    assert.equal(datumComposite.secondary_metric, 'F1 0.0% / Recall 85.0%');

    assert.ok(Math.abs(getYValue(reviewEntry, 'pass_rate') - 1 / 3) < 1e-12);
    assert.equal(getYValue(reviewEntry, 'review_f1'), 0);
    assert.ok(Math.abs(getYValue(reviewEntry, 'review_composite') - 0.425) < 1e-12);

    const datumF1 = entryToChartDatum(reviewEntry, 'review_f1');
    assert.ok(datumF1 !== null);
    assert.equal(datumF1.effort_group_key, 'agy::claude-opus-5-5');
    assert.equal(datumF1.y_val, 0);
    assert.equal(datumF1.y_display, '0.0%');
    assert.ok(datumF1.secondary_metric.includes('Pass 33.3%'));
    assert.ok(datumF1.secondary_metric.includes('Recall 85.0%'));

    const datumPass = entryToChartDatum(reviewEntry, 'pass_rate');
    assert.ok(datumPass !== null);
    assert.equal(datumPass.y_display, '33.3%');
    assert.ok(datumPass.secondary_metric.includes('F1 0.0%'));
    assert.ok(datumPass.secondary_metric.includes('Recall 85.0%'));

    const missingF1 = makeEntry({
      track_id: 't1_state_machine',
      track_kind: 'coding',
      score: { review_f1: null },
    });
    assert.equal(entryToChartDatum(missingF1, 'review_f1'), null);

    const { partial } = aggregateCompositeRecipes([reviewEntry]);
    const compDatum = compositeRowToChartDatum(partial[0]);
    assert.equal(compDatum.is_composite, true);
    assert.equal(compDatum.covered_label, `1/${CORE_ENGINEERING_TRACKS.length} 赛道`);
    assert.equal(compDatum.effort_group_key, 'agy::claude-opus-5-5');
  });

  it('aggregates real leaderboard.json cleanly without NaN values', () => {
    const here = path.dirname(fileURLToPath(import.meta.url));
    const jsonPath = path.resolve(here, '../public/data/leaderboard.json');
    const payload = JSON.parse(readFileSync(jsonPath, 'utf8'));
    const { fullSuite, partial } = aggregateCompositeRecipes(payload.entries);
    assert.ok(fullSuite.length + partial.length > 0);
    for (const row of [...fullSuite, ...partial]) {
      assert.ok(Number.isFinite(row.weighted_score));
      assert.ok(Number.isFinite(row.unweighted_score));
      assert.ok(Number.isFinite(row.total_wall_seconds));
      assert.equal(row.tracks.some((t) => t.track_id === 't6_homo_turing'), false);
    }
  });
});

describe('Group 6: v0.5.1 Readability helpers (disambiguation, quick picks, scorecard)', () => {
  it('disambiguates colliding short labels across harnesses and compacts hybrid labels', () => {
    const e1 = makeEntry({
      recipe_id: 'codex-astra-high',
      recipe_name: 'Codex Astra High',
      harnesses: ['codex'],
      models: ['gpt-6.3-astra'],
      effort: 'high',
    });
    const e2 = makeEntry({
      recipe_id: 'pi-astra-high',
      recipe_name: 'Pi Astra High',
      harnesses: ['pi'],
      models: ['openai-codex/gpt-6.3-astra'],
      effort: 'high',
    });
    const e3 = makeEntry({
      recipe_id: 'hybrid-1',
      recipe_name: 'Astra Plan & Audit + Helium Zerg',
      topology: 'pipeline_review',
      harnesses: ['agy', 'codex'],
      models: ['gemini-helium-high', 'gpt-6.3-astra'],
      effort: 'mixed',
    });

    const data = [
      entryToChartDatum(e1, 'pass_rate'),
      entryToChartDatum(e2, 'pass_rate'),
      entryToChartDatum(e3, 'pass_rate'),
    ].filter(Boolean);
    const map = disambiguateChartLabels(data);
    assert.equal(map.get(e1.entry_id), 'Codex·Astra-H');
    assert.equal(map.get(e2.entry_id), 'Pi·Astra-H');
    assert.equal(map.get(e3.entry_id), '混·Astra+Helium');
    assert.equal(
      formatReadableModelSummary(['openai-codex/gpt-6.3-astra', 'gemini-4-carbon-high']),
      'gpt-6.3-astra + carbon-high',
    );
  });

  it('computes deduplicated dynamic quick picks on real leaderboard fullSuite', () => {
    const here = path.dirname(fileURLToPath(import.meta.url));
    const jsonPath = path.resolve(here, '../public/data/leaderboard.json');
    const payload = JSON.parse(readFileSync(jsonPath, 'utf8'));
    const { fullSuite } = aggregateCompositeRecipes(payload.entries);
    const picks = computeQuickPicks(fullSuite);
    assert.equal(picks.length, 4);
    const ids = new Set(picks.map((p) => p.row.id));
    assert.equal(ids.size, 4);
    assert.equal(picks[0].kind, 'quality');
    assert.equal(picks[1].kind, 'balanced');
    assert.equal(picks[2].kind, 'value');
    assert.equal(picks[3].kind, 'budget');
    // Fewer than 2 recipes returns empty quick picks
    assert.deepEqual(computeQuickPicks(fullSuite.slice(0, 1)), []);
  });

  it('computes honest scorecard bars keeping null cost as null (never $0)', () => {
    const here = path.dirname(fileURLToPath(import.meta.url));
    const jsonPath = path.resolve(here, '../public/data/leaderboard.json');
    const payload = JSON.parse(readFileSync(jsonPath, 'utf8'));
    const { fullSuite } = aggregateCompositeRecipes(payload.entries);
    const chartData = fullSuite.map(compositeRowToChartDatum);
    const rows = computeScorecardRows(chartData);
    assert.equal(rows.length, fullSuite.length);
    const unpriced = rows.filter((r) => r.datum.estimated_total_usd === null);
    const priced = rows.filter((r) => r.datum.estimated_total_usd !== null);
    assert.ok(unpriced.length > 0 && priced.length > 0);
    for (const r of unpriced) {
      assert.equal(r.costScore, null);
      assert.equal(r.isFrontier3D, false);
    }
    for (const r of priced) {
      assert.ok(r.costScore !== null && r.costScore >= 12 && r.costScore <= 100);
      assert.ok(r.qualityScore >= 0 && r.qualityScore <= 100);
      assert.ok(r.speedScore >= 12 && r.speedScore <= 100);
    }
  });
});
