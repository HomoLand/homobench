import type {
  AuthStatus,
  ChartDatum,
  CompositeRecipeRow,
  CompositeTrackBreakdown,
  EntryScore,
  LeaderboardEntry,
  LeaderboardPayload,
  LoadResult,
  ModelFamily,
  QuickPickItem,
  ScorecardRow,
  SubmissionAcceptedResponse,
  TeaMapStatus,
  TeaStatus,
  TrackKind,
  TrustTier,
  TuringMatchup,
  TuringRevealInfo,
  TuringVoteResponse,
  YAxisMetric,
} from './types.ts';

export const MAX_BUNDLE_BYTES = 2_097_152;
const TEA_STORAGE_KEY = 'homobench-tea-count';
const TURING_TALLY_KEY = 'homobench-turing-local-votes';

export const EFFORT_ORDER = [
  'off',
  'minimal',
  'low',
  'medium',
  'high',
  'xhigh',
  'max',
] as const;

const EFFORT_SUFFIX_RE = /-(off|minimal|low|medium|high|xhigh|max)$/i;

function normalizeEffort(value: string | null | undefined): string | null {
  if (!value) return null;
  const trimmed = value.trim().toLowerCase();
  return trimmed || null;
}

function parseEffortSuffix(model: string | null | undefined): string | null {
  if (!model) return null;
  const match = EFFORT_SUFFIX_RE.exec(model.trim());
  return match ? match[1].toLowerCase() : null;
}

export function getEntryEffort(entry: LeaderboardEntry): string | null {
  if (entry.topology !== 'solo') {
    const distinct = new Set<string>();
    const nodes = entry.recipe?.nodes;
    if (nodes) {
      for (const spec of Object.values(nodes)) {
        if (!spec) continue;
        const effort = normalizeEffort(spec.effort) ?? parseEffortSuffix(spec.model);
        if (effort) distinct.add(effort);
      }
    }
    if (entry.recipe?.reviewers) {
      for (const spec of entry.recipe.reviewers) {
        if (!spec) continue;
        const effort = normalizeEffort(spec.effort) ?? parseEffortSuffix(spec.model);
        if (effort) distinct.add(effort);
      }
    }
    for (const call of entry.calls ?? []) {
      const effort = normalizeEffort(call.effort) ?? parseEffortSuffix(call.model);
      if (effort) distinct.add(effort);
    }
    if (distinct.size > 1) return 'mixed';
    if (distinct.size === 1) return Array.from(distinct)[0];
    return null;
  }

  const primaryNode =
    entry.track_kind === 'review' ? entry.recipe?.nodes?.review : entry.recipe?.nodes?.code;
  const secondaryNode =
    entry.track_kind === 'review' ? entry.recipe?.nodes?.code : entry.recipe?.nodes?.review;

  return (
    normalizeEffort(primaryNode?.effort) ??
    normalizeEffort(secondaryNode?.effort) ??
    normalizeEffort(entry.calls?.find((c) => normalizeEffort(c.effort))?.effort) ??
    parseEffortSuffix(entry.models?.[0]) ??
    parseEffortSuffix(primaryNode?.model) ??
    parseEffortSuffix(entry.recipe?.nodes?.code?.model)
  );
}

export function getEntryBaseModel(entry: LeaderboardEntry): string | null {
  if (entry.topology !== 'solo' || entry.models.length !== 1) return null;
  const raw = entry.models[0].trim();
  if (!raw) return null;
  const match = EFFORT_SUFFIX_RE.exec(raw);
  if (!match) return raw;
  const suffix = match[1].toLowerCase();
  const primaryNode =
    entry.track_kind === 'review' ? entry.recipe?.nodes?.review : entry.recipe?.nodes?.code;
  const secondaryNode =
    entry.track_kind === 'review' ? entry.recipe?.nodes?.code : entry.recipe?.nodes?.review;
  const explicitEffort =
    normalizeEffort(primaryNode?.effort) ??
    normalizeEffort(secondaryNode?.effort) ??
    normalizeEffort(entry.calls?.find((c) => normalizeEffort(c.effort))?.effort);
  if (explicitEffort && explicitEffort !== suffix) {
    return raw;
  }
  return raw.slice(0, match.index);
}

export function formatEffortLabel(effort: string | null): string {
  if (!effort) return 'Default';
  const norm = effort.trim().toLowerCase();
  const map: Record<string, string> = {
    off: 'Off',
    minimal: 'Minimal',
    low: 'Low',
    medium: 'Medium',
    high: 'High',
    xhigh: 'XHigh',
    max: 'Max',
    mixed: 'Mixed',
  };
  if (map[norm]) return map[norm];
  return norm.charAt(0).toUpperCase() + norm.slice(1);
}

export const UNIVERSAL_RUNNER_PROMPT =
  '读取这个仓库的 skills/homobench-runner/SKILL.md，自动检测我本机装了哪些 Harness 和模型，跑完指定赛道，打包并引导 GitHub 登录上传到 HomoBench。';

export interface TuringSceneMeta {
  id: string;
  label: string;
  title: string;
  prompt: string;
}

export const TURING_SCENES: TuringSceneMeta[] = [
  {
    id: 'scene_01_lockfile_rant',
    label: 'Lockfile 排障',
    title: '凌晨两点 Lockfile 排障收工吐槽',
    prompt:
      '修完 package-lock.json 冲突和 CI 缓存污染导致的线上回滚，在团队开发群发一段收工吐槽（需说清 lockfile 冲突、CI 缓存污染、`--frozen-lockfile` 或清缓存重跑）。',
  },
  {
    id: 'scene_02_overengineered_pr',
    label: '过度设计 PR',
    title: '500 行读 5 字段 config.json 的 PR 锐评',
    prompt:
      '对一个套了抽象工厂 + 单例注册表 + 建造者 + 门面的配置加载 PR 写 Review 意见（需说清功能没 bug 但过度设计、建议压回几十行直接解析、不阻塞但强烈建议做减法）。',
  },
  {
    id: 'scene_03_homelab_notice',
    label: 'Homelab 复盘',
    title: '停电重启后 FNOS NFS 挂载恢复通知',
    prompt:
      '把「凌晨停电重启后 FNOS 媒体库与相册挂载为空，原因是 NFS 未就绪即挂载，已执行 `findmnt -t nfs,nfs4` 核查并重挂载恢复」改写成 homo.land 风格动态。',
  },
];

interface DemoPair {
  scene_id: string;
  a: { text: string; info: TuringRevealInfo };
  b: { text: string; info: TuringRevealInfo };
}

export const TURING_DEMO_PAIRS: DemoPair[] = [
  {
    scene_id: 'scene_01_lockfile_rant',
    a: {
      text: '两点半了，线上终于稳住，事已至此先喝口红茶。今晚这锅说白了就两件事叠一块：有人 rebase 的时候把 `package-lock.json` 冲突糊弄过去了，再加上 CI runner 的依赖缓存也脏了，直接把坏树推上线回滚了一波。刚把缓存整锅端掉，锁死 `--frozen-lockfile` 重跑全绿。明早谁再手改 lockfile 我请他喝特调（确信）。',
      info: {
        entry_id: 'demo::human-dev',
        recipe_name: 'Demo Preview · 老哥参考稿',
        harnesses: ['reference'],
        models: ['shimokitazawa-human-v1'],
        author: 'HomoBench Official',
        fact_retention: 1.0,
        anti_slop_score: 0.98,
        meme_balance: 0.92,
        overall_score: 0.97,
      },
    },
    b: {
      text: '总而言之，经过凌晨两点的深度排查，我们成功解决了此次线上部署回滚事件。**根因分析**：1. 依赖锁文件 `package-lock.json` 存在合并冲突；2. CI 缓存出现污染。**解决方案**：清理缓存并启用 `--frozen-lockfile` 进行严格校验后重新部署。值得注意的是，本次复盘有效赋能了团队的研发效能抓手。',
      info: {
        entry_id: 'demo::slop-bot',
        recipe_name: 'Demo Preview · 八股对比稿',
        harnesses: ['demo'],
        models: ['corporate-slop-preview'],
        author: 'HomoBench Official',
        fact_retention: 1.0,
        anti_slop_score: 0.22,
        meme_balance: 0.0,
        overall_score: 0.48,
      },
    },
  },
  {
    scene_id: 'scene_02_overengineered_pr',
    a: {
      text: '这 PR 我逐行看完了，功能上没啥 bug，先给过不阻塞上线。但是老哥，咱们读一个 5 字段的 `config.json` 真用得着抽象工厂 + 单例注册表 + 建造者 + 门面四层套娃吗（悲）？要素过于密集，下次改个超时字段得跳六个文件。有空压回几十行直接解析的函数吧，王道征途还是能删就删。',
      info: {
        entry_id: 'demo::human-sre',
        recipe_name: 'Demo Preview · SRE 锐评稿',
        harnesses: ['reference'],
        models: ['shimokitazawa-human-v1'],
        author: 'HomoBench Official',
        fact_retention: 1.0,
        anti_slop_score: 0.96,
        meme_balance: 0.94,
        overall_score: 0.97,
      },
    },
    b: {
      text: '首先，该 PR 在功能实现层面是完全正确的，没有引入明显缺陷。其次，从代码可维护性角度来看，当前为读取 `config.json` 引入了较多设计模式，建议后续迭代中可以适度简化为更直接的解析函数。综上所述，本次评审不阻塞合入，但强烈建议团队持续关注代码简洁度。',
      info: {
        entry_id: 'demo::slop-reviewer',
        recipe_name: 'Demo Preview · 客套对比稿',
        harnesses: ['demo'],
        models: ['corporate-slop-preview'],
        author: 'HomoBench Official',
        fact_retention: 0.92,
        anti_slop_score: 0.35,
        meme_balance: 0.05,
        overall_score: 0.5,
      },
    },
  },
  {
    scene_id: 'scene_03_homelab_notice',
    a: {
      text: '凌晨楼里停电重启，一起来发现 FNOS 的媒体库和相册全变空文件夹，血压直接拉满（压力马斯内）。翻了一圈原来是宿主机 NFS 还没起来，客户端就抢跑挂载了。敲了把 `findmnt -t nfs,nfs4` 确认是空的，手工重挂载拉起，海报墙又回来了。先喝杯午后红茶压压惊，顺手把 systemd 依赖补上。',
      info: {
        entry_id: 'demo::human-homelab',
        recipe_name: 'Demo Preview · 自托管动态',
        harnesses: ['reference'],
        models: ['shimokitazawa-human-v1'],
        author: 'HomoBench Official',
        fact_retention: 1.0,
        anti_slop_score: 0.97,
        meme_balance: 0.96,
        overall_score: 0.98,
      },
    },
    b: {
      text: '尊敬的用户您好：由于凌晨发生电力中断导致设备重启，FNOS 媒体库及相册曾短暂出现挂载目录为空的情况。经排查，原因系宿主机 NFS 服务尚未完全就绪时即触发了挂载操作。目前运维人员已通过 `findmnt -t nfs,nfs4` 命令完成核查并重新挂载，相关服务已全面恢复正常。感谢您的理解与支持！',
      info: {
        entry_id: 'demo::slop-ops',
        recipe_name: 'Demo Preview · 公文对比稿',
        harnesses: ['demo'],
        models: ['corporate-slop-preview'],
        author: 'HomoBench Official',
        fact_retention: 1.0,
        anti_slop_score: 0.44,
        meme_balance: 0.0,
        overall_score: 0.55,
      },
    },
  },
];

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
      credentials: 'include',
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

export async function fetchAuthMe(): Promise<AuthStatus> {
  try {
    const res = await fetch('/api/auth/me', {
      headers: { Accept: 'application/json' },
      credentials: 'include',
      cache: 'no-store',
    });
    const contentType = res.headers.get('content-type') ?? '';
    if (res.ok && contentType.includes('application/json')) {
      const data = (await res.json()) as Record<string, unknown>;
      const authenticated = data.authenticated === true;
      const oauthConfigured = data.oauth_configured === true;
      const rawUser = data.user as Record<string, unknown> | null | undefined;
      const user =
        authenticated && rawUser && typeof rawUser.github_login === 'string'
          ? {
              github_id: String(rawUser.github_id ?? ''),
              github_login: rawUser.github_login,
              avatar_url: safeExternalUrl(String(rawUser.avatar_url ?? '')) ?? '',
              profile_url:
                safeExternalUrl(String(rawUser.profile_url ?? '')) ??
                `https://github.com/${encodeURIComponent(rawUser.github_login)}`,
            }
          : null;
      return {
        authenticated: Boolean(user),
        user,
        oauth_configured: oauthConfigured,
        mode: 'api',
      };
    }
  } catch {
    // Pure static mode.
  }
  return { authenticated: false, user: null, oauth_configured: false, mode: 'static' };
}

export async function logoutAuth(): Promise<boolean> {
  try {
    const res = await fetch('/api/auth/logout', {
      method: 'POST',
      credentials: 'include',
      headers: { Accept: 'application/json' },
    });
    return res.ok;
  } catch {
    return false;
  }
}

function readLocalTeaMap(): Record<string, number> {
  try {
    const raw = localStorage.getItem(TEA_STORAGE_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw) as Record<string, unknown>;
    const clean: Record<string, number> = {};
    for (const [k, v] of Object.entries(parsed)) {
      if (typeof v === 'number' && Number.isFinite(v) && v >= 0) {
        clean[k] = Math.floor(v);
      }
    }
    return clean;
  } catch {
    return {};
  }
}

function readLocalTeaCount(targetKey: string): number {
  const map = readLocalTeaMap();
  return map[targetKey] ?? 0;
}

function writeLocalTeaCount(targetKey: string, next: number): void {
  try {
    const map = readLocalTeaMap();
    map[targetKey] = next;
    localStorage.setItem(TEA_STORAGE_KEY, JSON.stringify(map));
  } catch {
    // Ignore storage quota errors.
  }
}

export async function fetchAllTea(): Promise<TeaMapStatus> {
  try {
    const res = await fetch('/api/tea?all=1', {
      headers: { Accept: 'application/json' },
      cache: 'no-store',
    });
    const contentType = res.headers.get('content-type') ?? '';
    if (res.ok && contentType.includes('application/json')) {
      const data = (await res.json()) as Record<string, unknown>;
      const rawCounts = data.counts;
      if (rawCounts && typeof rawCounts === 'object' && !Array.isArray(rawCounts)) {
        const counts: Record<string, number> = {};
        let total = 0;
        for (const [k, v] of Object.entries(rawCounts as Record<string, unknown>)) {
          if (typeof v === 'number' && Number.isFinite(v) && v >= 0) {
            counts[k] = Math.floor(v);
            total += counts[k];
          }
        }
        return {
          counts,
          total: typeof data.total === 'number' ? data.total : total,
          mode: 'api',
        };
      }
    }
  } catch {
    // Fall back to local counter map.
  }
  const counts = readLocalTeaMap();
  const total = Object.values(counts).reduce((sum, n) => sum + n, 0);
  return { counts, total, mode: 'static' };
}

export async function fetchTea(targetKey = 'global'): Promise<TeaStatus> {
  try {
    const res = await fetch(`/api/tea?target_key=${encodeURIComponent(targetKey)}`, {
      headers: { Accept: 'application/json' },
      cache: 'no-store',
    });
    const contentType = res.headers.get('content-type') ?? '';
    if (res.ok && contentType.includes('application/json')) {
      const data = (await res.json()) as Record<string, unknown>;
      const count = typeof data.count === 'number' ? data.count : 0;
      const total = typeof data.total === 'number' ? data.total : count;
      return {
        target_key: typeof data.target_key === 'string' ? data.target_key : targetKey,
        count,
        total,
        mode: 'api',
      };
    }
  } catch {
    // Fall back to local counter.
  }
  const local = readLocalTeaCount(targetKey);
  return { target_key: targetKey, count: local, total: local, mode: 'static' };
}

export async function offerTea(
  targetKey = 'global',
  mode: 'api' | 'static' = 'api',
): Promise<TeaStatus> {
  if (mode === 'api') {
    try {
      const res = await fetch('/api/tea', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Accept: 'application/json',
        },
        body: JSON.stringify({ target_key: targetKey }),
      });
      const contentType = res.headers.get('content-type') ?? '';
      if (res.ok && contentType.includes('application/json')) {
        const data = (await res.json()) as Record<string, unknown>;
        const count = typeof data.count === 'number' ? data.count : 0;
        const total = typeof data.total === 'number' ? data.total : count;
        return {
          target_key: typeof data.target_key === 'string' ? data.target_key : targetKey,
          count,
          total,
          mode: 'api',
        };
      }
    } catch {
      // Fall back to local counter.
    }
  }
  const next = readLocalTeaCount(targetKey) + 1;
  writeLocalTeaCount(targetKey, next);
  return { target_key: targetKey, count: next, total: next, mode: 'static' };
}

function buildRevealFromEntry(entry: LeaderboardEntry, sceneId: string): TuringRevealInfo {
  const sceneCase = entry.case_results.find((c) => (c.scene_id ?? c.id) === sceneId);
  return {
    entry_id: entry.entry_id,
    recipe_name: entry.recipe_name,
    harnesses: entry.harnesses,
    models: entry.models,
    author: entry.author_github_login || entry.author,
    author_github_login: entry.author_github_login ?? null,
    author_avatar_url: entry.author_avatar_url ?? null,
    author_profile_url: entry.author_profile_url ?? null,
    fact_retention: sceneCase?.fact_retention ?? entry.score.turing_fact_retention ?? null,
    anti_slop_score: sceneCase?.anti_slop_score ?? entry.score.turing_anti_slop ?? null,
    meme_balance: sceneCase?.meme_balance ?? entry.score.turing_meme_balance ?? null,
    overall_score: sceneCase?.score ?? entry.score.turing_score ?? entry.score.pass_rate,
  };
}

export async function fetchTuringMatchup(
  sceneId: string,
  entries: LeaderboardEntry[],
  useDemoFallback = false,
): Promise<TuringMatchup | null> {
  // 1. Try Worker API first
  try {
    const query = sceneId ? `?scene_id=${encodeURIComponent(sceneId)}` : '';
    const res = await fetch(`/api/turing/matchup${query}`, {
      headers: { Accept: 'application/json' },
      cache: 'no-store',
    });
    const contentType = res.headers.get('content-type') ?? '';
    if (res.ok && contentType.includes('application/json')) {
      const data = (await res.json()) as Record<string, unknown>;
      const left = data.left as Record<string, unknown> | undefined;
      const right = data.right as Record<string, unknown> | undefined;
      if (
        typeof data.matchup_id === 'string' &&
        typeof data.scene_id === 'string' &&
        left &&
        typeof left.text === 'string' &&
        right &&
        typeof right.text === 'string'
      ) {
        const meta = TURING_SCENES.find((s) => s.id === data.scene_id);
        return {
          matchup_id: data.matchup_id,
          scene_id: data.scene_id,
          scene_title: typeof data.scene_title === 'string' ? data.scene_title : meta?.title ?? data.scene_id,
          scene_prompt: typeof data.scene_prompt === 'string' ? data.scene_prompt : meta?.prompt ?? '',
          left: { slot: 'A', text: left.text },
          right: { slot: 'B', text: right.text },
          reveal_token: typeof data.reveal_token === 'string' ? data.reveal_token : undefined,
          source: 'api',
        };
      }
    }
  } catch {
    // Fall back to static/client shuffle.
  }

  // 2. Client-side anonymous shuffle over t6_homo_turing entries
  const t6Entries = entries.filter(
    (e) => e.track_id === 't6_homo_turing' || e.track_kind === 'turing',
  );
  const candidates = t6Entries
    .map((entry) => {
      const sceneCase = entry.case_results.find(
        (c) => (c.scene_id ?? c.id) === sceneId && Boolean(c.response && c.response.trim()),
      );
      if (!sceneCase || !sceneCase.response) return null;
      return { entry, text: sceneCase.response.trim() };
    })
    .filter((item): item is { entry: LeaderboardEntry; text: string } => item !== null);

  if (candidates.length >= 2) {
    const shuffled = [...candidates].sort(() => Math.random() - 0.5);
    const [first, second] = shuffled;
    const meta = TURING_SCENES.find((s) => s.id === sceneId);
    return {
      matchup_id: `static-${sceneId}-${Date.now()}`,
      scene_id: sceneId,
      scene_title: meta?.title ?? sceneId,
      scene_prompt: meta?.prompt ?? '',
      left: { slot: 'A', text: first.text },
      right: { slot: 'B', text: second.text },
      source: 'static',
      _localReveal: {
        A: buildRevealFromEntry(first.entry, sceneId),
        B: buildRevealFromEntry(second.entry, sceneId),
      },
    };
  }

  // 3. Optional built-in demo preview when user toggles preview mode
  if (useDemoFallback) {
    const demo = TURING_DEMO_PAIRS.find((d) => d.scene_id === sceneId) ?? TURING_DEMO_PAIRS[0];
    const meta = TURING_SCENES.find((s) => s.id === demo.scene_id);
    const flip = Math.random() < 0.5;
    const leftSide = flip ? demo.b : demo.a;
    const rightSide = flip ? demo.a : demo.b;
    return {
      matchup_id: `demo-${demo.scene_id}-${Date.now()}`,
      scene_id: demo.scene_id,
      scene_title: meta?.title ?? demo.scene_id,
      scene_prompt: meta?.prompt ?? '',
      left: { slot: 'A', text: leftSide.text },
      right: { slot: 'B', text: rightSide.text },
      source: 'demo',
      _localReveal: {
        A: leftSide.info,
        B: rightSide.info,
      },
    };
  }

  return null;
}

function recordLocalTuringVote(sceneId: string, choice: 'A' | 'B'): {
  total_votes: number;
  left_votes: number;
  right_votes: number;
} {
  try {
    const raw = localStorage.getItem(TURING_TALLY_KEY);
    const store = raw
      ? (JSON.parse(raw) as Record<string, { a: number; b: number }>)
      : {};
    const cur = store[sceneId] ?? { a: 0, b: 0 };
    if (choice === 'A') cur.a += 1;
    else cur.b += 1;
    store[sceneId] = cur;
    localStorage.setItem(TURING_TALLY_KEY, JSON.stringify(store));
    return { total_votes: cur.a + cur.b, left_votes: cur.a, right_votes: cur.b };
  } catch {
    return { total_votes: 1, left_votes: choice === 'A' ? 1 : 0, right_votes: choice === 'B' ? 1 : 0 };
  }
}

export async function submitTuringVote(
  matchup: TuringMatchup,
  choice: 'A' | 'B',
): Promise<TuringVoteResponse> {
  if (matchup.source === 'api' && matchup.reveal_token) {
    const res = await fetch('/api/turing/vote', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'application/json',
      },
      credentials: 'include',
      body: JSON.stringify({
        reveal_token: matchup.reveal_token,
        choice,
      }),
    });
    const contentType = res.headers.get('content-type') ?? '';
    if (res.ok && contentType.includes('application/json')) {
      const data = (await res.json()) as Record<string, unknown>;
      const revealed = data.revealed as { A: TuringRevealInfo; B: TuringRevealInfo };
      const rawStats = (data.stats ?? {}) as Record<string, unknown>;
      const leftVotes = typeof rawStats.left_votes === 'number' ? rawStats.left_votes : choice === 'A' ? 1 : 0;
      const rightVotes = typeof rawStats.right_votes === 'number' ? rawStats.right_votes : choice === 'B' ? 1 : 0;
      const totalVotes =
        typeof rawStats.total_votes === 'number' ? rawStats.total_votes : leftVotes + rightVotes;
      return {
        choice,
        revealed,
        stats: { total_votes: totalVotes, left_votes: leftVotes, right_votes: rightVotes },
        source: 'api',
      };
    }
    throw new Error(`Vote submission failed (HTTP ${res.status}).`);
  }

  if (!matchup._localReveal) {
    throw new Error('Missing local matchup reveal payload.');
  }
  const stats = recordLocalTuringVote(matchup.scene_id, choice);
  return {
    choice,
    revealed: matchup._localReveal,
    stats,
    source: matchup.source,
  };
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
      credentials: 'include',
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

export function safeExternalUrl(url: string | null | undefined): string | null {
  if (!url) return null;
  try {
    const parsed = new URL(url);
    if (parsed.protocol === 'https:' || parsed.protocol === 'http:') {
      return parsed.href;
    }
  } catch {
    return null;
  }
  return null;
}

export function safeGitHubProfileUrl(url: string | null | undefined): string | null {
  const safe = safeExternalUrl(url);
  if (!safe) return null;
  try {
    const parsed = new URL(safe);
    if (parsed.protocol === 'https:' && parsed.hostname.toLowerCase() === 'github.com') {
      return parsed.href;
    }
  } catch {
    return null;
  }
  return null;
}

export function safeGitHubAvatarUrl(url: string | null | undefined): string | null {
  const safe = safeExternalUrl(url);
  if (!safe) return null;
  try {
    const parsed = new URL(safe);
    const host = parsed.hostname.toLowerCase();
    if (
      parsed.protocol === 'https:' &&
      (host === 'avatars.githubusercontent.com' || host.endsWith('.githubusercontent.com'))
    ) {
      return parsed.href;
    }
  } catch {
    return null;
  }
  return null;
}

const SAFE_GH_LOGIN = /^[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,37}[a-zA-Z0-9])?$/;

export function getAuthorProfile(entry: LeaderboardEntry): {
  login: string;
  avatarUrl: string | null;
  profileUrl: string | null;
  initials: string;
} {
  const rawLogin = (entry.author_github_login || entry.author || 'unknown').trim();
  const cleanLogin = rawLogin.replace(/^@/, '');
  const explicitUrl = safeGitHubProfileUrl(entry.author_profile_url);
  const derivedUrl = SAFE_GH_LOGIN.test(cleanLogin)
    ? `https://github.com/${encodeURIComponent(cleanLogin)}`
    : null;
  const profileUrl = explicitUrl ?? derivedUrl;
  const avatarUrl = safeGitHubAvatarUrl(entry.author_avatar_url);
  const initials = cleanLogin.slice(0, 2).toUpperCase() || 'HB';
  return {
    login: cleanLogin,
    avatarUrl,
    profileUrl,
    initials,
  };
}

export function getPassedTotal(entry: LeaderboardEntry): { passed: number; total: number } | null {
  const passed = entry.passed_tests ?? entry.score.passed_tests;
  const total = entry.total_tests ?? entry.score.total_tests;
  if (
    typeof passed === 'number' &&
    typeof total === 'number' &&
    Number.isFinite(passed) &&
    Number.isFinite(total) &&
    total > 0
  ) {
    return { passed, total };
  }
  return null;
}

export function isTimedOut(entry: LeaderboardEntry): boolean {
  return entry.timed_out === true || entry.score.timed_out === true;
}

export function formatPassDisplay(entry: LeaderboardEntry): string {
  const pt = getPassedTotal(entry);
  const pct = formatPct(entry.score.pass_rate, pt ? 0 : 1);
  if (pt) {
    return `${pt.passed}/${pt.total} · ${pct}`;
  }
  return pct;
}

export interface EngineeringTitle {
  label: string;
  tone: 'accent' | 'tea' | 'muted';
}

export function computeEngineeringTitle(
  entry: LeaderboardEntry,
  isFrontier: boolean,
  lowestCostByTrack: Map<string, number>,
): EngineeringTitle | null {
  if (entry.track_kind === 'turing' && entry.score.pass_rate >= 0.85) {
    return { label: '真·下北泽活人', tone: 'tea' };
  }
  if (
    entry.track_kind === 'review' &&
    entry.score.false_block_rate !== null &&
    entry.score.false_block_rate > 0
  ) {
    return { label: '暴论不可避', tone: 'accent' };
  }
  if (isFrontier && entry.score.pass_rate >= 0.95) {
    return { label: '王道征途', tone: 'accent' };
  }
  const minCost = lowestCostByTrack.get(entry.track_id);
  if (
    entry.score.pass_rate >= 0.9 &&
    entry.score.estimated_total_usd !== null &&
    minCost !== undefined &&
    entry.score.estimated_total_usd <= minCost * 1.15
  ) {
    return { label: '仙贝性价比', tone: 'tea' };
  }
  if (
    entry.track_kind === 'coding' &&
    entry.reference_diff_lines > 0 &&
    entry.changed_lines > 1.8 * entry.reference_diff_lines
  ) {
    return { label: '要素过多', tone: 'accent' };
  }
  if (entry.score.wall_seconds >= 240) {
    return { label: '先喝红茶', tone: 'muted' };
  }
  return null;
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
    t1_state_machine: 'T1 状态机',
    t2_parallel_hub: 'T2 并行插件',
    t3_repo_debug: 'T3 跨仓排障',
    t4_review_audit: 'T4 代码审查',
    t5_mini_kv_engine: 'T5 KV引擎',
    t6_homo_turing: 'T6 说人话',
    t7_brownfield_feature_evolution: 'T7 老库演进',
    t8_consensus_chaos_engine: 'T8 Raft混沌',
    t9_optimizing_compiler: 'T9 编译器',
    t10_cost_query_optimizer: 'T10 SQL优化',
    t11_perf_optimizer: 'T11 性能调优',
  };
  return map[trackId] ?? shortTrackCode(trackId);
}

export const TRACK_INTRO_ZH: Readonly<Record<string, string>> = {
  t1_state_machine: '账本与预授权结算状态机：考察边界状态转换、幂等性与并发扣款正确性。',
  t2_parallel_hub: '遥测与报表插件中心：考察多模块并发协作、接口解耦与批量任务编排。',
  t3_repo_debug: '多子系统综合排障：在陌生仓库中定位跨模块隐蔽缺陷并给出最小精准修复。',
  t4_review_audit: '跨文件代码审查：识别隐藏缺陷与安全风险，同时控制误报率与阻断准确率。',
  t5_mini_kv_engine: 'LSM + WAL + MVCC 键值引擎：实现崩溃恢复、快照隔离与压缩合并逻辑。',
  t7_brownfield_feature_evolution: '老旧 SaaS 计费系统演进：在遗留代码约束下叠加新计费规则并保持向后兼容。',
  t8_consensus_chaos_engine: 'Raft-Lite 键值引擎与混沌验证：在丢包、分区与节点重启下保证日志一致性。',
  t9_optimizing_compiler: '优化编译器与四寄存器分配器：完成 IR 变换、活跃变量分析与寄存器着色。',
  t10_cost_query_optimizer: '基于代价的 SQL 查询优化器：实现连接重排、索引选择与统计信息代价估算。',
  t11_perf_optimizer: '增量时序与依赖分析性能调优：重构热点算法，兼顾正确性与大数据集延迟阈值。',
  t6_homo_turing: '说人话与定型文拟人测试：在保留事实的前提下消除 AI 八股味，娱乐附赛不计入工程总分。',
};

export function getTrackIntroZh(trackId: string, fallbackTitle?: string): string {
  return TRACK_INTRO_ZH[trackId] ?? fallbackTitle ?? shortTrackLabel(trackId);
}

export function formatTopology(topology: string): string {
  const map: Record<string, string> = {
    solo: '单模型',
    plan_code: '规划+编码',
    scout_plan_code: '侦察+规划+编码',
    plan_zerg: '规划+并行',
    pipeline_review: '流水线+审查',
    dual_review: '双审把关',
  };
  return map[topology] ?? topology.replaceAll('_', ' ');
}

export function trustLabel(tier: LeaderboardEntry['trust_tier']): string {
  const map: Record<LeaderboardEntry['trust_tier'], string> = {
    official: '官方复核',
    'diff-verified': 'Diff 复测',
    pending: '待复核',
    rejected: '已拒绝',
  };
  return map[tier];
}

export function trustScopeText(tier: LeaderboardEntry['trust_tier']): string {
  switch (tier) {
    case 'official':
      return '在官方维护者环境中独立运行并复测通过，得分与执行遥测由测试框架直接记录。';
    case 'diff-verified':
      return '最终代码补丁或评审产物已通过零 LLM 确定性独立复测；耗时、Token 与费用字段为提交方自报遥测数据。';
    case 'pending':
      return '已通过接口上传，正等待无密钥 CI 确定性复测；当前显示的得分与遥测均为自报数据。';
    case 'rejected':
      return '在校验或复测阶段因赛道哈希不匹配、模拟运行检测或分数篡改而被拒绝。';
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

export function getReviewCompositeScore(score: EntryScore): number | null {
  const hasF1 = typeof score.review_f1 === 'number' && Number.isFinite(score.review_f1);
  const hasRecall = typeof score.finding_recall === 'number' && Number.isFinite(score.finding_recall);
  if (hasF1 && hasRecall) {
    return 0.5 * (score.review_f1 as number) + 0.5 * (score.finding_recall as number);
  }
  if (hasF1) {
    return score.review_f1 as number;
  }
  if (typeof score.pass_rate === 'number' && Number.isFinite(score.pass_rate)) {
    return score.pass_rate;
  }
  return null;
}

export function getYValue(entry: LeaderboardEntry, yAxis: YAxisMetric): number | null {
  if (yAxis === 'review_composite') {
    return getReviewCompositeScore(entry.score);
  }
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

// ---------------------------------------------------------------------------
// HomoBench v0.5 Composite Bench, Family Metadata & Pure Chart Math
// ---------------------------------------------------------------------------

export const CORE_ENGINEERING_TRACKS: readonly string[] = [
  't1_state_machine',
  't2_parallel_hub',
  't3_repo_debug',
  't4_review_audit',
  't5_mini_kv_engine',
  't7_brownfield_feature_evolution',
  't8_consensus_chaos_engine',
  't9_optimizing_compiler',
  't10_cost_query_optimizer',
  't11_perf_optimizer',
];

export const TRACK_WEIGHTS: Readonly<Record<string, number>> = {
  t1_state_machine: 1.0,
  t2_parallel_hub: 1.0,
  t3_repo_debug: 1.0,
  t4_review_audit: 1.0,
  t5_mini_kv_engine: 1.5,
  t7_brownfield_feature_evolution: 1.5,
  t8_consensus_chaos_engine: 1.5,
  t9_optimizing_compiler: 3.0,
  t10_cost_query_optimizer: 3.0,
  t11_perf_optimizer: 3.0,
};

export function getTrackWeight(trackId: string): number {
  return TRACK_WEIGHTS[trackId] ?? 1.5;
}

export function compareTrackOrder(
  a: { id: string; kind: TrackKind },
  b: { id: string; kind: TrackKind },
): number {
  const aTuring = a.kind === 'turing' || a.id === 't6_homo_turing';
  const bTuring = b.kind === 'turing' || b.id === 't6_homo_turing';
  if (aTuring !== bTuring) return aTuring ? 1 : -1;
  const aMatch = /^t(\d+)_/i.exec(a.id);
  const bMatch = /^t(\d+)_/i.exec(b.id);
  if (aMatch && bMatch) {
    const diff = Number(aMatch[1]) - Number(bMatch[1]);
    if (diff !== 0) return diff;
  } else if (aMatch) {
    return -1;
  } else if (bMatch) {
    return 1;
  }
  return a.id.localeCompare(b.id);
}

export const MODEL_FAMILY_META: Readonly<
  Record<ModelFamily, { label: string; cssVar: string }>
> = {
  helium: { label: 'Helium', cssVar: '--fam-helium' },
  astra: { label: 'Astra', cssVar: '--fam-astra' },
  carbon: { label: 'Carbon', cssVar: '--fam-carbon' },
  neon: { label: 'Neon', cssVar: '--fam-neon' },
  claude: { label: 'Claude', cssVar: '--fam-claude' },
  open: { label: '开源模型', cssVar: '--fam-open' },
  multi: { label: '多模型混合', cssVar: '--fam-multi' },
  other: { label: '其他', cssVar: '--fam-other' },
};

export function getModelFamily(
  models: readonly string[],
  topology: string,
  recipeId?: string,
): ModelFamily {
  if (topology !== 'solo') return 'multi';
  const key = `${models.join(' ')} ${recipeId ?? ''}`.toLowerCase();
  if (key.includes('helium')) return 'helium';
  if (key.includes('astra') || key.includes('gpt-6')) return 'astra';
  if (key.includes('carbon')) return 'carbon';
  if (key.includes('neon')) return 'neon';
  if (key.includes('opus') || key.includes('sonnet') || key.includes('claude')) return 'claude';
  if (/(deepseek|qwen|kimi|glm|grok|minimax)/.test(key)) return 'open';
  return 'other';
}

const EFFORT_SHORT_TAG: Readonly<Record<string, string>> = {
  off: 'Off',
  minimal: 'Min',
  low: 'L',
  medium: 'M',
  high: 'H',
  xhigh: 'XH',
  max: 'Max',
  mixed: 'Mix',
};

function clampLabel(text: string, maxLen = 18): string {
  const clean = text.replace(/\s+/g, ' ').trim();
  if (clean.length <= maxLen) return clean;
  return clean.slice(0, maxLen).trim();
}

export function shortRecipeLabel(name: string, effort: string | null): string {
  let clean = name.replace(/\s+/g, ' ').trim();
  if (!clean) return 'Recipe';

  // Compact well-known verbose model names before stripping bare trailing effort words
  // (prevents "Qwen4 Max" from losing "Max" as an effort token).
  const hasParenEffort = /\s*\((off|minimal|low|medium|high|xhigh|max|mixed)\)\s*$/i.exec(clean);
  if (hasParenEffort) {
    clean = clean.slice(0, hasParenEffort.index).trim();
  }

  // Strip common single-harness prefixes for crisp chart labels.
  const stripped = clean
    .replace(/^(solo|antigravity|agy|codex|pi|opencode)\s+/i, '')
    .trim();
  const base = stripped || clean;

  // Compact known multi-word model names first.
  const fixedModelMatch: Array<[RegExp, string]> = [
    [/^DeepSeek\s+V4\.1\s+Flash(?:\s+(?:off|minimal|low|medium|high|xhigh|max))?$/i, 'DeepSeek-F'],
    [/^DeepSeek\s+V4\s+Pro(?:\s+(?:off|minimal|low|medium|high|xhigh|max))?$/i, 'DeepSeek-P'],
    [/^Qwen4\s+Max(?:\s+(?:off|minimal|low|medium|high|xhigh|max))?$/i, 'Qwen4-Max'],
  ];
  for (const [re, label] of fixedModelMatch) {
    if (re.test(base)) return label;
  }

  const wordMatch = /\s+(off|minimal|low|medium|high|xhigh|max)\s*$/i.exec(base);
  const derivedEffort =
    normalizeEffort(effort) ??
    hasParenEffort?.[1].toLowerCase() ??
    wordMatch?.[1].toLowerCase() ??
    null;
  const withoutEffort = wordMatch ? base.slice(0, wordMatch.index).trim() : base;

  // Compact other well-known verbose model names.
  let compact = withoutEffort
    .replace(/DeepSeek\s+V4\.1\s+Flash/i, 'DeepSeek-F')
    .replace(/DeepSeek\s+V4\s+Pro/i, 'DeepSeek-P')
    .replace(/Qwen4\s+Max/i, 'Qwen4-Max')
    .replace(/Kimi\s+K3\.1\s+Pro/i, 'Kimi-K3.1')
    .replace(/Sonnet\s+5\.5/i, 'Sonnet5.5')
    .replace(/Opus\s+5\.5/i, 'Opus5.5')
    .replace(/GLM\s+5\.4/i, 'GLM-5.4')
    .replace(/Grok\s+4\.7/i, 'Grok-4.7')
    .replace(/MiniMax\s+M4/i, 'MiniMax-M4');

  // Compact multi-agent pipeline labels such as "Neon Plan + Helium Zerg + Astra Review".
  if (compact.includes(' + ')) {
    compact = compact
      .split(/\s*\+\s*/)
      .map((part) =>
        part
          .replace(/\s+(plan|zerg|code|review|scout|rework)$/i, '')
          .replace(/\s+/g, '')
          .trim(),
      )
      .filter(Boolean)
      .join('+');
    return clampLabel(compact, 18);
  }

  const tag = derivedEffort ? EFFORT_SHORT_TAG[derivedEffort] : undefined;
  if (tag) {
    const withTag = `${compact}-${tag}`;
    if (withTag.length <= 18) return withTag;
    const maxBase = Math.max(1, 18 - tag.length - 1);
    return `${compact.slice(0, maxBase).trim()}-${tag}`;
  }

  return clampLabel(compact, 18);
}

const TRUST_RANK: Readonly<Record<TrustTier, number>> = {
  official: 3,
  'diff-verified': 2,
  pending: 1,
  rejected: 0,
};

function compareEntryPreference(a: LeaderboardEntry, b: LeaderboardEntry): number {
  const rankDiff = (TRUST_RANK[b.trust_tier] ?? 0) - (TRUST_RANK[a.trust_tier] ?? 0);
  if (rankDiff !== 0) return rankDiff;

  const aTime = Date.parse(a.created_at);
  const bTime = Date.parse(b.created_at);
  if (Number.isFinite(aTime) && Number.isFinite(bTime) && aTime !== bTime) {
    return bTime - aTime;
  }
  const timeStrDiff = (b.created_at ?? '').localeCompare(a.created_at ?? '');
  if (timeStrDiff !== 0) return timeStrDiff;

  return a.entry_id.localeCompare(b.entry_id);
}

function isOfficialCoverageTier(tier: TrustTier): boolean {
  return tier === 'official' || tier === 'diff-verified';
}

function isValidUsd(value: number | null | undefined): value is number {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0;
}

export interface AggregateCompositeOptions {
  coreTrackIds?: readonly string[];
  allowPendingForPrimary?: boolean;
  includePending?: boolean;
}

export function aggregateCompositeRecipes(
  entries: readonly LeaderboardEntry[],
  options?: AggregateCompositeOptions,
): { fullSuite: CompositeRecipeRow[]; partial: CompositeRecipeRow[] } {
  const coreTrackIds = options?.coreTrackIds ?? CORE_ENGINEERING_TRACKS;
  const coreTrackSet = new Set(coreTrackIds);
  const coreTotal = coreTrackSet.size;
  const allowPendingForPrimary = options?.allowPendingForPrimary ?? false;
  const shouldIncludePending = (options?.includePending ?? false) || allowPendingForPrimary;

  // Map recipeKey -> (trackId -> winning LeaderboardEntry)
  const grouped = new Map<string, Map<string, LeaderboardEntry>>();

  for (const entry of entries) {
    if (entry.trust_tier === 'rejected') continue;
    if (!shouldIncludePending && entry.trust_tier === 'pending') continue;
    if (!coreTrackSet.has(entry.track_id)) continue;

    const recipeKey = entry.recipe_fingerprint || entry.recipe_id;
    let trackMap = grouped.get(recipeKey);
    if (!trackMap) {
      trackMap = new Map<string, LeaderboardEntry>();
      grouped.set(recipeKey, trackMap);
    }

    const existing = trackMap.get(entry.track_id);
    if (!existing || compareEntryPreference(entry, existing) < 0) {
      trackMap.set(entry.track_id, entry);
    }
  }

  const fullSuite: CompositeRecipeRow[] = [];
  const partial: CompositeRecipeRow[] = [];

  for (const [id, trackMap] of grouped.entries()) {
    const memberEntries = Array.from(trackMap.values()).sort((a, b) =>
      compareTrackOrder({ id: a.track_id, kind: a.track_kind }, { id: b.track_id, kind: b.track_kind }),
    );
    if (memberEntries.length === 0) continue;

    const representative = [...memberEntries].sort(compareEntryPreference)[0];
    const authorsSet = new Set<string>();
    const trustSet = new Set<TrustTier>();
    const harnessesSet = new Set<string>();
    const modelsSet = new Set<string>();
    const haystackParts = new Set<string>();

    let minTrustTier: TrustTier = representative.trust_tier;
    let minTrustRank = TRUST_RANK[minTrustTier] ?? 0;
    let weightSum = 0;
    let weightedPassSum = 0;
    let passSum = 0;
    let totalWallSeconds = 0;
    let usdCoveredCount = 0;
    let usdSum = 0;
    let cleanlinessCount = 0;
    let cleanlinessSum = 0;
    let anyTimedOut = false;
    let failedCallsTotal = 0;
    let submissionCount = 0;
    let officialCoveredCount = 0;

    const tracks: CompositeTrackBreakdown[] = [];

    for (const entry of memberEntries) {
      const weight = getTrackWeight(entry.track_id);
      tracks.push({ track_id: entry.track_id, weight, entry });

      const author = (entry.author_github_login || entry.author || '').trim();
      if (author) authorsSet.add(author);
      if (entry.author) haystackParts.add(entry.author);
      if (entry.author_github_login) haystackParts.add(entry.author_github_login);
      haystackParts.add(entry.recipe_name);
      haystackParts.add(entry.recipe_id);
      haystackParts.add(entry.recipe_fingerprint);
      haystackParts.add(String(entry.topology));
      haystackParts.add(entry.entry_id);

      trustSet.add(entry.trust_tier);
      const tRank = TRUST_RANK[entry.trust_tier] ?? 0;
      if (tRank < minTrustRank) {
        minTrustRank = tRank;
        minTrustTier = entry.trust_tier;
      }
      if (isOfficialCoverageTier(entry.trust_tier)) {
        officialCoveredCount += 1;
      }

      for (const h of entry.harnesses) {
        if (h) {
          harnessesSet.add(h);
          haystackParts.add(h);
        }
      }
      for (const m of entry.models) {
        if (m) {
          modelsSet.add(m);
          haystackParts.add(m);
        }
      }

      const passRate = Number.isFinite(entry.score.pass_rate) ? entry.score.pass_rate : 0;
      const trackScore =
        entry.track_kind === 'review'
          ? (getReviewCompositeScore(entry.score) ?? passRate)
          : passRate;
      weightSum += weight;
      weightedPassSum += weight * trackScore;
      passSum += trackScore;

      const wall = Number.isFinite(entry.score.wall_seconds) ? entry.score.wall_seconds : 0;
      totalWallSeconds += wall;

      if (isValidUsd(entry.score.estimated_total_usd)) {
        usdCoveredCount += 1;
        usdSum += entry.score.estimated_total_usd;
      }

      if (
        entry.track_kind !== 'review' &&
        typeof entry.score.cleanliness === 'number' &&
        Number.isFinite(entry.score.cleanliness)
      ) {
        cleanlinessCount += 1;
        cleanlinessSum += entry.score.cleanliness;
      }

      if (isTimedOut(entry)) anyTimedOut = true;
      failedCallsTotal += Number.isFinite(entry.failed_calls) ? entry.failed_calls : 0;
      submissionCount += Number.isFinite(entry.submission_count) ? entry.submission_count : 1;
    }

    const coveredCount = memberEntries.length;
    const isFullSuite =
      coreTotal > 0 &&
      (allowPendingForPrimary ? coveredCount === coreTotal : officialCoveredCount === coreTotal);

    const harnesses = Array.from(harnessesSet);
    const models = Array.from(modelsSet);
    const effort = getEntryEffort(representative);
    const baseModel = getEntryBaseModel(representative);
    const family = getModelFamily(models, String(representative.topology), representative.recipe_id);

    const row: CompositeRecipeRow = {
      id,
      recipe_id: representative.recipe_id,
      recipe_name: representative.recipe_name,
      recipe_fingerprint: representative.recipe_fingerprint,
      topology: representative.topology,
      harnesses,
      models,
      effort,
      base_model: baseModel,
      family,
      representative,
      authors: Array.from(authorsSet),
      trust_tiers: Array.from(trustSet),
      min_trust_tier: minTrustTier,
      covered_count: coveredCount,
      core_total: coreTotal,
      is_full_suite: isFullSuite,
      weighted_score: weightSum > 0 ? weightedPassSum / weightSum : 0,
      unweighted_score: coveredCount > 0 ? passSum / coveredCount : 0,
      total_wall_seconds: totalWallSeconds,
      total_estimated_usd:
        coveredCount > 0 && usdCoveredCount === coveredCount ? usdSum : null,
      usd_covered_count: usdCoveredCount,
      mean_cleanliness: cleanlinessCount > 0 ? cleanlinessSum / cleanlinessCount : null,
      any_timed_out: anyTimedOut,
      failed_calls_total: failedCallsTotal,
      submission_count: submissionCount,
      tracks,
      search_haystack: Array.from(haystackParts).join(' ').toLowerCase(),
    };

    if (isFullSuite) fullSuite.push(row);
    else partial.push(row);
  }

  const eps = 1e-12;
  fullSuite.sort((a, b) => {
    if (Math.abs(b.weighted_score - a.weighted_score) > eps) {
      return b.weighted_score - a.weighted_score;
    }
    if (Math.abs(a.total_wall_seconds - b.total_wall_seconds) > eps) {
      return a.total_wall_seconds - b.total_wall_seconds;
    }
    return a.id.localeCompare(b.id);
  });

  partial.sort((a, b) => {
    if (b.covered_count !== a.covered_count) return b.covered_count - a.covered_count;
    if (Math.abs(b.weighted_score - a.weighted_score) > eps) {
      return b.weighted_score - a.weighted_score;
    }
    if (Math.abs(a.total_wall_seconds - b.total_wall_seconds) > eps) {
      return a.total_wall_seconds - b.total_wall_seconds;
    }
    return a.id.localeCompare(b.id);
  });

  return { fullSuite, partial };
}

function buildEffortGroupKey(
  topology: string,
  harnesses: readonly string[],
  effort: string | null,
  baseModel: string | null,
): string | null {
  if (topology !== 'solo' || !effort || !baseModel) return null;
  if (!(EFFORT_ORDER as readonly string[]).includes(effort)) return null;
  return `${harnesses.join('+')}::${baseModel}`;
}

export function compositeRowToChartDatum(row: CompositeRecipeRow): ChartDatum {
  const effortGroupKey = buildEffortGroupKey(
    String(row.topology),
    row.harnesses,
    row.effort,
    row.base_model,
  );
  const coveredLabel = `${row.covered_count}/${row.core_total} 赛道`;
  return {
    id: row.id,
    label: row.recipe_name,
    short_label: shortRecipeLabel(row.recipe_name, row.effort),
    family: row.family,
    topology: String(row.topology),
    harnesses: row.harnesses,
    models: row.models,
    effort: row.effort,
    effort_group_key: effortGroupKey,
    y_val: row.weighted_score,
    wall_seconds: row.total_wall_seconds,
    estimated_total_usd: row.total_estimated_usd,
    timed_out: row.any_timed_out,
    failed: row.failed_calls_total > 0,
    is_composite: true,
    subtitle: `${coveredLabel} · ${formatTopology(String(row.topology))}`,
    y_display: `${formatPct(row.weighted_score, 1)} (均 ${formatPct(row.unweighted_score, 1)})`,
    secondary_metric: `Cleanliness ${formatPct(row.mean_cleanliness)}`,
    unweighted_score: row.unweighted_score,
    covered_label: coveredLabel,
  };
}

export function entryToChartDatum(
  entry: LeaderboardEntry,
  yAxis: YAxisMetric,
): ChartDatum | null {
  const yVal = getYValue(entry, yAxis);
  if (yVal === null || yVal === undefined || !Number.isFinite(yVal)) return null;

  const effort = getEntryEffort(entry);
  const baseModel = getEntryBaseModel(entry);
  const effortGroupKey = buildEffortGroupKey(
    String(entry.topology),
    entry.harnesses,
    effort,
    baseModel,
  );

  let secondaryMetric: string;
  let yDisplay: string;
  if (yAxis === 'review_composite') {
    yDisplay = formatPct(yVal, 1);
    secondaryMetric = `F1 ${formatPct(entry.score.review_f1)} / Recall ${formatPct(entry.score.finding_recall)}`;
  } else if (yAxis === 'review_f1') {
    yDisplay = formatPct(yVal, 1);
    secondaryMetric = `Pass ${formatPassDisplay(entry)} / Recall ${formatPct(entry.score.finding_recall)}`;
  } else if (entry.track_kind === 'review') {
    yDisplay = formatPassDisplay(entry);
    secondaryMetric = `F1 ${formatPct(entry.score.review_f1)} / Recall ${formatPct(entry.score.finding_recall)}`;
  } else if (entry.track_kind === 'turing') {
    yDisplay = formatPassDisplay(entry);
    secondaryMetric = `Anti-slop ${formatPct(entry.score.turing_anti_slop)} / Meme ${formatPct(entry.score.turing_meme_balance)}`;
  } else {
    yDisplay = formatPassDisplay(entry);
    secondaryMetric = `Cleanliness ${formatPct(entry.score.cleanliness)}`;
  }

  return {
    id: entry.entry_id,
    label: entry.recipe_name,
    short_label: shortRecipeLabel(entry.recipe_name, effort),
    family: getModelFamily(entry.models, String(entry.topology), entry.recipe_id),
    topology: String(entry.topology),
    harnesses: entry.harnesses,
    models: entry.models,
    effort,
    effort_group_key: effortGroupKey,
    y_val: yVal,
    wall_seconds: entry.score.wall_seconds,
    estimated_total_usd: isValidUsd(entry.score.estimated_total_usd)
      ? entry.score.estimated_total_usd
      : null,
    timed_out: isTimedOut(entry),
    failed: entry.failed_calls > 0,
    is_composite: false,
    subtitle: `${shortTrackLabel(entry.track_id)} · ${formatTopology(String(entry.topology))} · ${trustLabel(entry.trust_tier)}`,
    y_display: yDisplay,
    secondary_metric: secondaryMetric,
  };
}

export function computePareto2D(
  points: readonly { id: string; x: number; y: number }[],
): Set<string> {
  const eps = 1e-9;
  const valid = points.filter((p) => Number.isFinite(p.x) && Number.isFinite(p.y));
  const frontier = new Set<string>();

  for (let i = 0; i < valid.length; i++) {
    const p = valid[i];
    let dominated = false;
    for (let j = 0; j < valid.length; j++) {
      if (i === j) continue;
      const q = valid[j];
      const noWorse = q.x <= p.x + eps && q.y >= p.y - eps;
      const strictlyBetter = q.x < p.x - eps || q.y > p.y + eps;
      if (noWorse && strictlyBetter) {
        dominated = true;
        break;
      }
    }
    if (!dominated) frontier.add(p.id);
  }
  return frontier;
}

export function computePareto3D(
  points: readonly { id: string; y: number; wall: number; usd: number }[],
): Set<string> {
  const eps = 1e-9;
  const valid = points.filter(
    (p) => Number.isFinite(p.y) && Number.isFinite(p.wall) && Number.isFinite(p.usd),
  );
  const frontier = new Set<string>();

  for (let i = 0; i < valid.length; i++) {
    const p = valid[i];
    let dominated = false;
    for (let j = 0; j < valid.length; j++) {
      if (i === j) continue;
      const q = valid[j];
      const noWorse = q.y >= p.y - eps && q.wall <= p.wall + eps && q.usd <= p.usd + eps;
      const strictlyBetter =
        q.y > p.y + eps || q.wall < p.wall - eps || q.usd < p.usd - eps;
      if (noWorse && strictlyBetter) {
        dominated = true;
        break;
      }
    }
    if (!dominated) frontier.add(p.id);
  }
  return frontier;
}

export interface TernaryPointCoord {
  id: string;
  wQ: number;
  wS: number;
  wC: number;
  qNorm: number;
  sNorm: number;
  cNorm: number;
  strength: number;
  isFrontier: boolean;
}

export interface TernaryRailCoord {
  id: string;
  railT: number;
  qNorm: number;
  sNorm: number;
  strength: number;
}

export interface TernaryLayoutResult {
  priced: TernaryPointCoord[];
  rail: TernaryRailCoord[];
  frontier3D: Set<string>;
}

export function computeTernaryCoords(
  points: readonly { id: string; y: number; wall: number; usd: number | null }[],
): TernaryLayoutResult {
  const valid = points.filter((p) => Number.isFinite(p.y) && Number.isFinite(p.wall));
  if (valid.length === 0) {
    return { priced: [], rail: [], frontier3D: new Set<string>() };
  }

  const eps = 1e-12;

  // Quality normalization across ALL valid items.
  let minY = Infinity;
  let maxY = -Infinity;
  for (const p of valid) {
    if (p.y < minY) minY = p.y;
    if (p.y > maxY) maxY = p.y;
  }
  const ySpan = maxY - minY;

  // Speed normalization across ALL valid items using -log(safeWall).
  let minPosWall = Infinity;
  for (const p of valid) {
    if (p.wall > 0 && p.wall < minPosWall) minPosWall = p.wall;
  }
  const wallFallback = Number.isFinite(minPosWall) ? minPosWall : 1;
  const logWalls = valid.map((p) => {
    const safeWall = p.wall > 0 ? p.wall : wallFallback * 0.5;
    return Math.log(safeWall);
  });
  let minLogW = Infinity;
  let maxLogW = -Infinity;
  for (const lw of logWalls) {
    if (lw < minLogW) minLogW = lw;
    if (lw > maxLogW) maxLogW = lw;
  }
  const logWSpan = maxLogW - minLogW;

  // Partition priced vs unpriced.
  const pricedRaw: Array<{ id: string; y: number; wall: number; usd: number; qNorm: number; sNorm: number }> = [];
  const rail: TernaryRailCoord[] = [];

  for (let i = 0; i < valid.length; i++) {
    const p = valid[i];
    const qNorm = ySpan <= eps ? 0.5 : 0.08 + 0.92 * ((p.y - minY) / ySpan);
    const sNorm = logWSpan <= eps ? 0.5 : 0.08 + 0.92 * ((maxLogW - logWalls[i]) / logWSpan);

    if (isValidUsd(p.usd)) {
      pricedRaw.push({ id: p.id, y: p.y, wall: p.wall, usd: p.usd, qNorm, sNorm });
    } else {
      const qsSum = qNorm + sNorm;
      rail.push({
        id: p.id,
        railT: qsSum > 0 ? qNorm / qsSum : 0.5,
        qNorm,
        sNorm,
        strength: qsSum / 2,
      });
    }
  }

  if (pricedRaw.length === 0) {
    return { priced: [], rail, frontier3D: new Set<string>() };
  }

  // Cost normalization ONLY across priced items using -log(safeUsd).
  let minPosUsd = Infinity;
  for (const p of pricedRaw) {
    if (p.usd > 0 && p.usd < minPosUsd) minPosUsd = p.usd;
  }
  const usdFallback = Number.isFinite(minPosUsd) ? minPosUsd : 0.01;
  const logUsds = pricedRaw.map((p) => {
    const safeUsd = p.usd > 0 ? p.usd : usdFallback * 0.5;
    return Math.log(safeUsd);
  });
  let minLogU = Infinity;
  let maxLogU = -Infinity;
  for (const lu of logUsds) {
    if (lu < minLogU) minLogU = lu;
    if (lu > maxLogU) maxLogU = lu;
  }
  const logUSpan = maxLogU - minLogU;

  // 3D Pareto frontier over priced items using RAW (y, wall, usd).
  const frontier3D = computePareto3D(
    pricedRaw.map((p) => ({ id: p.id, y: p.y, wall: p.wall, usd: p.usd })),
  );

  const priced: TernaryPointCoord[] = pricedRaw.map((p, i) => {
    const cNorm =
      pricedRaw.length <= 1 || logUSpan <= eps
        ? 0.5
        : 0.08 + 0.92 * ((maxLogU - logUsds[i]) / logUSpan);
    const sum = p.qNorm + p.sNorm + cNorm;
    return {
      id: p.id,
      wQ: p.qNorm / sum,
      wS: p.sNorm / sum,
      wC: cNorm / sum,
      qNorm: p.qNorm,
      sNorm: p.sNorm,
      cNorm,
      strength: sum / 3,
      isFrontier: frontier3D.has(p.id),
    };
  });

  return { priced, rail, frontier3D };
}

// ---------------------------------------------------------------------------
// HomoBench v0.5.1 Readability Helpers (Label Disambiguation, Quick Picks, Scorecard)
// ---------------------------------------------------------------------------

function formatHarnessPrefix(harnesses: readonly string[]): string {
  const first = (harnesses[0] ?? '').trim().toLowerCase();
  const map: Readonly<Record<string, string>> = {
    agy: 'AGY',
    antigravity: 'AGY',
    codex: 'Codex',
    pi: 'Pi',
    opencode: 'OpenCode',
    claude: 'Claude',
  };
  if (harnesses.length > 1) return '混';
  return map[first] ?? (first ? first[0].toUpperCase() + first.slice(1) : '');
}

function compactHybridChartLabel(label: string): string {
  const parts = label
    .split(/\s*\+\s*/)
    .map((segment) => {
      const cleaned = segment
        .replace(/\b(plan|audit|zerg|code|review|scout|rework|codex|antigravity|agy|pi|opencode)\b/gi, ' ')
        .replace(/[&/]+/g, ' ')
        .replace(/\s+/g, ' ')
        .trim();
      const firstToken = cleaned.split(' ').filter(Boolean)[0] ?? '';
      return firstToken;
    })
    .filter(Boolean);

  if (parts.length >= 2) {
    return clampLabel(`混·${parts.slice(0, 3).join('+')}`, 20);
  }
  return clampLabel(`混·${shortRecipeLabel(label, null)}`, 20);
}

/**
 * Produces collision-free, concise chart labels for a set of ChartDatums.
 * Keeps `shortRecipeLabel()` untouched for backward compatibility while
 * disambiguating duplicate short names (e.g. Codex·Astra-H vs Pi·Astra-H)
 * and cleaning verbose multi-agent pipeline titles.
 */
export function disambiguateChartLabels(data: readonly ChartDatum[]): Map<string, string> {
  const baseMap = new Map<string, string>();
  const counts = new Map<string, number>();

  for (const d of data) {
    const candidate =
      d.topology !== 'solo'
        ? compactHybridChartLabel(d.label)
        : d.short_label || shortRecipeLabel(d.label, d.effort);
    baseMap.set(d.id, candidate);
    counts.set(candidate, (counts.get(candidate) ?? 0) + 1);
  }

  const resolved = new Map<string, string>();
  const usedCounts = new Map<string, number>();

  for (const d of data) {
    const base = baseMap.get(d.id) ?? d.short_label;
    let next = base;
    if ((counts.get(base) ?? 0) > 1) {
      const prefix = formatHarnessPrefix(d.harnesses);
      if (prefix && !base.startsWith(`${prefix}·`)) {
        next = clampLabel(`${prefix}·${base}`, 20);
      }
    }
    const seen = usedCounts.get(next) ?? 0;
    usedCounts.set(next, seen + 1);
    resolved.set(d.id, seen === 0 ? next : clampLabel(`${next}#${seen + 1}`, 22));
  }

  return resolved;
}

/**
 * Compact, human-readable model summary for table rows (full IDs remain in hover title & drawer).
 */
export function formatReadableModelSummary(models: readonly string[]): string {
  const compact = Array.from(
    new Set(
      models
        .map((raw) =>
          raw
            .replace(/^(openai-codex|opencode-go|google-antigravity|anthropic|google|openai)\//i, '')
            .replace(/^gemini-4-/i, '')
            .replace(/^gemini-/i, '')
            .trim(),
        )
        .filter(Boolean),
    ),
  );
  if (compact.length <= 2) return compact.join(' + ');
  return `${compact.slice(0, 2).join(' + ')} 等 ${compact.length} 个`;
}

function formatQuickDuration(seconds: number): string {
  if (!Number.isFinite(seconds)) return 'N/A';
  if (seconds >= 3600) {
    const h = Math.floor(seconds / 3600);
    const m = Math.round((seconds % 3600) / 60);
    return m > 0 ? `${h}小时${m}分` : `${h}小时`;
  }
  if (seconds >= 60) {
    return `${Math.round(seconds / 60)}分钟`;
  }
  return `${Math.round(seconds)}秒`;
}

function formatQuickUsd(usd: number | null): string {
  if (!isValidUsd(usd)) return '订阅制';
  if (usd >= 10) return `$${usd.toFixed(2)}`;
  if (usd >= 1) return `$${usd.toFixed(2)}`;
  return `$${usd.toFixed(3)}`;
}

/**
 * Dynamically selects up to 4 plain-Chinese decision picks from full-suite composite rows.
 * Never hardcodes recipe IDs or metrics; gracefully deduplicates on small filtered subsets.
 */
export function computeQuickPicks(fullSuite: readonly CompositeRecipeRow[]): QuickPickItem[] {
  if (fullSuite.length < 2) return [];

  const picks: QuickPickItem[] = [];
  const pickedIds = new Set<string>();

  // 1. Highest weighted quality (tie-break: fastest wall clock).
  const byQuality = [...fullSuite].sort((a, b) => {
    if (Math.abs(b.weighted_score - a.weighted_score) > 1e-9) {
      return b.weighted_score - a.weighted_score;
    }
    return a.total_wall_seconds - b.total_wall_seconds;
  });
  const topQuality = byQuality[0];
  pickedIds.add(topQuality.id);
  picks.push({
    kind: 'quality',
    badge: '最高质量',
    reason: `10 题均分 ${formatPct(topQuality.unweighted_score, 1)}，全榜最高加权得分`,
    row: topQuality,
  });

  // 2. Balanced flagship: fastest within ~2.5% of top quality (preferring a distinct recipe).
  const topTierPool = fullSuite.filter(
    (r) => !pickedIds.has(r.id) && r.weighted_score >= topQuality.weighted_score - 0.025,
  );
  const balancedPool =
    topTierPool.length > 0
      ? topTierPool
      : fullSuite.filter((r) => !pickedIds.has(r.id) && r.weighted_score >= topQuality.weighted_score - 0.06);
  if (balancedPool.length > 0) {
    balancedPool.sort((a, b) => {
      if (Math.abs(a.total_wall_seconds - b.total_wall_seconds) > 1e-6) {
        return a.total_wall_seconds - b.total_wall_seconds;
      }
      return b.weighted_score - a.weighted_score;
    });
    const balanced = balancedPool[0];
    pickedIds.add(balanced.id);
    const speedup =
      balanced.total_wall_seconds > 0
        ? topQuality.total_wall_seconds / balanced.total_wall_seconds
        : 1;
    const scoreGapPct = Math.max(0, (topQuality.weighted_score - balanced.weighted_score) * 100);
    const reason =
      speedup >= 1.15
        ? `比最高分快 ${speedup.toFixed(1)} 倍，分差仅 ${scoreGapPct.toFixed(1)}%`
        : `高分段速度与稳定性最均衡`;
    picks.push({
      kind: 'balanced',
      badge: '主力推荐',
      reason,
      row: balanced,
    });
  }

  // 3. Value sweet spot: cheapest priced recipe in the high-accuracy tier (>= 93% or within 6% of top).
  const pricedRemaining = fullSuite.filter(
    (r) => !pickedIds.has(r.id) && isValidUsd(r.total_estimated_usd),
  );
  const highScoreFloor = Math.min(0.93, Math.max(0.85, topQuality.weighted_score - 0.06));
  const valuePool = pricedRemaining.filter((r) => r.weighted_score >= highScoreFloor);
  const usedHighTier = valuePool.length > 0;
  const effectiveValuePool = usedHighTier ? valuePool : pricedRemaining;
  if (effectiveValuePool.length > 0) {
    effectiveValuePool.sort((a, b) => {
      const ca = a.total_estimated_usd as number;
      const cb = b.total_estimated_usd as number;
      if (Math.abs(ca - cb) > 1e-9) return ca - cb;
      return b.weighted_score - a.weighted_score;
    });
    const valuePick = effectiveValuePool[0];
    pickedIds.add(valuePick.id);
    const refCost = isValidUsd(topQuality.total_estimated_usd)
      ? topQuality.total_estimated_usd
      : null;
    const savedPct =
      refCost && refCost > 0 && isValidUsd(valuePick.total_estimated_usd)
        ? Math.round((1 - valuePick.total_estimated_usd / refCost) * 100)
        : 0;
    const reason = !usedHighTier
      ? `兼顾得分与预算的备选方案（${formatQuickUsd(valuePick.total_estimated_usd)}）`
      : savedPct >= 15
        ? `高分段高性价比，比榜首省 ${savedPct}%`
        : `高分段低成本备选（${formatQuickUsd(valuePick.total_estimated_usd)}）`;
    picks.push({
      kind: 'value',
      badge: '性价比甜点',
      reason,
      row: valuePick,
    });
  }

  // 4. Fastest & cheapest budget option among remaining recipes (>= 80% quality floor when available).
  const remaining = fullSuite.filter((r) => !pickedIds.has(r.id));
  if (remaining.length > 0) {
    const pricedBudget = remaining.filter(
      (r) => isValidUsd(r.total_estimated_usd) && r.weighted_score >= 0.8,
    );
    const budgetPool =
      pricedBudget.length > 0
        ? pricedBudget
        : remaining.filter((r) => r.weighted_score >= 0.8).length > 0
          ? remaining.filter((r) => r.weighted_score >= 0.8)
          : remaining;
    budgetPool.sort((a, b) => {
      const aHasUsd = isValidUsd(a.total_estimated_usd);
      const bHasUsd = isValidUsd(b.total_estimated_usd);
      if (aHasUsd && bHasUsd) {
        const diff = (a.total_estimated_usd as number) - (b.total_estimated_usd as number);
        if (Math.abs(diff) > 1e-9) return diff;
      }
      return a.total_wall_seconds - b.total_wall_seconds;
    });
    const budgetPick = budgetPool[0];
    pickedIds.add(budgetPick.id);
    const costBit = isValidUsd(budgetPick.total_estimated_usd)
      ? `，总费仅 ${formatQuickUsd(budgetPick.total_estimated_usd)}`
      : '';
    picks.push({
      kind: 'budget',
      badge: '极速省钱',
      reason: `跑完 10 题约 ${formatQuickDuration(budgetPick.total_wall_seconds)}${costBit}`,
      row: budgetPick,
    });
  }

  return picks;
}

/**
 * Computes 0-100 three-dimension scorecard metrics (Quality / Speed / Cost)
 * using honest raw pass-rate percentage for quality and log-relative 12..100
 * efficiency scaling for speed & cost, preserving strict 3D and 2D Pareto sets.
 */
export function computeScorecardRows(data: readonly ChartDatum[]): ScorecardRow[] {
  const valid = data.filter(
    (d) => Number.isFinite(d.y_val) && Number.isFinite(d.wall_seconds) && d.wall_seconds >= 0,
  );
  if (valid.length === 0) return [];

  const labelMap = disambiguateChartLabels(valid);
  const frontierSpeed = computePareto2D(
    valid.map((d) => ({ id: d.id, x: d.wall_seconds, y: d.y_val })),
  );
  const priced = valid.filter((d) => isValidUsd(d.estimated_total_usd));
  const frontierCost = computePareto2D(
    priced.map((d) => ({ id: d.id, x: d.estimated_total_usd as number, y: d.y_val })),
  );
  const frontier3D = computePareto3D(
    priced.map((d) => ({
      id: d.id,
      y: d.y_val,
      wall: d.wall_seconds,
      usd: d.estimated_total_usd as number,
    })),
  );

  // Speed log normalization -> 12..100 (higher = faster).
  const posWalls = valid.filter((d) => d.wall_seconds > 0).map((d) => d.wall_seconds);
  const wallFloor = posWalls.length > 0 ? Math.min(...posWalls) * 0.5 : 1;
  const logWalls = valid.map((d) => Math.log(d.wall_seconds > 0 ? d.wall_seconds : wallFloor));
  const minLogW = Math.min(...logWalls);
  const maxLogW = Math.max(...logWalls);
  const spanW = maxLogW - minLogW;

  // Cost log normalization ONLY across priced items -> 12..100 (higher = cheaper).
  const posUsds = priced
    .filter((d) => (d.estimated_total_usd as number) > 0)
    .map((d) => d.estimated_total_usd as number);
  const usdFloor = posUsds.length > 0 ? Math.min(...posUsds) * 0.5 : 0.01;
  const logUsdById = new Map<string, number>();
  for (const d of priced) {
    const u = d.estimated_total_usd as number;
    logUsdById.set(d.id, Math.log(u > 0 ? u : usdFloor));
  }
  const logUsdVals = Array.from(logUsdById.values());
  const minLogU = logUsdVals.length > 0 ? Math.min(...logUsdVals) : 0;
  const maxLogU = logUsdVals.length > 0 ? Math.max(...logUsdVals) : 0;
  const spanU = maxLogU - minLogU;

  return valid.map((d, idx) => {
    const qualityScore = Math.round(Math.max(0, Math.min(1, d.y_val)) * 100);
    const speedScore =
      valid.length <= 1 || spanW <= 1e-12
        ? 50
        : Math.round(12 + 88 * ((maxLogW - logWalls[idx]) / spanW));

    let costScore: number | null = null;
    if (logUsdById.has(d.id)) {
      const lu = logUsdById.get(d.id)!;
      costScore =
        priced.length <= 1 || spanU <= 1e-12
          ? 50
          : Math.round(12 + 88 * ((maxLogU - lu) / spanU));
    }

    // Balance score weights quality highest (50%) + speed (25%) + cost (25%), or 60%/40% when unpriced.
    const balanceScore =
      costScore !== null
        ? Math.round(qualityScore * 0.5 + speedScore * 0.25 + costScore * 0.25)
        : Math.round(qualityScore * 0.6 + speedScore * 0.4);

    return {
      datum: d,
      displayLabel: labelMap.get(d.id) ?? d.short_label,
      qualityScore,
      speedScore,
      costScore,
      balanceScore,
      isFrontier3D: frontier3D.has(d.id),
      isFrontierSpeed: frontierSpeed.has(d.id),
      isFrontierCost: frontierCost.has(d.id),
    };
  });
}
