import type {
  LeaderboardEntry,
  LeaderboardPayload,
  LoadResult,
  SubmissionAcceptedResponse,
} from './types.ts';

export const MAX_BUNDLE_BYTES = 2_097_152;

function isLeaderboardPayload(value: unknown): value is LeaderboardPayload {
  if (!value || typeof value !== 'object') return false;
  const candidate = value as Record<string, unknown>;
  return (
    typeof candidate.schema_version === 'number' &&
    Array.isArray(candidate.tracks) &&
    Array.isArray(candidate.entries)
  );
}

export async function loadLeaderboard(includePending = false): Promise<LoadResult> {
  const apiUrl = includePending ? '/api/leaderboard?include_pending=1' : '/api/leaderboard';
  try {
    const res = await fetch(apiUrl, {
      headers: { Accept: 'application/json' },
      cache: 'no-store',
    });
    const contentType = res.headers.get('content-type') ?? '';
    if (res.ok && contentType.includes('application/json')) {
      const json: unknown = await res.json();
      if (isLeaderboardPayload(json)) {
        return { payload: json, mode: 'api', warning: null };
      }
    }
  } catch {
    // Worker API unavailable in pure static mode; fall back gracefully.
  }

  const staticRes = await fetch('./data/leaderboard.json', { cache: 'no-store' });
  if (!staticRes.ok) {
    throw new Error(`Failed to load static leaderboard (${staticRes.status})`);
  }
  const staticJson: unknown = await staticRes.json();
  if (!isLeaderboardPayload(staticJson)) {
    throw new Error('Static leaderboard.json does not match schema_version 2');
  }
  return { payload: staticJson, mode: 'static', warning: null };
}

export type SubmitResult =
  | { ok: true; data: SubmissionAcceptedResponse }
  | { ok: false; error: string; status?: number };

export async function submitBundleFile(file: File): Promise<SubmitResult> {
  if (file.size === 0) {
    return { ok: false, error: 'Selected file is empty.' };
  }
  if (file.size > MAX_BUNDLE_BYTES) {
    const mb = (file.size / (1024 * 1024)).toFixed(2);
    return {
      ok: false,
      error: `Bundle is ${mb} MB, which exceeds the 2.00 MB limit.`,
      status: 413,
    };
  }

  const rawText = await file.text();
  let parsed: unknown;
  try {
    parsed = JSON.parse(rawText);
  } catch {
    return { ok: false, error: 'File is not valid JSON.' };
  }

  if (!parsed || typeof parsed !== 'object') {
    return { ok: false, error: 'Bundle root must be a JSON object.' };
  }
  const obj = parsed as Record<string, unknown>;
  if (obj.mock === true) {
    return {
      ok: false,
      error: 'Mock bundles are rejected from the public Arena leaderboard.',
      status: 400,
    };
  }
  if (obj.bundle_version !== 1) {
    return {
      ok: false,
      error: 'Expected bundle_version: 1. Generate a bundle with python -m homobench pack.',
      status: 400,
    };
  }

  try {
    const res = await fetch('/api/submissions', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'application/json',
      },
      body: rawText,
    });

    const contentType = res.headers.get('content-type') ?? '';
    if (!contentType.includes('application/json')) {
      return {
        ok: false,
        status: res.status,
        error:
          'Worker API endpoint (/api/submissions) is not mounted on this static deployment. Use Path A (GitHub PR) or run homobench submit against a deployed Worker.',
      };
    }

    const body = (await res.json()) as Record<string, unknown>;
    if (!res.ok) {
      const msg = typeof body.error === 'string' ? body.error : `Upload failed (HTTP ${res.status}).`;
      return { ok: false, error: msg, status: res.status };
    }

    if (
      typeof body.submission_id === 'string' &&
      typeof body.bundle_sha256 === 'string' &&
      typeof body.trust_tier === 'string'
    ) {
      return {
        ok: true,
        data: {
          submission_id: body.submission_id,
          bundle_sha256: body.bundle_sha256,
          trust_tier: body.trust_tier as SubmissionAcceptedResponse['trust_tier'],
        },
      };
    }
    return { ok: false, error: 'Unexpected response payload from /api/submissions.' };
  } catch {
    return {
      ok: false,
      error:
        'Could not reach /api/submissions. This instance may be running in pure static mode; submit via GitHub PR (Path A) instead.',
    };
  }
}

export function escapeHtml(value: string): string {
  return value
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;');
}

export function formatPct(value: number | null | undefined, digits = 1): string {
  if (value === null || value === undefined || Number.isNaN(value)) return 'N/A';
  return `${(value * 100).toFixed(digits)}%`;
}

export function formatSeconds(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return 'N/A';
  return `${value.toFixed(2)}s`;
}

export function formatUsd(value: number | null | undefined, digits = 4): string {
  if (value === null || value === undefined || Number.isNaN(value)) return 'N/A';
  return `$${value.toFixed(digits)}`;
}

export function formatNumber(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return 'N/A';
  return value.toLocaleString('en-US');
}

export function shortTrackCode(trackId: string): string {
  const match = /^t(\d+)_/i.exec(trackId);
  return match ? `T${match[1]}` : trackId;
}

export function shortTrackLabel(trackId: string): string {
  const map: Record<string, string> = {
    t1_state_machine: 'T1 Ledger',
    t2_parallel_hub: 'T2 Plugin hub',
    t3_repo_debug: 'T3 Debug',
    t4_review_audit: 'T4 Review',
  };
  return map[trackId] ?? shortTrackCode(trackId);
}

export function formatTopology(topology: string): string {
  const map: Record<string, string> = {
    solo: 'Solo',
    plan_code: 'Plan + code',
    scout_plan_code: 'Scout + plan + code',
    plan_zerg: 'Plan + parallel',
    pipeline_review: 'Pipeline review',
    dual_review: 'Dual review',
  };
  return map[topology] ?? topology.replaceAll('_', ' ');
}

export function trustLabel(tier: LeaderboardEntry['trust_tier']): string {
  const map: Record<LeaderboardEntry['trust_tier'], string> = {
    official: 'Official',
    'diff-verified': 'Diff verified',
    pending: 'Pending',
    rejected: 'Rejected',
  };
  return map[tier];
}

export function trustScopeText(tier: LeaderboardEntry['trust_tier']): string {
  switch (tier) {
    case 'official':
      return 'Executed and verified on the official maintainer runner. Scores and execution traces are recorded directly by the harness.';
    case 'diff-verified':
      return 'Final artifact passed independent deterministic re-grade. Wall clock, token counts, and harness/model traces remain self-declared unless trust tier is official.';
    case 'pending':
      return 'Uploaded via API and awaiting secret-free CI re-grade. Displayed scores and traces are self-declared.';
    case 'rejected':
      return 'Rejected during validation or re-grade due to hash mismatch, mock detection, or tampered score claims.';
  }
}

export function shortHash(value: string, len = 10): string {
  if (!value) return 'N/A';
  const clean = value.replace(/^sha256:/, '');
  return clean.slice(0, len);
}

export function formatTimestamp(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return date.toISOString().replace('T', ' ').slice(0, 16) + ' UTC';
}

export function getYValue(entry: LeaderboardEntry, yAxis: 'pass_rate' | 'review_f1'): number | null {
  if (yAxis === 'review_f1') {
    return entry.score.review_f1;
  }
  return entry.score.pass_rate;
}

export function getXValue(
  entry: LeaderboardEntry,
  xAxis: 'wall_seconds' | 'estimated_total_usd',
): number | null {
  return xAxis === 'wall_seconds' ? entry.score.wall_seconds : entry.score.estimated_total_usd;
}
