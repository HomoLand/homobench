import './styles.css';
import {
  highlightChartDatum,
  renderDualParetoCharts,
  renderScorecardMatrix,
  renderTernaryChart,
} from './charts.ts';
import { renderWorkflowDag } from './dag.ts';
import {
  aggregateCompositeRecipes,
  compareTrackOrder,
  compositeRowToChartDatum,
  computeEngineeringTitle,
  computeQuickPicks,
  CORE_ENGINEERING_TRACKS,
  EFFORT_ORDER,
  entryToChartDatum,
  escapeHtml,
  fetchAllTea,
  fetchAuthMe,
  fetchTuringMatchup,
  formatEffortLabel,
  formatNumber,
  formatPassDisplay,
  formatPct,
  formatReadableModelSummary,
  formatSeconds,
  formatTimestamp,
  formatTopology,
  formatUsd,
  getAuthorProfile,
  getEntryEffort,
  getPassedTotal,
  getReviewCompositeScore,
  getTrackIntroZh,
  getTrackWeight,
  isTimedOut,
  loadLeaderboard,
  logoutAuth,
  MODEL_FAMILY_META,
  offerTea,
  safeExternalUrl,
  safeGitHubProfileUrl,
  shortHash,
  shortTrackLabel,
  submitBundleFile,
  submitTuringVote,
  trustLabel,
  trustScopeText,
  TURING_SCENES,
  UNIVERSAL_RUNNER_PROMPT,
} from './data.ts';
import type {
  AuthStatus,
  ChartDatum,
  ChartRenderResult,
  ChartViewMode,
  CompositeRecipeRow,
  LeaderboardEntry,
  LeaderboardPayload,
  ModelFamily,
  ScorecardSortKey,
  SortColumn,
  ThemeMode,
  TrustTier,
  TuringMatchup,
  TuringRevealInfo,
  TuringVoteResponse,
  XScaleMode,
  YAxisMetric,
} from './types.ts';

const THEME_STORAGE_KEY = 'homobench-theme';

interface AppState {
  payload: LeaderboardPayload | null;
  mode: 'api' | 'static';
  theme: ThemeMode;
  teaCounts: Record<string, number>;
  teaOfferedKeys: Set<string>;
  teaBusyKeys: Set<string>;
  auth: AuthStatus;
  authLoading: boolean;
  trackFilter: string;
  harnessFilter: string;
  topologyFilter: string;
  effortFilter: string;
  tierFilter: string;
  searchQuery: string;
  includePending: boolean;
  chartViewMode: ChartViewMode;
  xScaleMode: XScaleMode;
  yAxis: YAxisMetric;
  scorecardSort: ScorecardSortKey;
  sortCol: SortColumn;
  sortDir: 'asc' | 'desc';
  compositeSortCol: SortColumn;
  compositeSortDir: 'asc' | 'desc';
  selectedEntryId: string | null;
  selectedCompositeId: string | null;
  compositeBackRow: CompositeRecipeRow | null;
  openDrawer: 'none' | 'recipe' | 'composite' | 'submit';
  frontierIds: Set<string>;
  turingSceneId: string;
  turingDemoEnabled: boolean;
  turingMatchup: TuringMatchup | null;
  turingVote: TuringVoteResponse | null;
  turingLoading: boolean;
  turingError: string | null;
}

const TRUST_ORDER: Record<TrustTier, number> = {
  official: 0,
  'diff-verified': 1,
  pending: 2,
  rejected: 3,
};

const DEFAULT_TRACK_LIST = [
  { id: 't1_state_machine', title: '账本与预授权结算状态机', kind: 'coding' as const },
  { id: 't2_parallel_hub', title: '遥测与报表插件中心', kind: 'coding' as const },
  { id: 't3_repo_debug', title: '多子系统综合排障', kind: 'coding' as const },
  { id: 't4_review_audit', title: '跨文件代码审查', kind: 'review' as const },
  { id: 't5_mini_kv_engine', title: 'LSM + WAL + MVCC 键值引擎', kind: 'coding' as const },
  { id: 't7_brownfield_feature_evolution', title: '老旧 SaaS 计费系统演进', kind: 'coding' as const },
  { id: 't8_consensus_chaos_engine', title: 'Raft-Lite 键值引擎与混沌验证', kind: 'coding' as const },
  { id: 't9_optimizing_compiler', title: '优化编译器与四寄存器分配器', kind: 'coding' as const },
  { id: 't10_cost_query_optimizer', title: '基于代价的 SQL 查询优化器', kind: 'coding' as const },
  { id: 't11_perf_optimizer', title: '增量时序与依赖分析性能调优', kind: 'coding' as const },
  { id: 't6_homo_turing', title: '说人话 / Homo 定型文拟人测试', kind: 'turing' as const },
];

function readInitialTheme(): ThemeMode {
  try {
    const saved = localStorage.getItem(THEME_STORAGE_KEY);
    if (saved === 'vhs' || saved === 'tea') return saved;
  } catch {
    // Ignore storage errors.
  }
  const attr = document.documentElement.getAttribute('data-theme');
  return attr === 'vhs' ? 'vhs' : 'tea';
}

function applyTheme(next: ThemeMode): void {
  state.theme = next;
  document.documentElement.setAttribute('data-theme', next);
  try {
    localStorage.setItem(THEME_STORAGE_KEY, next);
  } catch {
    // Ignore storage errors.
  }
  document.querySelectorAll<HTMLButtonElement>('#theme-toggle button').forEach((btn) => {
    const active = btn.dataset.themeBtn === next;
    btn.classList.toggle('is-active', active);
    btn.setAttribute('aria-pressed', active ? 'true' : 'false');
  });
}

const state: AppState = {
  payload: null,
  mode: 'static',
  theme: readInitialTheme(),
  teaCounts: {},
  teaOfferedKeys: new Set(),
  teaBusyKeys: new Set(),
  auth: { authenticated: false, user: null, oauth_configured: false, mode: 'static' },
  authLoading: true,
  trackFilter: 'all',
  harnessFilter: 'all',
  topologyFilter: 'all',
  effortFilter: 'all',
  tierFilter: 'all',
  searchQuery: '',
  includePending: false,
  chartViewMode: 'dual',
  xScaleMode: 'log',
  yAxis: 'pass_rate',
  scorecardSort: 'quality',
  sortCol: 'pass_rate',
  sortDir: 'desc',
  compositeSortCol: 'weighted_score',
  compositeSortDir: 'desc',
  selectedEntryId: null,
  selectedCompositeId: null,
  compositeBackRow: null,
  openDrawer: 'none',
  frontierIds: new Set(),
  turingSceneId: TURING_SCENES[0].id,
  turingDemoEnabled: false,
  turingMatchup: null,
  turingVote: null,
  turingLoading: false,
  turingError: null,
};

const appRoot = document.querySelector<HTMLDivElement>('#app')!;

const WEIGHT_FORMULA_TEXT =
  '加权规则：基础题 T1-T4 (1x) · 系统题 T5/T7/T8 (1.5x) · 硬核题 T9/T10/T11 (3x) · 娱乐向 T6 说人话不计入工程总分';

let refreshSeq = 0;
let turingLoadSeq = 0;

function formatDurationCompact(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) return 'N/A';
  if (seconds >= 3600) {
    const h = Math.floor(seconds / 3600);
    const m = Math.round((seconds % 3600) / 60);
    return m > 0 ? `${h}h ${m}m` : `${h}h`;
  }
  if (seconds >= 60) {
    const m = Math.floor(seconds / 60);
    const s = Math.round(seconds % 60);
    if (s === 60) return `${m + 1}m 0s`;
    return `${m}m ${s}s`;
  }
  return `${seconds.toFixed(1)}s`;
}

function formatCompositeCost(usd: number | null | undefined): string {
  if (usd === null || usd === undefined || !Number.isFinite(usd)) return '未报成本';
  if (usd >= 10) return `$${usd.toFixed(2)}`;
  if (usd >= 1) return `$${usd.toFixed(2)}`;
  if (usd >= 0.01) return `$${usd.toFixed(3)}`;
  return `$${usd.toFixed(4)}`;
}

function formatWeightLabel(weight: number): string {
  return `${weight}x`;
}

function renderFamilyDot(family: ModelFamily): string {
  const meta = MODEL_FAMILY_META[family] ?? MODEL_FAMILY_META.other;
  return `<span class="family-dot" style="background-color:var(${meta.cssVar});" title="${escapeHtml(meta.label)}" aria-hidden="true"></span>`;
}

function renderInlineScoreBar(ratio: number): string {
  const pct = Math.max(0, Math.min(100, Math.round((Number.isFinite(ratio) ? ratio : 0) * 100)));
  return `<span class="inline-bar" aria-hidden="true"><span class="inline-bar-fill" style="width:${pct}%;"></span></span>`;
}

function renderEmblemSvg(): string {
  return `<svg class="brand-emblem" viewBox="0 0 28 28" aria-hidden="true" focusable="false">
    <rect x="1.5" y="1.5" width="25" height="25" rx="4" fill="var(--accent)" />
    <rect x="5" y="5" width="18" height="18" rx="2" fill="none" stroke="var(--on-accent)" stroke-opacity="0.42" stroke-width="1" />
    <path d="M8.5 8v12M19.5 8v12M8.5 14h11" stroke="var(--on-accent)" stroke-width="2.4" stroke-linecap="square" />
    <circle cx="14" cy="14" r="2.2" fill="var(--on-accent)" />
  </svg>`;
}

function renderAuthorChip(entry: LeaderboardEntry, stopRowPropagation = false): string {
  const profile = getAuthorProfile(entry);
  const avatarHtml = profile.avatarUrl
    ? `<img class="author-avatar" src="${escapeHtml(profile.avatarUrl)}" alt="" width="17" height="17" loading="lazy" />`
    : `<span class="author-monogram" aria-hidden="true">${escapeHtml(profile.initials)}</span>`;
  const stopAttr = stopRowPropagation ? ' data-stop-row="1"' : '';
  if (profile.profileUrl) {
    return `<a class="author-inline" href="${escapeHtml(profile.profileUrl)}" target="_blank" rel="noopener noreferrer"${stopAttr} title="查看 GitHub 主页：${escapeHtml(profile.login)}">${avatarHtml}<span>${escapeHtml(profile.login)}</span></a>`;
  }
  return `<span class="author-inline">${avatarHtml}<span>${escapeHtml(profile.login)}</span></span>`;
}

function getEntryTeaCount(entryId: string): number {
  return state.teaCounts[entryId] ?? 0;
}

async function handleOfferEntryTea(entryId: string): Promise<void> {
  if (state.teaBusyKeys.has(entryId)) return;
  state.teaBusyKeys.add(entryId);
  updateTeaButtonsForEntry(entryId);
  try {
    const res = await offerTea(entryId, state.mode);
    state.teaCounts[entryId] = res.count;
    state.teaOfferedKeys.add(entryId);
  } finally {
    state.teaBusyKeys.delete(entryId);
    updateTeaButtonsForEntry(entryId);
  }
}

function updateTeaButtonsForEntry(entryId: string): void {
  const count = getEntryTeaCount(entryId);
  const busy = state.teaBusyKeys.has(entryId);
  const offered = state.teaOfferedKeys.has(entryId);
  document.querySelectorAll<HTMLButtonElement>('button[data-tea-key]').forEach((btn) => {
    if (btn.dataset.teaKey !== entryId) return;
    btn.disabled = busy;
    btn.classList.toggle('is-offered', offered);
    const countEl = btn.querySelector<HTMLElement>('.tea-count');
    if (countEl) countEl.textContent = String(count);
  });
}

function renderShell(): void {
  appRoot.innerHTML = `
    <div class="vhs-scanlines" aria-hidden="true"></div>
    <header class="masthead" id="masthead">
      <div class="masthead-inner">
        <div class="brand-group">
          <a href="#top" class="brand-mark" aria-label="HomoBench 首页">
            ${renderEmblemSvg()}
            <span>HomoBench</span>
          </a>
          <a href="https://homo.land" target="_blank" rel="noopener noreferrer" class="brand-homoland">homo.land ↗</a>
        </div>
        <div class="masthead-actions">
          <div class="theme-toggle" id="theme-toggle" role="group" aria-label="界面主题">
            <button type="button" class="theme-toggle-btn${state.theme === 'tea' ? ' is-active' : ''}"
                    data-theme-btn="tea" aria-pressed="${state.theme === 'tea'}">午后红茶</button>
            <button type="button" class="theme-toggle-btn${state.theme === 'vhs' ? ' is-active' : ''}"
                    data-theme-btn="vhs" aria-pressed="${state.theme === 'vhs'}">夜间红茶</button>
          </div>
          <div class="auth-slot" id="auth-slot"></div>
          <button type="button" class="btn-primary" id="open-submit-btn">提交成绩</button>
        </div>
      </div>
    </header>

    <main class="workspace" id="top">
      <section class="filter-bar" aria-label="榜单筛选">
        <div class="segmented" role="tablist" aria-label="测试赛道" id="track-tabs"></div>
        <div class="filter-controls">
          <select class="control-select" id="harness-select" aria-label="按工具筛选">
            <option value="all">全部工具</option>
          </select>
          <select class="control-select" id="topology-select" aria-label="按协作模式筛选">
            <option value="all">全部模式</option>
          </select>
          <select class="control-select" id="effort-select" aria-label="按推理档位筛选">
            <option value="all">全部推理档位</option>
          </select>
          <select class="control-select" id="tier-select" aria-label="按可信度筛选">
            <option value="all">全部可信度</option>
            <option value="official">官方复核</option>
            <option value="diff-verified">Diff 复测</option>
            <option value="pending">待复核</option>
            <option value="rejected">已拒绝</option>
          </select>
          <input type="search" class="control-search" id="search-input"
                 placeholder="搜索配方、模型或作者..." aria-label="搜索榜单" />
          <label class="pending-toggle" id="pending-toggle-wrap" hidden>
            <input type="checkbox" id="pending-toggle" />
            含待复核提交
          </label>
        </div>
      </section>

      <div class="summary-strip" id="summary-strip"></div>

      <section class="quick-picks-panel" id="quick-picks-section" aria-labelledby="quick-picks-heading" hidden>
        <div class="quick-picks-head">
          <h2 class="quick-picks-title" id="quick-picks-heading">怎么选？10 道工程实战题 3 秒速览</h2>
          <p class="quick-picks-sub">
            覆盖状态机、并发排障、代码审查、KV/Raft 引擎、编译器、SQL 优化与性能调优（不含 T6 说人话）。悬停卡片可联动定位下方图表，点击查看详情。
          </p>
        </div>
        <div class="quick-picks-grid" id="quick-picks-grid"></div>
      </section>

      <section class="panel" id="turing-pk-panel" aria-labelledby="turing-heading" hidden>
        <div class="panel-header">
          <div class="panel-heading-group">
            <h2 class="panel-title" id="turing-heading">T6 匿名盲测 PK</h2>
            <p class="panel-caption">
              下方榜单按确定性规则（事实保留、去八股、玩梗分寸）打分；这里随机抽两条 T6 回答盲评，投票后才揭晓模型与配方。
            </p>
          </div>
          <div class="segmented" role="tablist" aria-label="说人话测试场景" id="turing-scene-tabs"></div>
        </div>
        <div id="turing-stage"></div>
      </section>

      <section class="panel" aria-labelledby="pareto-heading">
        <div class="panel-header">
          <div class="panel-heading-group">
            <h2 class="panel-title" id="pareto-heading">核心对比图：质量 × 速度 × 费用</h2>
            <p class="panel-caption" id="pareto-caption">
              左图看速度，右图看花费，越靠左上角越强。点击任意圆点查看赛道明细与执行链路。
            </p>
          </div>
          <div class="chart-controls">
            <div class="segmented" role="group" aria-label="图表视图切换" id="chartmode-toggle">
              <button type="button" class="segmented-item is-active" data-chartmode="dual">双图总览</button>
              <button type="button" class="segmented-item" data-chartmode="scorecard">三维能力条</button>
              <button type="button" class="segmented-item" data-chartmode="ternary">不可能三角</button>
            </div>
            <div class="segmented" role="group" aria-label="审查指标切换" id="yaxis-toggle" hidden>
              <button type="button" class="segmented-item is-active" data-yaxis="review_composite">综合 F1+召回</button>
              <button type="button" class="segmented-item" data-yaxis="review_f1">Review F1</button>
              <button type="button" class="segmented-item" data-yaxis="pass_rate">判定通过率</button>
            </div>
            <div class="segmented" role="group" aria-label="横轴刻度" id="xscale-toggle">
              <button type="button" class="segmented-item is-active" data-xscale="log">对数轴</button>
              <button type="button" class="segmented-item" data-xscale="linear">线性轴</button>
            </div>
          </div>
        </div>
        <div class="chart-body" id="pareto-container">
          <div class="chart-empty"><p>正在加载榜单数据...</p></div>
        </div>
        <div class="chart-footer" id="pareto-footer">
          <div class="chart-footer-top">
            <div class="legend-stack" id="pareto-legend-row"></div>
            <span class="cost-footnote" id="cost-footnote" hidden></span>
          </div>
          <div class="weight-formula-note" id="weight-formula-note" hidden>${WEIGHT_FORMULA_TEXT}</div>
        </div>
      </section>

      <section class="panel" aria-labelledby="table-heading">
        <div class="panel-header">
          <div class="panel-heading-group">
            <h2 class="panel-title" id="table-heading">综合榜单</h2>
            <p class="panel-caption" id="table-caption">
              点击表头切换排序，点击任意行展开赛道明细与工作流详情。
            </p>
          </div>
          <span class="source-caption tabular" id="table-count"></span>
        </div>
        <div class="table-scroll">
          <table class="leaderboard-table">
            <thead id="table-head"></thead>
            <tbody id="table-body"></tbody>
          </table>
        </div>
      </section>

      <section class="panel partial-coverage-panel" id="partial-coverage-section" aria-labelledby="partial-heading" hidden>
        <div class="panel-header">
          <div class="panel-heading-group">
            <h2 class="panel-title partial-title" id="partial-heading">部分覆盖配方（未跑满 ${CORE_ENGINEERING_TRACKS.length}/${CORE_ENGINEERING_TRACKS.length} 工程赛道，不计入主榜前沿）</h2>
            <p class="panel-caption">
              以下配方尚未完成全部 ${CORE_ENGINEERING_TRACKS.length} 道核心工程题（或含待复核提交），仅作进度参考，不参与上方主榜排序与帕累托计算。
            </p>
          </div>
          <span class="source-caption tabular" id="partial-count"></span>
        </div>
        <div class="table-scroll">
          <table class="leaderboard-table partial-table">
            <thead id="partial-table-head"></thead>
            <tbody id="partial-table-body"></tbody>
          </table>
        </div>
      </section>
    </main>

    <footer class="site-footer">
      <span>HomoBench v0.5.1 · <a href="https://homo.land" target="_blank" rel="noopener noreferrer">homo.land</a> · 零 LLM 确定性判分</span>
      <span id="footer-meta"></span>
    </footer>

    <div class="drawer-backdrop" id="drawer-backdrop"></div>
    <aside class="drawer" id="drawer" role="dialog" aria-modal="true" aria-hidden="true">
      <div class="drawer-header" id="drawer-header"></div>
      <div class="drawer-body" id="drawer-body"></div>
    </aside>
  `;

  window.addEventListener(
    'scroll',
    () => {
      const masthead = document.getElementById('masthead');
      if (masthead) masthead.classList.toggle('is-scrolled', window.scrollY > 8);
    },
    { passive: true },
  );

  document.querySelectorAll<HTMLButtonElement>('#theme-toggle button').forEach((btn) => {
    btn.addEventListener('click', () => {
      const next = btn.dataset.themeBtn === 'vhs' ? 'vhs' : 'tea';
      applyTheme(next);
    });
  });

  document.getElementById('open-submit-btn')!.addEventListener('click', openSubmitDrawer);
  document.getElementById('drawer-backdrop')!.addEventListener('click', closeDrawer);
  document.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape' && state.openDrawer !== 'none') closeDrawer();
  });

  document.getElementById('harness-select')!.addEventListener('change', (ev) => {
    state.harnessFilter = (ev.target as HTMLSelectElement).value;
    renderAll();
  });
  document.getElementById('topology-select')!.addEventListener('change', (ev) => {
    state.topologyFilter = (ev.target as HTMLSelectElement).value;
    renderAll();
  });
  document.getElementById('effort-select')!.addEventListener('change', (ev) => {
    state.effortFilter = (ev.target as HTMLSelectElement).value;
    renderAll();
  });
  document.getElementById('tier-select')!.addEventListener('change', (ev) => {
    state.tierFilter = (ev.target as HTMLSelectElement).value;
    renderAll();
  });
  document.getElementById('search-input')!.addEventListener('input', (ev) => {
    state.searchQuery = (ev.target as HTMLInputElement).value;
    renderAll();
  });
  document.getElementById('pending-toggle')!.addEventListener('change', async (ev) => {
    state.includePending = (ev.target as HTMLInputElement).checked;
    await refreshData();
  });

  document.querySelectorAll<HTMLButtonElement>('#chartmode-toggle button').forEach((btn) => {
    btn.addEventListener('click', () => {
      const mode = btn.dataset.chartmode;
      state.chartViewMode =
        mode === 'scorecard' ? 'scorecard' : mode === 'ternary' ? 'ternary' : 'dual';
      renderAll();
    });
  });

  document.querySelectorAll<HTMLButtonElement>('#xscale-toggle button').forEach((btn) => {
    btn.addEventListener('click', () => {
      state.xScaleMode = btn.dataset.xscale === 'log' ? 'log' : 'linear';
      renderAll();
    });
  });

  document.querySelectorAll<HTMLButtonElement>('#yaxis-toggle button').forEach((btn) => {
    btn.addEventListener('click', () => {
      state.yAxis = btn.dataset.yaxis as YAxisMetric;
      renderAll();
    });
  });

  renderAuthSlot();
  renderTuringSceneTabs();
}

function renderAuthSlot(): void {
  const slot = document.getElementById('auth-slot');
  if (!slot) return;
  const auth = state.auth;
  if (auth.authenticated && auth.user) {
    const avatar = safeExternalUrl(auth.user.avatar_url);
    const profileUrl =
      safeExternalUrl(auth.user.profile_url) ??
      `https://github.com/${encodeURIComponent(auth.user.github_login)}`;
    slot.innerHTML = `
      <span class="auth-user-chip">
        ${avatar ? `<img class="auth-avatar" src="${escapeHtml(avatar)}" alt="" width="22" height="22" />` : ''}
        <a class="auth-login-link" href="${escapeHtml(profileUrl)}" target="_blank" rel="noopener noreferrer">@${escapeHtml(auth.user.github_login)}</a>
        <button type="button" class="auth-logout-btn" id="auth-logout-btn">退出</button>
      </span>
    `;
    document.getElementById('auth-logout-btn')!.addEventListener('click', async () => {
      await logoutAuth();
      state.auth = await fetchAuthMe();
      renderAuthSlot();
    });
    return;
  }

  if (auth.mode === 'api' && auth.oauth_configured) {
    slot.innerHTML = `<a class="auth-link" href="/api/auth/github/login">GitHub 登录</a>`;
    return;
  }

  slot.innerHTML = `<button type="button" class="auth-link" id="auth-static-btn">GitHub 登录</button>`;
  document.getElementById('auth-static-btn')!.addEventListener('click', openSubmitDrawer);
}

function getMergedTracks(): Array<{ id: string; title: string; kind: 'coding' | 'review' | 'turing' }> {
  const byId = new Map<string, { id: string; title: string; kind: 'coding' | 'review' | 'turing' }>();
  for (const t of state.payload?.tracks ?? []) {
    byId.set(t.id, t);
  }
  for (const t of DEFAULT_TRACK_LIST) {
    if (!byId.has(t.id)) {
      byId.set(t.id, t);
    }
  }
  return Array.from(byId.values()).sort(compareTrackOrder);
}

function populateFilterOptions(payload: LeaderboardPayload): void {
  const harnessSet = new Set<string>();
  const topologySet = new Set<string>();
  const effortSet = new Set<string>();
  for (const e of payload.entries) {
    e.harnesses.forEach((h) => harnessSet.add(h));
    topologySet.add(e.topology);
    const effort = getEntryEffort(e);
    if (effort) effortSet.add(effort);
  }

  const harnessSelect = document.getElementById('harness-select') as HTMLSelectElement;
  const prevHarness = state.harnessFilter;
  harnessSelect.innerHTML = [
    '<option value="all">全部工具</option>',
    ...Array.from(harnessSet)
      .sort()
      .map((h) => `<option value="${escapeHtml(h)}">${escapeHtml(h)}</option>`),
  ].join('');
  harnessSelect.value = harnessSet.has(prevHarness) ? prevHarness : 'all';
  state.harnessFilter = harnessSelect.value;

  const topoSelect = document.getElementById('topology-select') as HTMLSelectElement;
  const prevTopo = state.topologyFilter;
  topoSelect.innerHTML = [
    '<option value="all">全部模式</option>',
    ...Array.from(topologySet)
      .sort()
      .map((t) => `<option value="${escapeHtml(t)}">${escapeHtml(formatTopology(t))}</option>`),
  ].join('');
  topoSelect.value = topologySet.has(prevTopo) ? prevTopo : 'all';
  state.topologyFilter = topoSelect.value;

  const effortSelect = document.getElementById('effort-select') as HTMLSelectElement;
  const prevEffort = state.effortFilter;
  const orderedEfforts: string[] = [];
  for (const eff of EFFORT_ORDER) {
    if (effortSet.has(eff)) orderedEfforts.push(eff);
  }
  if (effortSet.has('mixed')) orderedEfforts.push('mixed');
  for (const eff of Array.from(effortSet).sort()) {
    if (!orderedEfforts.includes(eff)) orderedEfforts.push(eff);
  }
  effortSelect.innerHTML = [
    '<option value="all">全部推理档位</option>',
    ...orderedEfforts.map(
      (eff) => `<option value="${escapeHtml(eff)}">${escapeHtml(formatEffortLabel(eff))}</option>`,
    ),
  ].join('');
  effortSelect.value = effortSet.has(prevEffort) ? prevEffort : 'all';
  state.effortFilter = effortSelect.value;
}

function renderTrackTabs(): void {
  const container = document.getElementById('track-tabs')!;
  const tracks = getMergedTracks();
  const items: Array<{ id: string; label: string; kind: 'all' | 'coding' | 'review' | 'turing' }> = [
    { id: 'all', label: '综合总榜', kind: 'all' },
    ...tracks.map((t) => ({ id: t.id, label: shortTrackLabel(t.id), kind: t.kind })),
  ];
  let sepInserted = false;
  container.innerHTML = items
    .map((item) => {
      let prefix = '';
      if (!sepInserted && item.kind === 'turing') {
        sepInserted = true;
        prefix = '<span class="segmented-sep" role="separator" aria-hidden="true"></span>';
      }
      return `${prefix}
      <button type="button" role="tab"
              aria-selected="${state.trackFilter === item.id ? 'true' : 'false'}"
              class="segmented-item${state.trackFilter === item.id ? ' is-active' : ''}"
              data-track="${escapeHtml(item.id)}">${escapeHtml(item.label)}</button>`;
    })
    .join('');

  container.querySelectorAll<HTMLButtonElement>('button').forEach((btn) => {
    btn.addEventListener('click', () => {
      const nextTrack = btn.dataset.track ?? 'all';
      if (nextTrack === state.trackFilter) return;
      state.trackFilter = nextTrack;
      state.xScaleMode = nextTrack === 'all' ? 'log' : 'linear';
      state.compositeBackRow = null;
      if (nextTrack === 'all') {
        state.selectedEntryId = null;
      } else {
        state.selectedCompositeId = null;
      }
      const trackMeta = tracks.find((t) => t.id === nextTrack);
      if (trackMeta?.kind === 'review') {
        state.yAxis = 'review_composite';
        if (state.sortCol === 'cleanliness') {
          state.sortCol = 'pass_rate';
          state.sortDir = 'desc';
        }
      } else {
        state.yAxis = 'pass_rate';
        if (
          state.sortCol === 'review_f1' ||
          (trackMeta?.kind === 'turing' && state.sortCol === 'cleanliness')
        ) {
          state.sortCol = 'pass_rate';
          state.sortDir = 'desc';
        }
      }
      renderAll();
    });
  });
}

function renderQuickPicks(
  fullSuite: CompositeRecipeRow[],
  chartContainer: HTMLElement,
): void {
  const section = document.getElementById('quick-picks-section')!;
  const grid = document.getElementById('quick-picks-grid')!;

  const picks = computeQuickPicks(fullSuite);
  if (picks.length < 2) {
    section.hidden = true;
    grid.innerHTML = '';
    return;
  }

  section.hidden = false;
  grid.innerHTML = picks
    .map((pick) => {
      const row = pick.row;
      const effortText = row.effort ? ` · ${formatEffortLabel(row.effort)}` : '';
      const costText = formatCompositeCost(row.total_estimated_usd);
      return `
        <button type="button" class="quick-pick-card tone-${pick.kind}" data-pick-id="${escapeHtml(row.id)}">
          <div class="qp-head">
            <span class="qp-role">${escapeHtml(pick.badge)}</span>
            <span class="qp-harness">${escapeHtml(row.harnesses.join(' + '))}${escapeHtml(effortText)}</span>
          </div>
          <div class="qp-name-row">
            ${renderFamilyDot(row.family)}
            <span class="qp-name">${escapeHtml(row.recipe_name)}</span>
          </div>
          <div class="qp-metrics tabular">
            <span class="qp-score">${formatPct(row.weighted_score, 1)}</span>
            <span class="qp-sep">·</span>
            <span>${escapeHtml(formatDurationCompact(row.total_wall_seconds))}</span>
            <span class="qp-sep">·</span>
            <span class="${row.total_estimated_usd === null ? 'cell-muted' : ''}">${escapeHtml(costText)}</span>
          </div>
          <div class="qp-reason">${escapeHtml(pick.reason)}</div>
        </button>`;
    })
    .join('');

  const byId = new Map(picks.map((p) => [p.row.id, p.row]));
  grid.querySelectorAll<HTMLButtonElement>('button[data-pick-id]').forEach((btn) => {
    const id = btn.dataset.pickId ?? '';
    const row = byId.get(id);
    if (!row) return;
    btn.addEventListener('pointerenter', () => highlightChartDatum(chartContainer, id));
    btn.addEventListener('pointerleave', () => highlightChartDatum(chartContainer, null));
    btn.addEventListener('focus', () => highlightChartDatum(chartContainer, id));
    btn.addEventListener('blur', () => highlightChartDatum(chartContainer, null));
    btn.addEventListener('click', () => openCompositeDrawer(row));
  });
}

function getFilteredEntries(): LeaderboardEntry[] {
  const entries = state.payload?.entries ?? [];
  const q = state.searchQuery.trim().toLowerCase();

  return entries.filter((entry) => {
    const effort = getEntryEffort(entry);
    if (state.trackFilter !== 'all' && entry.track_id !== state.trackFilter) return false;
    if (state.harnessFilter !== 'all' && !entry.harnesses.includes(state.harnessFilter)) return false;
    if (state.topologyFilter !== 'all' && entry.topology !== state.topologyFilter) return false;
    if (state.effortFilter !== 'all' && effort !== state.effortFilter) return false;
    if (state.tierFilter !== 'all' && entry.trust_tier !== state.tierFilter) return false;
    if (q) {
      const nodeEfforts = Object.values(entry.recipe?.nodes ?? {})
        .map((n) => n?.effort ?? '')
        .filter(Boolean);
      const callEfforts = (entry.calls ?? []).map((c) => c.effort ?? '').filter(Boolean);
      const haystack = [
        entry.recipe_name,
        entry.recipe_id,
        entry.author,
        entry.author_github_login ?? '',
        entry.topology,
        formatTopology(entry.topology),
        entry.track_id,
        entry.harnesses.join(' '),
        entry.models.join(' '),
        effort ?? '',
        formatEffortLabel(effort),
        nodeEfforts.join(' '),
        callEfforts.join(' '),
      ]
        .join(' ')
        .toLowerCase();
      if (!haystack.includes(q)) return false;
    }
    return true;
  });
}

function getSortValue(entry: LeaderboardEntry, col: SortColumn): string | number | null {
  switch (col) {
    case 'recipe_name':
      return entry.recipe_name.toLowerCase();
    case 'topology':
      return entry.topology;
    case 'harnesses':
      return entry.harnesses.join('+');
    case 'pass_rate':
      if (entry.track_kind === 'review') {
        return getReviewCompositeScore(entry.score) ?? entry.score.pass_rate;
      }
      return entry.score.pass_rate;
    case 'wall_seconds':
      return entry.score.wall_seconds;
    case 'shared_gemini_usd_eq':
      return entry.score.shared_gemini_usd_eq;
    case 'estimated_total_usd':
      return entry.score.estimated_total_usd;
    case 'cleanliness':
      return entry.score.cleanliness;
    case 'review_f1':
      return entry.score.review_f1;
    case 'trust_tier':
      return TRUST_ORDER[entry.trust_tier] ?? 9;
    case 'tea':
      return getEntryTeaCount(entry.entry_id);
    case 'rank':
    default:
      return entry.track_kind === 'review'
        ? (getReviewCompositeScore(entry.score) ?? entry.score.pass_rate)
        : entry.score.pass_rate;
  }
}

function sortEntries(entries: LeaderboardEntry[]): LeaderboardEntry[] {
  const dir = state.sortDir === 'asc' ? 1 : -1;
  return [...entries].sort((a, b) => {
    const va = getSortValue(a, state.sortCol);
    const vb = getSortValue(b, state.sortCol);
    if (va === null && vb === null) return a.score.wall_seconds - b.score.wall_seconds;
    if (va === null) return 1;
    if (vb === null) return -1;
    if (typeof va === 'string' && typeof vb === 'string') {
      const cmp = va.localeCompare(vb);
      if (cmp !== 0) return cmp * dir;
    } else {
      const cmp = (va as number) - (vb as number);
      if (Math.abs(cmp) > 1e-9) return cmp * dir;
    }
    if (Math.abs(b.score.pass_rate - a.score.pass_rate) > 1e-9) {
      return b.score.pass_rate - a.score.pass_rate;
    }
    return a.score.wall_seconds - b.score.wall_seconds;
  });
}

function computeLowestCostByTrack(entries: LeaderboardEntry[]): Map<string, number> {
  const map = new Map<string, number>();
  for (const e of entries) {
    if (e.score.pass_rate < 0.9 || e.score.estimated_total_usd === null) continue;
    const prev = map.get(e.track_id);
    if (prev === undefined || e.score.estimated_total_usd < prev) {
      map.set(e.track_id, e.score.estimated_total_usd);
    }
  }
  return map;
}

function hasActiveFilters(): boolean {
  return (
    state.trackFilter !== 'all' ||
    state.harnessFilter !== 'all' ||
    state.topologyFilter !== 'all' ||
    state.effortFilter !== 'all' ||
    state.tierFilter !== 'all' ||
    state.searchQuery.trim() !== ''
  );
}

function renderTable(entries: LeaderboardEntry[], trackKind: 'coding' | 'review' | 'turing'): void {
  const thead = document.getElementById('table-head')!;
  const tbody = document.getElementById('table-body')!;
  const countEl = document.getElementById('table-count')!;

  countEl.textContent = `共 ${entries.length} 条记录`;

  const columns: Array<{ key: SortColumn; label: string; align?: 'right' }> = [
    { key: 'rank', label: '排名' },
    { key: 'recipe_name', label: '配方与作者' },
    { key: 'topology', label: '模式' },
    { key: 'harnesses', label: '工具与模型' },
    {
      key: 'pass_rate',
      label: trackKind === 'review' ? '审查综合分' : trackKind === 'turing' ? '拟人分' : '通过率',
      align: 'right',
    },
  ];
  if (trackKind === 'review') {
    columns.push({ key: 'review_f1', label: 'F1 / 召回', align: 'right' });
  }
  columns.push(
    { key: 'wall_seconds', label: '耗时', align: 'right' },
    { key: 'estimated_total_usd', label: '预估费用', align: 'right' },
  );
  if (trackKind === 'coding') {
    columns.push({ key: 'cleanliness', label: '代码整洁度', align: 'right' });
  }
  columns.push(
    { key: 'trust_tier', label: '可信度' },
    { key: 'tea', label: '奉茶', align: 'right' },
  );

  thead.innerHTML = `<tr>${columns
    .map((col) => {
      const isActive = state.sortCol === col.key;
      const ariaSort = isActive ? (state.sortDir === 'asc' ? 'ascending' : 'descending') : 'none';
      const arrow = isActive ? (state.sortDir === 'asc' ? '&#9650;' : '&#9660;') : '&#9662;';
      return `<th class="${col.align === 'right' ? 'align-right' : ''}" aria-sort="${ariaSort}">
        <button type="button" class="sort-btn${isActive ? ' is-active' : ''}" data-sort="${col.key}">
          ${escapeHtml(col.label)}<span class="sort-arrow" aria-hidden="true">${arrow}</span>
        </button>
      </th>`;
    })
    .join('')}</tr>`;

  thead.querySelectorAll<HTMLButtonElement>('button[data-sort]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const col = btn.dataset.sort as SortColumn;
      if (state.sortCol === col) {
        state.sortDir = state.sortDir === 'desc' ? 'asc' : 'desc';
      } else {
        state.sortCol = col;
        state.sortDir =
          col === 'wall_seconds' ||
          col === 'shared_gemini_usd_eq' ||
          col === 'estimated_total_usd' ||
          col === 'recipe_name' ||
          col === 'topology' ||
          col === 'harnesses' ||
          col === 'trust_tier'
            ? 'asc'
            : 'desc';
      }
      renderAll();
    });
  });

  if (entries.length === 0) {
    tbody.innerHTML = `<tr><td colspan="${columns.length}" class="table-empty">当前筛选条件下暂无匹配记录。</td></tr>`;
    return;
  }

  const lowestCostByTrack = computeLowestCostByTrack(state.payload?.entries ?? entries);
  tbody.innerHTML = entries
    .map((entry, idx) => {
      const isSelected = state.selectedEntryId === entry.entry_id;
      const isFrontier = state.frontierIds.has(entry.entry_id);
      const timedOut = isTimedOut(entry);
      const engTitle = computeEngineeringTitle(entry, isFrontier, lowestCostByTrack);
      const countMeta =
        entry.submission_count > 1 ? `<span>· ${entry.submission_count} 次提交</span>` : '';
      const failMeta =
        entry.failed_calls > 0
          ? `<span class="cell-fail">· ${entry.failed_calls} 次调用失败</span>`
          : '';
      const engTitleHtml = engTitle
        ? `<span class="eng-title tone-${engTitle.tone}">· ${escapeHtml(engTitle.label)}</span>`
        : '';
      const effort = getEntryEffort(entry);
      const effortHtml = effort
        ? `<span class="model-cell-effort"> · ${escapeHtml(formatEffortLabel(effort))}</span>`
        : '';
      const reviewScore =
        trackKind === 'review'
          ? (getReviewCompositeScore(entry.score) ?? entry.score.pass_rate)
          : entry.score.pass_rate;
      const mainScoreText =
        trackKind === 'review' ? formatPct(reviewScore, 1) : formatPassDisplay(entry);
      const reviewCell =
        entry.score.review_f1 !== null
          ? `${formatPct(entry.score.review_f1)} / ${formatPct(entry.score.finding_recall)}`
          : 'N/A';
      const costText =
        entry.score.estimated_total_usd !== null
          ? formatCompositeCost(entry.score.estimated_total_usd)
          : '未报成本';
      const readableModels = formatReadableModelSummary(entry.models);

      return `<tr class="${isSelected ? 'is-selected' : ''}" data-entry-id="${escapeHtml(entry.entry_id)}" tabindex="0">
        <td class="rank-cell">
          <span>${idx + 1}</span>
          ${isFrontier ? '<span class="rank-frontier-tag" title="帕累托最优">前沿</span>' : ''}
        </td>
        <td>
          <span class="recipe-cell-name">${escapeHtml(entry.recipe_name)}</span>
          <span class="recipe-cell-meta">${renderAuthorChip(entry, true)}${engTitleHtml}${countMeta}${failMeta}</span>
        </td>
        <td>${escapeHtml(formatTopology(entry.topology))}</td>
        <td>
          <span class="model-cell-harness">${escapeHtml(entry.harnesses.join(' + '))}${effortHtml}</span>
          <span class="model-cell-names" title="${escapeHtml(entry.models.join(', '))}">${escapeHtml(readableModels)}</span>
        </td>
        <td class="align-right">
          <span class="pass-cell-main">${escapeHtml(mainScoreText)}</span>
          ${renderInlineScoreBar(reviewScore)}
          ${timedOut ? '<span class="pass-timeout-note">(超时部分分)</span>' : ''}
        </td>
        ${
          trackKind === 'review'
            ? `<td class="align-right${entry.score.review_f1 === null ? ' cell-muted' : ''}">${reviewCell}</td>`
            : ''
        }
        <td class="align-right">${escapeHtml(formatDurationCompact(entry.score.wall_seconds))}</td>
        <td class="align-right${entry.score.estimated_total_usd === null ? ' cell-muted' : ''}">${escapeHtml(costText)}</td>
        ${
          trackKind === 'coding'
            ? `<td class="align-right${entry.score.cleanliness === null ? ' cell-muted' : ''}">${formatPct(entry.score.cleanliness)}</td>`
            : ''
        }
        <td><span class="trust-pill tier-${escapeHtml(entry.trust_tier)}">${escapeHtml(trustLabel(entry.trust_tier))}</span></td>
        <td class="align-right tea-cell">
          <button type="button" class="row-tea-btn${state.teaOfferedKeys.has(entry.entry_id) ? ' is-offered' : ''}"
                  data-tea-key="${escapeHtml(entry.entry_id)}"
                  ${state.teaBusyKeys.has(entry.entry_id) ? 'disabled' : ''}
                  title="给这条记录奉一杯红茶">
            <span aria-hidden="true">☕</span>
            <span class="tea-count tabular">${getEntryTeaCount(entry.entry_id)}</span>
          </button>
        </td>
      </tr>`;
    })
    .join('');

  tbody.querySelectorAll<HTMLAnchorElement>('a[data-stop-row]').forEach((link) => {
    link.addEventListener('click', (ev) => ev.stopPropagation());
  });

  tbody.querySelectorAll<HTMLButtonElement>('button[data-tea-key]').forEach((btn) => {
    btn.addEventListener('click', (ev) => {
      ev.stopPropagation();
      const key = btn.dataset.teaKey;
      if (key) void handleOfferEntryTea(key);
    });
  });

  const byId = new Map(entries.map((e) => [e.entry_id, e]));
  tbody.querySelectorAll<HTMLTableRowElement>('tr[data-entry-id]').forEach((row) => {
    const entry = byId.get(row.dataset.entryId ?? '');
    if (!entry) return;
    row.addEventListener('click', () => openRecipeDrawer(entry));
    row.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter' || ev.key === ' ') {
        ev.preventDefault();
        openRecipeDrawer(entry);
      }
    });
  });
}

function getCompositeGroups(): { fullSuite: CompositeRecipeRow[]; partial: CompositeRecipeRow[] } {
  const entries = state.payload?.entries ?? [];
  const preFiltered = entries.filter((entry) => {
    if (entry.trust_tier === 'rejected') return false;
    if (!state.includePending && entry.trust_tier === 'pending') return false;
    if (state.tierFilter !== 'all' && entry.trust_tier !== state.tierFilter) return false;
    return true;
  });

  const aggregated = aggregateCompositeRecipes(preFiltered, {
    includePending: state.includePending,
  });

  const q = state.searchQuery.trim().toLowerCase();
  const matchesPostFilter = (row: CompositeRecipeRow): boolean => {
    if (state.harnessFilter !== 'all' && !row.harnesses.includes(state.harnessFilter)) return false;
    if (state.topologyFilter !== 'all' && row.topology !== state.topologyFilter) return false;
    if (state.effortFilter !== 'all' && row.effort !== state.effortFilter) return false;
    if (q) {
      const effortText = `${row.effort ?? ''} ${formatEffortLabel(row.effort)} ${formatTopology(String(row.topology))}`.toLowerCase();
      if (!row.search_haystack.includes(q) && !effortText.includes(q)) return false;
    }
    return true;
  };

  return {
    fullSuite: aggregated.fullSuite.filter(matchesPostFilter),
    partial: aggregated.partial.filter(matchesPostFilter),
  };
}

function getCompositeSortValue(row: CompositeRecipeRow, col: SortColumn): string | number | null {
  switch (col) {
    case 'recipe_name':
      return row.recipe_name.toLowerCase();
    case 'topology':
      return String(row.topology);
    case 'harnesses':
      return row.harnesses.join('+');
    case 'weighted_score':
    case 'pass_rate':
    case 'rank':
      return row.weighted_score;
    case 'wall_seconds':
      return row.total_wall_seconds;
    case 'estimated_total_usd':
      return row.total_estimated_usd;
    case 'cleanliness':
      return row.mean_cleanliness;
    case 'covered_count':
      return row.covered_count;
    default:
      return row.weighted_score;
  }
}

function sortCompositeRows(rows: CompositeRecipeRow[]): CompositeRecipeRow[] {
  const dir = state.compositeSortDir === 'asc' ? 1 : -1;
  return [...rows].sort((a, b) => {
    const va = getCompositeSortValue(a, state.compositeSortCol);
    const vb = getCompositeSortValue(b, state.compositeSortCol);
    if (va === null && vb === null) return a.total_wall_seconds - b.total_wall_seconds;
    if (va === null) return 1;
    if (vb === null) return -1;
    if (typeof va === 'string' && typeof vb === 'string') {
      const cmp = va.localeCompare(vb);
      if (cmp !== 0) return cmp * dir;
    } else {
      const cmp = (va as number) - (vb as number);
      if (Math.abs(cmp) > 1e-9) return cmp * dir;
    }
    if (Math.abs(b.weighted_score - a.weighted_score) > 1e-9) {
      return b.weighted_score - a.weighted_score;
    }
    if (Math.abs(a.total_wall_seconds - b.total_wall_seconds) > 1e-9) {
      return a.total_wall_seconds - b.total_wall_seconds;
    }
    return a.id.localeCompare(b.id);
  });
}

function renderCompositeRowHtml(
  row: CompositeRecipeRow,
  idx: number,
  isPartial: boolean,
): string {
  const isSelected = state.selectedCompositeId === row.id;
  const isFrontier = !isPartial && state.frontierIds.has(row.id);
  const effortHtml = row.effort
    ? `<span class="model-cell-effort"> · ${escapeHtml(formatEffortLabel(row.effort))}</span>`
    : '';
  const familyMeta = MODEL_FAMILY_META[row.family] ?? MODEL_FAMILY_META.other;
  const trustPill =
    row.min_trust_tier === 'pending'
      ? ` · <span class="trust-pill tier-pending">${escapeHtml(trustLabel('pending'))}</span>`
      : '';
  const timeoutTag = row.any_timed_out
    ? '<span class="pass-timeout-note">(含超时部分分)</span>'
    : '';
  const costText = formatCompositeCost(row.total_estimated_usd);
  const costClass = row.total_estimated_usd === null ? ' cell-muted' : '';
  const coverageClass = row.is_full_suite ? 'is-full' : 'is-partial';
  const failMeta =
    row.failed_calls_total > 0
      ? `<span class="cell-fail">· ${row.failed_calls_total} 次失败</span>`
      : '';
  const authorsText = row.authors.length > 0 ? row.authors.join(', ') : '';
  const readableModels = formatReadableModelSummary(row.models);

  return `<tr class="${isSelected ? 'is-selected' : ''}" data-composite-id="${escapeHtml(row.id)}" tabindex="0">
    <td class="rank-cell">
      <span>${idx + 1}</span>
      ${isFrontier ? '<span class="rank-frontier-tag" title="帕累托最优">前沿</span>' : ''}
    </td>
    <td>
      <span class="recipe-name-row">${renderFamilyDot(row.family)}<span class="recipe-cell-name">${escapeHtml(row.recipe_name)}</span></span>
      <span class="recipe-cell-meta">
        <span>${escapeHtml(familyMeta.label)}</span>
        ${row.effort ? `<span>· ${escapeHtml(formatEffortLabel(row.effort))}</span>` : ''}
        ${authorsText ? `<span>· ${escapeHtml(authorsText)}</span>` : ''}
        ${failMeta}
        ${trustPill}
      </span>
    </td>
    <td>${escapeHtml(formatTopology(String(row.topology)))}</td>
    <td>
      <span class="model-cell-harness">${escapeHtml(row.harnesses.join(' + '))}${effortHtml}</span>
      <span class="model-cell-names" title="${escapeHtml(row.models.join(', '))}">${escapeHtml(readableModels)}</span>
    </td>
    <td class="align-right">
      <span class="pass-cell-main">${formatPct(row.weighted_score, 1)}</span>
      ${renderInlineScoreBar(row.weighted_score)}
      <span class="pass-subline">均分 ${formatPct(row.unweighted_score, 1)}</span>
      ${timeoutTag}
    </td>
    <td class="align-right">${escapeHtml(formatDurationCompact(row.total_wall_seconds))}</td>
    <td class="align-right${costClass}">${escapeHtml(costText)}</td>
    <td class="align-right${row.mean_cleanliness === null ? ' cell-muted' : ''}">${formatPct(row.mean_cleanliness)}</td>
    <td class="align-right"><span class="coverage-pill ${coverageClass}">${row.covered_count}/${row.core_total}</span></td>
    <td class="align-right action-cell">
      <button type="button" class="btn-ghost row-detail-btn" data-open-composite="${escapeHtml(row.id)}">明细</button>
    </td>
  </tr>`;
}

function bindCompositeRowEvents(tbody: HTMLElement, rows: CompositeRecipeRow[]): void {
  const byId = new Map(rows.map((r) => [r.id, r]));
  tbody.querySelectorAll<HTMLButtonElement>('button[data-open-composite]').forEach((btn) => {
    btn.addEventListener('click', (ev) => {
      ev.stopPropagation();
      const row = byId.get(btn.dataset.openComposite ?? '');
      if (row) openCompositeDrawer(row);
    });
  });
  tbody.querySelectorAll<HTMLTableRowElement>('tr[data-composite-id]').forEach((tr) => {
    const row = byId.get(tr.dataset.compositeId ?? '');
    if (!row) return;
    tr.addEventListener('click', () => openCompositeDrawer(row));
    tr.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter' || ev.key === ' ') {
        ev.preventDefault();
        openCompositeDrawer(row);
      }
    });
  });
}

function renderCompositeTables(fullSuite: CompositeRecipeRow[], partial: CompositeRecipeRow[]): void {
  const thead = document.getElementById('table-head')!;
  const tbody = document.getElementById('table-body')!;
  const countEl = document.getElementById('table-count')!;
  const partialSection = document.getElementById('partial-coverage-section')!;
  const partialHead = document.getElementById('partial-table-head')!;
  const partialBody = document.getElementById('partial-table-body')!;
  const partialCount = document.getElementById('partial-count')!;

  const coreTotal = fullSuite[0]?.core_total ?? partial[0]?.core_total ?? CORE_ENGINEERING_TRACKS.length;
  countEl.textContent = `${fullSuite.length} 个满覆盖配方 (${coreTotal}/${coreTotal})`;

  const columns: Array<{ key: SortColumn | null; label: string; align?: 'right' }> = [
    { key: 'rank', label: '排名' },
    { key: 'recipe_name', label: '配方与系列' },
    { key: 'topology', label: '模式' },
    { key: 'harnesses', label: '工具与模型' },
    { key: 'weighted_score', label: '加权综合分', align: 'right' },
    { key: 'wall_seconds', label: '10 题总耗时', align: 'right' },
    { key: 'estimated_total_usd', label: '10 题总费用', align: 'right' },
    { key: 'cleanliness', label: '代码整洁度', align: 'right' },
    { key: 'covered_count', label: '赛道覆盖', align: 'right' },
    { key: null, label: '详情', align: 'right' },
  ];

  thead.innerHTML = `<tr>${columns
    .map((col) => {
      if (!col.key) {
        return `<th class="${col.align === 'right' ? 'align-right' : ''}"><span class="th-static">${escapeHtml(col.label)}</span></th>`;
      }
      const isActive = state.compositeSortCol === col.key;
      const ariaSort = isActive ? (state.compositeSortDir === 'asc' ? 'ascending' : 'descending') : 'none';
      const arrow = isActive ? (state.compositeSortDir === 'asc' ? '&#9650;' : '&#9660;') : '&#9662;';
      return `<th class="${col.align === 'right' ? 'align-right' : ''}" aria-sort="${ariaSort}">
        <button type="button" class="sort-btn${isActive ? ' is-active' : ''}" data-composite-sort="${col.key}">
          ${escapeHtml(col.label)}<span class="sort-arrow" aria-hidden="true">${arrow}</span>
        </button>
      </th>`;
    })
    .join('')}</tr>`;

  thead.querySelectorAll<HTMLButtonElement>('button[data-composite-sort]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const col = btn.dataset.compositeSort as SortColumn;
      if (state.compositeSortCol === col) {
        state.compositeSortDir = state.compositeSortDir === 'desc' ? 'asc' : 'desc';
      } else {
        state.compositeSortCol = col;
        state.compositeSortDir =
          col === 'wall_seconds' ||
          col === 'estimated_total_usd' ||
          col === 'recipe_name' ||
          col === 'topology' ||
          col === 'harnesses'
            ? 'asc'
            : 'desc';
      }
      renderAll();
    });
  });

  if (fullSuite.length === 0) {
    const emptyMsg =
      partial.length > 0
        ? `当前筛选下暂无跑满 ${coreTotal}/${coreTotal} 核心工程赛道的配方。请在下方查看部分覆盖配方，或切换单赛道。`
        : '当前筛选条件下没有匹配的工程配方。';
    tbody.innerHTML = `<tr><td colspan="${columns.length}" class="table-empty">${escapeHtml(emptyMsg)}</td></tr>`;
  } else {
    tbody.innerHTML = fullSuite
      .map((row, idx) => renderCompositeRowHtml(row, idx, false))
      .join('');
    bindCompositeRowEvents(tbody, fullSuite);
  }

  if (partial.length === 0) {
    partialSection.hidden = true;
    partialHead.innerHTML = '';
    partialBody.innerHTML = '';
    return;
  }

  partialSection.hidden = false;
  partialCount.textContent = `${partial.length} 个部分覆盖配方`;
  partialHead.innerHTML = `<tr>
    <th><span class="th-static">排名</span></th>
    <th><span class="th-static">配方与系列</span></th>
    <th><span class="th-static">模式</span></th>
    <th><span class="th-static">工具与模型</span></th>
    <th class="align-right"><span class="th-static">已测加权分</span></th>
    <th class="align-right"><span class="th-static">累计耗时</span></th>
    <th class="align-right"><span class="th-static">累计费用</span></th>
    <th class="align-right"><span class="th-static">整洁度</span></th>
    <th class="align-right"><span class="th-static">覆盖</span></th>
    <th class="align-right"><span class="th-static">详情</span></th>
  </tr>`;
  partialBody.innerHTML = partial
    .map((row, idx) => renderCompositeRowHtml(row, idx, true))
    .join('');
  bindCompositeRowEvents(partialBody, partial);
}

function renderChartFooter(
  data: readonly ChartDatum[],
  chartResult: ChartRenderResult,
  isComposite: boolean,
): void {
  const legendWrap = document.getElementById('pareto-legend-row');
  const weightNote = document.getElementById('weight-formula-note');
  const footnote = document.getElementById('cost-footnote')!;
  if (!legendWrap || !weightNote) return;

  const visibleFamilies: ModelFamily[] = [];
  const seen = new Set<ModelFamily>();
  for (const d of data) {
    if (!seen.has(d.family)) {
      seen.add(d.family);
      visibleFamilies.push(d.family);
    }
  }

  const familySwatches = visibleFamilies
    .map((fam) => {
      const meta = MODEL_FAMILY_META[fam] ?? MODEL_FAMILY_META.other;
      return `<span class="legend-item"><span class="legend-family-swatch" style="background-color:var(${meta.cssVar});"></span>${escapeHtml(meta.label)}</span>`;
    })
    .join('');

  const cues: string[] = [];
  if (state.chartViewMode === 'dual') {
    cues.push(
      '<span class="legend-item"><span class="legend-dot is-frontier" aria-hidden="true"></span>帕累托最优（不可被全面超越）</span>',
    );
    cues.push('<span class="legend-item"><span class="legend-dash" aria-hidden="true"></span>前沿连线</span>');
    if (chartResult.unpricedCount > 0) {
      cues.push(
        '<span class="legend-item"><span class="legend-unpriced-ring" aria-hidden="true"></span>订阅制/未报成本</span>',
      );
    }
    if (chartResult.effortFamilyCount > 0) {
      cues.push(
        '<span class="legend-item"><span class="legend-effort-line" aria-hidden="true"></span>同模型档位连线（悬停点位查看）</span>',
      );
    }
    if (chartResult.timedOutCount > 0) {
      cues.push(
        '<span class="legend-item"><span class="legend-timeout-pip" aria-hidden="true"></span>含超时部分分</span>',
      );
    }
  } else if (state.chartViewMode === 'scorecard') {
    cues.push(
      '<span class="legend-item"><span class="legend-dot is-3d-frontier" aria-hidden="true"></span>3D 前沿最优（质量、速度、费用三维均不被超越）</span>',
    );
    if (chartResult.unpricedCount > 0) {
      cues.push(
        '<span class="legend-item"><span class="legend-unpriced-ring" aria-hidden="true"></span>订阅制/未报成本（绝不按 $0 折算）</span>',
      );
    }
  } else {
    cues.push(
      '<span class="legend-item"><span class="legend-dot is-3d-frontier" aria-hidden="true"></span>3D 帕累托最优</span>',
    );
    cues.push(
      '<span class="legend-item"><span class="legend-size-sample" aria-hidden="true"></span>圆点大小 = 三维均衡强度</span>',
    );
    if (chartResult.unpricedCount > 0) {
      cues.push(
        '<span class="legend-item"><span class="legend-unpriced-ring" aria-hidden="true"></span>订阅制/未报成本（左侧轨）</span>',
      );
    }
    if (chartResult.effortFamilyCount > 0) {
      cues.push(
        '<span class="legend-item"><span class="legend-effort-line" aria-hidden="true"></span>档位变化箭头</span>',
      );
    }
  }

  legendWrap.innerHTML = `
    ${familySwatches ? `<div class="legend-row"><span class="legend-group-label">模型系列</span>${familySwatches}</div>` : ''}
    <div class="legend-row"><span class="legend-group-label">图例说明</span>${cues.join('')}</div>
  `;

  weightNote.hidden = !isComposite;
  weightNote.textContent = WEIGHT_FORMULA_TEXT;

  const notes: string[] = [];
  if (chartResult.timedOutCount > 0) {
    notes.push(`${chartResult.timedOutCount} 个配方含超时部分分（保留实测通过数）。`);
  }
  if (
    state.chartViewMode === 'dual' &&
    state.xScaleMode === 'log' &&
    !chartResult.usedLogScale &&
    chartResult.plottedCount > 0
  ) {
    notes.push('当前数据不含正值横轴，已自动回退线性刻度。');
  }
  if (notes.length > 0) {
    footnote.hidden = false;
    footnote.textContent = notes.join(' ');
  } else {
    footnote.hidden = true;
    footnote.textContent = '';
  }
}

function renderAll(): void {
  if (!state.payload) return;

  renderTrackTabs();
  document.getElementById('pending-toggle-wrap')!.hidden = state.mode !== 'api';

  const footerMeta = document.getElementById('footer-meta')!;
  const sourceText =
    state.mode === 'api' || state.payload.source === 'hybrid' ? '实时混合接口' : '静态快照';
  footerMeta.textContent = `${sourceText} · 更新于 ${formatTimestamp(state.payload.generated_at)}`;

  const isAllBench = state.trackFilter === 'all';
  const tracks = getMergedTracks();
  const activeTrack = tracks.find((t) => t.id === state.trackFilter);
  const isDual = state.chartViewMode === 'dual';
  const isScorecard = state.chartViewMode === 'scorecard';

  document.getElementById('yaxis-toggle')!.hidden = isAllBench || activeTrack?.kind !== 'review';
  document.getElementById('xscale-toggle')!.hidden = !isDual;

  const isTuringTrack = state.trackFilter === 't6_homo_turing' || activeTrack?.kind === 'turing';
  const turingPanel = document.getElementById('turing-pk-panel')!;
  turingPanel.hidden = !isTuringTrack;
  if (isTuringTrack) {
    if (!state.turingMatchup && !state.turingLoading) {
      void loadTuringRound();
    } else {
      renderTuringStage();
    }
  }

  document.querySelectorAll<HTMLButtonElement>('#chartmode-toggle button').forEach((btn) => {
    btn.classList.toggle('is-active', btn.dataset.chartmode === state.chartViewMode);
  });
  document.querySelectorAll<HTMLButtonElement>('#xscale-toggle button').forEach((btn) => {
    btn.classList.toggle('is-active', btn.dataset.xscale === state.xScaleMode);
  });
  document.querySelectorAll<HTMLButtonElement>('#yaxis-toggle button').forEach((btn) => {
    btn.classList.toggle('is-active', btn.dataset.yaxis === state.yAxis);
  });

  const chartContainer = document.getElementById('pareto-container')!;
  const paretoHeading = document.getElementById('pareto-heading')!;
  const paretoCaption = document.getElementById('pareto-caption')!;
  const tableHeading = document.getElementById('table-heading')!;
  const tableCaption = document.getElementById('table-caption')!;
  const summaryEl = document.getElementById('summary-strip')!;

  if (isAllBench) {
    const { fullSuite, partial } = getCompositeGroups();
    const chartData = fullSuite.map(compositeRowToChartDatum);
    const byCompositeId = new Map(fullSuite.map((row) => [row.id, row]));
    const coreTotal = fullSuite[0]?.core_total ?? partial[0]?.core_total ?? CORE_ENGINEERING_TRACKS.length;
    const emptyMessage =
      fullSuite.length === 0
        ? partial.length > 0
          ? `当前筛选下暂无跑满 ${coreTotal}/${coreTotal} 核心工程赛道的配方。请在下方查看部分覆盖配方，或切换上方单赛道。`
          : '当前筛选条件下没有匹配的工程配方。'
        : undefined;

    const onSelectCompositeDatum = (datum: ChartDatum): void => {
      const row = byCompositeId.get(datum.id);
      if (row) openCompositeDrawer(row);
    };

    const chartResult: ChartRenderResult = isScorecard
      ? renderScorecardMatrix(
          chartContainer,
          chartData,
          {
            yLabel: '加权综合分',
            isComposite: true,
            selectedId: state.selectedCompositeId,
            sortBy: state.scorecardSort,
            onSortChange: (next) => {
              state.scorecardSort = next;
              renderAll();
            },
            emptyMessage,
          },
          onSelectCompositeDatum,
        )
      : state.chartViewMode === 'ternary'
        ? renderTernaryChart(
            chartContainer,
            chartData,
            {
              yLabel: '加权综合分',
              selectedId: state.selectedCompositeId,
              showEffortLadders: true,
              emptyMessage,
            },
            onSelectCompositeDatum,
          )
        : renderDualParetoCharts(
            chartContainer,
            chartData,
            {
              xScale: state.xScaleMode,
              yLabel: '加权综合分',
              isComposite: true,
              selectedId: state.selectedCompositeId,
              showEffortLadders: true,
              emptyMessage,
            },
            onSelectCompositeDatum,
          );

    state.frontierIds = chartResult.frontierIds ?? new Set();
    renderQuickPicks(fullSuite, chartContainer);

    if (isDual) {
      paretoHeading.textContent = '综合总览双图：质量 × 速度 ｜ 质量 × 费用';
      paretoCaption.textContent = `仅统计跑满 ${coreTotal}/${coreTotal} 核心工程赛道的配方。两图共享纵轴高度，悬停任意点可跨图联动高亮，点击查看赛道明细。`;
    } else if (isScorecard) {
      paretoHeading.textContent = '三维能力条（质量 × 速度 × 省钱）';
      paretoCaption.textContent = `一行看清每个满覆盖配方在质量、速度与成本上的取舍；点击任意一行展开 10 赛道明细。`;
    } else {
      paretoHeading.textContent = '不可能三角（质量 × 速度 × 省钱）';
      paretoCaption.textContent = `三角形内展示有完整报价的配方，左侧参考轨展示订阅制/未报成本配方；越靠某顶点代表该维度越突出。`;
    }

    renderChartFooter(chartData, chartResult, true);

    tableHeading.textContent = '工程综合总榜';
    tableCaption.textContent = `按 ${coreTotal} 道核心工程题加权聚合（不含 T6 说人话）。点击表头排序，点击任意行展开赛道明细。`;

    const frontierLabel =
      chartResult.frontierDimension === '3d' ? '3D 前沿最优' : '帕累托前沿最优';
    summaryEl.innerHTML = `
      <span class="tabular">
        <strong>${fullSuite.length}</strong> 个满覆盖配方 (${coreTotal}/${coreTotal}) ·
        <strong>${partial.length}</strong> 个部分覆盖 ·
        <strong>${state.frontierIds.size}</strong> 个${frontierLabel}
        ${chartResult.unpricedCount > 0 ? ` · ${chartResult.unpricedCount} 个订阅制未报成本` : ''}
      </span>
      ${hasActiveFilters() ? '<button type="button" class="link-reset" id="reset-filters-btn">清空筛选</button>' : ''}
    `;

    const sortedFull = sortCompositeRows(fullSuite);
    const sortedPartial = sortCompositeRows(partial);
    renderCompositeTables(sortedFull, sortedPartial);
  } else {
    document.getElementById('quick-picks-section')!.hidden = true;
    document.getElementById('partial-coverage-section')!.hidden = true;
    const filtered = getFilteredEntries();
    const trackKind = activeTrack?.kind ?? (isTuringTrack ? 'turing' : 'coding');
    const chartData: ChartDatum[] = [];
    const byEntryId = new Map<string, LeaderboardEntry>();
    for (const entry of filtered) {
      const datum = entryToChartDatum(entry, state.yAxis);
      if (!datum) continue;
      chartData.push(datum);
      byEntryId.set(datum.id, entry);
    }

    const yLabel =
      state.yAxis === 'review_composite'
        ? '审查综合分'
        : state.yAxis === 'review_f1'
          ? 'Review F1'
          : isTuringTrack
            ? '拟人综合分'
            : '通过率';

    const onSelectEntryDatum = (datum: ChartDatum): void => {
      const entry = byEntryId.get(datum.id);
      if (entry) openRecipeDrawer(entry);
    };

    const chartResult: ChartRenderResult = isScorecard
      ? renderScorecardMatrix(
          chartContainer,
          chartData,
          {
            yLabel,
            isComposite: false,
            selectedId: state.selectedEntryId,
            sortBy: state.scorecardSort,
            onSortChange: (next) => {
              state.scorecardSort = next;
              renderAll();
            },
            emptyMessage: '当前筛选条件下暂无单赛道对比数据。',
          },
          onSelectEntryDatum,
        )
      : state.chartViewMode === 'ternary'
        ? renderTernaryChart(
            chartContainer,
            chartData,
            {
              yLabel,
              selectedId: state.selectedEntryId,
              showEffortLadders: true,
              emptyMessage: '当前筛选条件下没有可绘图的单赛道记录。',
            },
            onSelectEntryDatum,
          )
        : renderDualParetoCharts(
            chartContainer,
            chartData,
            {
              xScale: state.xScaleMode,
              yLabel,
              isComposite: false,
              selectedId: state.selectedEntryId,
              showEffortLadders: true,
              emptyMessage: '当前筛选条件下没有匹配的记录。',
            },
            onSelectEntryDatum,
          );

    state.frontierIds = chartResult.frontierIds ?? new Set();

    const trackLabel = shortTrackLabel(state.trackFilter);
    const trackIntro = getTrackIntroZh(state.trackFilter, activeTrack?.title);
    if (isDual) {
      paretoHeading.textContent = `${trackLabel}：质量 × 速度 ｜ 质量 × 费用`;
    } else if (isScorecard) {
      paretoHeading.textContent = `${trackLabel}：三维能力条`;
    } else {
      paretoHeading.textContent = `${trackLabel}：不可能三角`;
    }
    paretoCaption.textContent = trackIntro;

    renderChartFooter(chartData, chartResult, false);

    tableHeading.textContent = `${trackLabel} 成绩榜`;
    tableCaption.textContent = '点击表头切换排序，点击任意行查看 Diff、工作流与调用轨迹，或给喜欢的记录奉茶 (☕)。';

    const frontierLabel =
      chartResult.frontierDimension === '3d' ? '3D 前沿最优' : '帕累托前沿最优';
    summaryEl.innerHTML = `
      <span class="tabular">
        共 <strong>${filtered.length}</strong> 条实测记录 ·
        <strong>${state.frontierIds.size}</strong> 个${frontierLabel}
        ${chartResult.unpricedCount > 0 ? ` · ${chartResult.unpricedCount} 条未报费用` : ''}
      </span>
      ${hasActiveFilters() ? '<button type="button" class="link-reset" id="reset-filters-btn">清空筛选</button>' : ''}
    `;

    const sorted = sortEntries(filtered);
    renderTable(sorted, trackKind);
  }

  const resetBtn = document.getElementById('reset-filters-btn');
  if (resetBtn) {
    resetBtn.addEventListener('click', () => {
      state.trackFilter = 'all';
      state.xScaleMode = 'log';
      state.harnessFilter = 'all';
      state.topologyFilter = 'all';
      state.effortFilter = 'all';
      state.tierFilter = 'all';
      state.searchQuery = '';
      state.yAxis = 'pass_rate';
      state.selectedEntryId = null;
      state.selectedCompositeId = null;
      state.compositeBackRow = null;
      (document.getElementById('harness-select') as HTMLSelectElement).value = 'all';
      (document.getElementById('topology-select') as HTMLSelectElement).value = 'all';
      (document.getElementById('effort-select') as HTMLSelectElement).value = 'all';
      (document.getElementById('tier-select') as HTMLSelectElement).value = 'all';
      (document.getElementById('search-input') as HTMLInputElement).value = '';
      renderAll();
    });
  }
}

/* Turing Blind PK Arena */
function renderTuringSceneTabs(): void {
  const container = document.getElementById('turing-scene-tabs');
  if (!container) return;
  container.innerHTML = TURING_SCENES.map(
    (s) => `
      <button type="button" role="tab"
              aria-selected="${state.turingSceneId === s.id ? 'true' : 'false'}"
              class="segmented-item${state.turingSceneId === s.id ? ' is-active' : ''}"
              data-scene="${escapeHtml(s.id)}">${escapeHtml(s.label)}</button>`,
  ).join('');

  container.querySelectorAll<HTMLButtonElement>('button').forEach((btn) => {
    btn.addEventListener('click', () => {
      const nextScene = btn.dataset.scene ?? TURING_SCENES[0].id;
      if (nextScene === state.turingSceneId) return;
      state.turingSceneId = nextScene;
      renderTuringSceneTabs();
      void loadTuringRound();
    });
  });
}

async function loadTuringRound(): Promise<void> {
  const seq = ++turingLoadSeq;
  const sceneId = state.turingSceneId;
  state.turingLoading = true;
  state.turingVote = null;
  state.turingError = null;
  renderTuringStage();
  try {
    const entries = state.payload?.entries ?? [];
    const matchup = await fetchTuringMatchup(sceneId, entries, state.turingDemoEnabled);
    if (seq !== turingLoadSeq || state.turingSceneId !== sceneId) return;
    state.turingMatchup = matchup;
  } catch (err) {
    if (seq !== turingLoadSeq || state.turingSceneId !== sceneId) return;
    state.turingError = err instanceof Error ? err.message : '加载匿名对决失败。';
    state.turingMatchup = null;
  } finally {
    if (seq !== turingLoadSeq || state.turingSceneId !== sceneId) return;
    state.turingLoading = false;
    renderTuringStage();
  }
}

function renderTuringReveal(info: TuringRevealInfo): string {
  const ghLogin = (info.author_github_login || info.author || '').replace(/^@/, '');
  const profileUrl =
    safeGitHubProfileUrl(info.author_profile_url) ??
    (ghLogin && /^[a-zA-Z0-9-]+$/.test(ghLogin) ? `https://github.com/${encodeURIComponent(ghLogin)}` : null);
  const authorHtml = profileUrl
    ? `<a href="${escapeHtml(profileUrl)}" target="_blank" rel="noopener noreferrer">${escapeHtml(info.author)}</a>`
    : escapeHtml(info.author);

  const scoreParts: string[] = [];
  if (info.fact_retention !== null && info.fact_retention !== undefined) {
    scoreParts.push(`<span>事实保留 <strong>${formatPct(info.fact_retention, 0)}</strong></span>`);
  }
  if (info.anti_slop_score !== null && info.anti_slop_score !== undefined) {
    scoreParts.push(`<span>去八股 <strong>${formatPct(info.anti_slop_score, 0)}</strong></span>`);
  }
  if (info.meme_balance !== null && info.meme_balance !== undefined) {
    scoreParts.push(`<span>玩梗分寸 <strong>${formatPct(info.meme_balance, 0)}</strong></span>`);
  }
  if (info.overall_score !== null && info.overall_score !== undefined) {
    scoreParts.push(`<span>综合 <strong>${formatPct(info.overall_score, 0)}</strong></span>`);
  }

  return `
    <div class="turing-reveal-block">
      <div class="turing-reveal-name">${escapeHtml(info.recipe_name)}</div>
      <div class="turing-reveal-spec">${escapeHtml(info.harnesses.join(' + '))} / ${escapeHtml(formatReadableModelSummary(info.models))}</div>
      <div class="cell-muted">提交者：${authorHtml}</div>
      ${scoreParts.length > 0 ? `<div class="turing-reveal-scores">${scoreParts.join('')}</div>` : ''}
    </div>
  `;
}

function renderTuringStage(): void {
  const stage = document.getElementById('turing-stage');
  if (!stage) return;

  const sceneMeta = TURING_SCENES.find((s) => s.id === state.turingSceneId) ?? TURING_SCENES[0];
  const promptBar = `
    <div class="turing-prompt-bar">
      <h3 class="turing-scene-title">${escapeHtml(state.turingMatchup?.scene_title || sceneMeta.title)}</h3>
      <p class="turing-scene-prompt">${escapeHtml(state.turingMatchup?.scene_prompt || sceneMeta.prompt)}</p>
    </div>
  `;

  if (state.turingLoading) {
    stage.innerHTML = `${promptBar}<div class="turing-empty"><p>正在抽取匿名对决...</p></div>`;
    return;
  }

  if (state.turingError) {
    stage.innerHTML = `${promptBar}<div class="turing-empty"><h3>加载匿名对决失败</h3><p>${escapeHtml(state.turingError)}</p><button type="button" class="btn-ghost" id="turing-retry-btn">重试</button></div>`;
    document.getElementById('turing-retry-btn')!.addEventListener('click', () => void loadTuringRound());
    return;
  }

  const matchup = state.turingMatchup;
  if (!matchup) {
    const runCmd = 'python -m homobench run --tracks t6_homo_turing --recipes recipes/solo-neon-high.json';
    stage.innerHTML = `
      ${promptBar}
      <div class="turing-empty">
        <h3>暂无足够的 T6 提交样本</h3>
        <p>使用至少两个配方跑通 <span class="mono">t6_homo_turing</span> 并上传即可开启真实匿名盲测，也可以先体验内置演示对决。</p>
        <pre class="code-block" style="text-align:left;max-width:100%;">${escapeHtml(runCmd)}</pre>
        <button type="button" class="btn-primary" id="turing-demo-btn">开启演示对决</button>
      </div>
    `;
    document.getElementById('turing-demo-btn')!.addEventListener('click', () => {
      state.turingDemoEnabled = true;
      void loadTuringRound();
    });
    return;
  }

  const vote = state.turingVote;
  const sourceNote =
    matchup.source === 'api'
      ? '投票实时计入 Worker D1'
      : matchup.source === 'demo'
        ? '内置演示样本（不计入榜单）'
        : '静态快照随机抽签（仅本机浏览器记录）';

  const renderCard = (slot: 'A' | 'B', text: string): string => {
    const isWinner = vote?.choice === slot;
    const revealed = vote ? vote.revealed[slot] : null;
    const label = slot === 'A' ? '选手 A' : '选手 B';
    const voteBtnLabel = slot === 'A' ? 'A 更像活人' : 'B 更像活人';
    return `
      <article class="turing-card${isWinner ? ' is-winner' : ''}">
        <div class="turing-card-head">
          <span class="turing-slot-label">${label}</span>
          ${isWinner ? '<span class="turing-vote-tag">你的选择</span>' : ''}
        </div>
        <p class="turing-response-text">${escapeHtml(text)}</p>
        ${
          revealed
            ? renderTuringReveal(revealed)
            : `<button type="button" class="turing-vote-btn" data-vote-slot="${slot}">${voteBtnLabel}</button>`
        }
      </article>
    `;
  };

  stage.innerHTML = `
    ${promptBar}
    <div class="turing-arena-body">
      <div class="turing-grid">
        ${renderCard('A', matchup.left.text)}
        ${renderCard('B', matchup.right.text)}
      </div>
      <div class="turing-footer-bar">
        <span>${escapeHtml(sourceNote)}${vote ? ` · 票数统计：A ${vote.stats.left_votes} / B ${vote.stats.right_votes}（共 ${vote.stats.total_votes} 票）` : ''}</span>
        <div style="display:flex;gap:8px;align-items:center;">
          ${matchup.source === 'demo' ? '<button type="button" class="btn-ghost" id="turing-exit-demo-btn">退出演示</button>' : ''}
          <button type="button" class="${vote ? 'btn-primary' : 'btn-ghost'}" id="turing-next-btn">下一组对决</button>
        </div>
      </div>
    </div>
  `;

  stage.querySelectorAll<HTMLButtonElement>('button[data-vote-slot]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const slot = btn.dataset.voteSlot === 'B' ? 'B' : 'A';
      const activeMatchupId = matchup.matchup_id;
      stage.querySelectorAll<HTMLButtonElement>('button[data-vote-slot]').forEach((b) => {
        b.disabled = true;
      });
      try {
        const result = await submitTuringVote(matchup, slot);
        if (state.turingMatchup?.matchup_id !== activeMatchupId) return;
        state.turingVote = result;
        renderTuringStage();
      } catch (err) {
        if (state.turingMatchup?.matchup_id !== activeMatchupId) return;
        state.turingError = err instanceof Error ? err.message : '投票提交失败。';
        renderTuringStage();
      }
    });
  });

  document.getElementById('turing-next-btn')!.addEventListener('click', () => void loadTuringRound());
  const exitDemoBtn = document.getElementById('turing-exit-demo-btn');
  if (exitDemoBtn) {
    exitDemoBtn.addEventListener('click', () => {
      state.turingDemoEnabled = false;
      void loadTuringRound();
    });
  }
}

function wireCopyButton(button: HTMLButtonElement, text: string): void {
  const defaultLabel = button.textContent ?? '复制';
  button.addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(text);
      button.textContent = '已复制';
      window.setTimeout(() => {
        button.textContent = defaultLabel;
      }, 1500);
    } catch {
      button.textContent = '请手动复制';
    }
  });
}

function renderDiffLines(diffText: string, limitLines = 240): string {
  const lines = diffText.split('\n');
  const shown = lines.slice(0, limitLines);
  return shown
    .map((line) => {
      let cls = '';
      if (line.startsWith('+++') || line.startsWith('---') || line.startsWith('diff ')) cls = 'is-file';
      else if (line.startsWith('@@')) cls = 'is-hunk';
      else if (line.startsWith('+')) cls = 'is-add';
      else if (line.startsWith('-')) cls = 'is-del';
      return `<div class="diff-line ${cls}">${escapeHtml(line || ' ')}</div>`;
    })
    .join('');
}

function openCompositeDrawer(row: CompositeRecipeRow): void {
  state.selectedCompositeId = row.id;
  state.selectedEntryId = null;
  state.compositeBackRow = null;
  state.openDrawer = 'composite';
  renderAll();

  const header = document.getElementById('drawer-header')!;
  const body = document.getElementById('drawer-body')!;
  const drawer = document.getElementById('drawer')!;
  const backdrop = document.getElementById('drawer-backdrop')!;

  const familyMeta = MODEL_FAMILY_META[row.family] ?? MODEL_FAMILY_META.other;
  const coverageClass = row.is_full_suite ? 'is-full' : 'is-partial';
  const trustNoticeClass = `tier-${row.min_trust_tier}`;
  const trustNoticeText =
    row.min_trust_tier === 'official'
      ? '跨赛道聚合视图：本配方全部工程赛道均为官方环境复测结果。'
      : row.min_trust_tier === 'pending'
        ? '跨赛道聚合视图：含待复核提交，暂不计入主榜前沿；耗时、Token 与费用为自报遥测数据。'
        : '跨赛道聚合视图：由该配方在各独立工程赛道的复测结果汇总而成。耗时、Token 与费用为自报遥测数据。';

  const costValue =
    row.total_estimated_usd !== null
      ? formatCompositeCost(row.total_estimated_usd)
      : '未报成本';
  const costSub = `${row.usd_covered_count}/${row.covered_count} 题含报价`;

  header.innerHTML = `
    <div class="drawer-header-main">
      <h2 class="drawer-title">${escapeHtml(row.recipe_name)}</h2>
      <div class="drawer-meta">
        <span class="family-inline">${renderFamilyDot(row.family)}${escapeHtml(familyMeta.label)}</span>
        <span class="drawer-meta-effort">档位：${escapeHtml(formatEffortLabel(row.effort))}</span>
        <span class="coverage-pill ${coverageClass}">${row.covered_count}/${row.core_total} 赛道</span>
        <span class="trust-pill tier-${escapeHtml(row.min_trust_tier)}">${escapeHtml(trustLabel(row.min_trust_tier))}</span>
      </div>
    </div>
    <div class="drawer-header-actions">
      <button type="button" class="drawer-close" id="drawer-close-btn" aria-label="关闭详情抽屉">&times;</button>
    </div>
  `;

  const breakdownRows = row.tracks
    .map((item) => {
      const e = item.entry;
      const timedOut = isTimedOut(e);
      const isReview = e.track_kind === 'review';
      const reviewComposite = isReview ? getReviewCompositeScore(e.score) : null;
      const scoreMainText = isReview
        ? formatPct(reviewComposite, 1)
        : formatPassDisplay(e);
      const reviewSubline = isReview
        ? `<span class="pass-subline">F1 ${formatPct(e.score.review_f1)} / 召回 ${formatPct(e.score.finding_recall)}</span>`
        : '';
      const timeoutLine = timedOut ? '<span class="pass-timeout-note">(超时部分分)</span>' : '';
      const trustInline =
        e.trust_tier !== 'diff-verified' && e.trust_tier !== 'official'
          ? `<span class="pass-subline">${escapeHtml(trustLabel(e.trust_tier))}</span>`
          : '';
      const costText =
        e.score.estimated_total_usd !== null
          ? formatCompositeCost(e.score.estimated_total_usd)
          : '未报';
      return `
        <tr>
          <td>
            <strong>${escapeHtml(shortTrackLabel(item.track_id))}</strong>
            ${trustInline}
          </td>
          <td class="num">${escapeHtml(formatWeightLabel(getTrackWeight(item.track_id)))}</td>
          <td class="num">
            <span class="pass-cell-main">${escapeHtml(scoreMainText)}</span>
            ${reviewSubline}
            ${timeoutLine}
          </td>
          <td class="num">${escapeHtml(formatDurationCompact(e.score.wall_seconds))}</td>
          <td class="num${e.score.estimated_total_usd === null ? ' cell-muted' : ''}">${escapeHtml(costText)}</td>
          <td class="num">
            <button type="button" class="btn-ghost row-detail-btn" data-track-detail="${escapeHtml(e.entry_id)}">详情 →</button>
          </td>
        </tr>`;
    })
    .join('');

  body.innerHTML = `
    <div class="drawer-section">
      <div class="trust-notice ${escapeHtml(trustNoticeClass)}">${escapeHtml(trustNoticeText)}</div>
      <div class="composite-kpi-grid">
        <div class="metric-item">
          <span class="metric-label">加权综合分</span>
          <span class="metric-value">${formatPct(row.weighted_score, 1)}</span>
          <span class="metric-sub">均分 ${formatPct(row.unweighted_score, 1)}</span>
        </div>
        <div class="metric-item">
          <span class="metric-label">总耗时</span>
          <span class="metric-value">${escapeHtml(formatDurationCompact(row.total_wall_seconds))}</span>
          <span class="metric-sub">${row.covered_count} 道工程题累计</span>
        </div>
        <div class="metric-item">
          <span class="metric-label">总费用</span>
          <span class="metric-value">${escapeHtml(costValue)}</span>
          <span class="metric-sub">${escapeHtml(costSub)}</span>
        </div>
        <div class="metric-item">
          <span class="metric-label">代码整洁度</span>
          <span class="metric-value">${formatPct(row.mean_cleanliness)}</span>
          <span class="metric-sub">编码题均值</span>
        </div>
      </div>
      <div class="composite-weight-note">${escapeHtml(WEIGHT_FORMULA_TEXT)}</div>
    </div>

    <div class="drawer-section">
      <div class="drawer-section-head">
        <h3>各赛道成绩明细 (${row.covered_count}/${row.core_total})</h3>
        <span class="source-caption">${escapeHtml(formatTopology(String(row.topology)))}${row.authors.length > 0 ? ` · ${escapeHtml(row.authors.join(', '))}` : ''}</span>
      </div>
      <div class="table-scroll">
        <table class="trace-table composite-breakdown-table">
          <thead>
            <tr>
              <th>赛道</th>
              <th class="num">权重</th>
              <th class="num">得分</th>
              <th class="num">耗时</th>
              <th class="num">费用</th>
              <th class="num">查看</th>
            </tr>
          </thead>
          <tbody>${breakdownRows}</tbody>
        </table>
      </div>
    </div>

    <div class="drawer-section">
      <h3>工具链与模型清单</h3>
      <div class="model-cell-harness">${escapeHtml(row.harnesses.join(' + '))}</div>
      <div class="model-cell-names">${escapeHtml(row.models.join(', '))}</div>
      <p class="drawer-prose" style="margin-top:4px;">如需查看工作流 DAG、代码 Diff、测试用例明细或给某条记录奉茶 (☕)，请点击对应赛道的「详情 →」。</p>
    </div>
  `;

  const entryMap = new Map(row.tracks.map((item) => [item.entry.entry_id, item.entry]));
  body.querySelectorAll<HTMLButtonElement>('button[data-track-detail]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const target = entryMap.get(btn.dataset.trackDetail ?? '');
      if (target) openRecipeDrawer(target, row);
    });
  });

  document.getElementById('drawer-close-btn')!.addEventListener('click', closeDrawer);

  drawer.setAttribute('aria-hidden', 'false');
  drawer.classList.add('is-open');
  backdrop.classList.add('is-open');
  (document.getElementById('drawer-close-btn') as HTMLButtonElement).focus();
}

function openRecipeDrawer(entry: LeaderboardEntry, fromCompositeRow: CompositeRecipeRow | null = null): void {
  state.selectedEntryId = entry.entry_id;
  state.compositeBackRow = fromCompositeRow;
  if (fromCompositeRow) {
    state.selectedCompositeId = fromCompositeRow.id;
  } else {
    state.selectedCompositeId = null;
  }
  state.openDrawer = 'recipe';
  renderAll();

  const header = document.getElementById('drawer-header')!;
  const body = document.getElementById('drawer-body')!;
  const drawer = document.getElementById('drawer')!;
  const backdrop = document.getElementById('drawer-backdrop')!;

  const SAFE_CLI_ID = /^[a-zA-Z0-9][a-zA-Z0-9._-]{0,79}$/;
  const isVerifiedTier = entry.trust_tier === 'diff-verified' || entry.trust_tier === 'official';
  const hasSafeIds = SAFE_CLI_ID.test(entry.track_id) && SAFE_CLI_ID.test(entry.recipe_id);
  const canCopyCli = isVerifiedTier && hasSafeIds;
  const cliCommand = canCopyCli
    ? `python -m homobench run --tracks ${entry.track_id} --recipes recipes/${entry.recipe_id}.json`
    : '该记录尚未通过确定性复测，暂不开放复现命令。';
  const recipeJson = JSON.stringify(entry.recipe, null, 2);
  const noticeText = entry.trace_notice || trustScopeText(entry.trust_tier);
  const timedOut = isTimedOut(entry);
  const pt = getPassedTotal(entry);
  const effort = getEntryEffort(entry);

  const backBtnHtml = fromCompositeRow
    ? `<button type="button" class="drawer-back-btn" id="drawer-back-composite-btn">← 返回综合概览</button>`
    : '';

  header.innerHTML = `
    <div class="drawer-header-main">
      ${backBtnHtml}
      <h2 class="drawer-title">${escapeHtml(entry.recipe_name)}</h2>
      <div class="drawer-meta">
        <span>${escapeHtml(shortTrackLabel(entry.track_id))}</span>
        <span class="drawer-meta-effort">档位：${escapeHtml(formatEffortLabel(effort))}</span>
        ${renderAuthorChip(entry)}
        <span class="mono" title="配方指纹">${escapeHtml(shortHash(entry.recipe_fingerprint, 12))}</span>
        <span class="trust-pill tier-${escapeHtml(entry.trust_tier)}">${escapeHtml(trustLabel(entry.trust_tier))}</span>
      </div>
    </div>
    <div class="drawer-header-actions">
      <button type="button" class="tea-btn${state.teaOfferedKeys.has(entry.entry_id) ? ' is-offered' : ''}"
              id="drawer-tea-btn" data-tea-key="${escapeHtml(entry.entry_id)}"
              ${state.teaBusyKeys.has(entry.entry_id) ? 'disabled' : ''}
              title="给这条配方记录奉一杯红茶">
        <span aria-hidden="true">☕</span>
        <span>奉茶</span>
        <span class="tea-count tabular">${getEntryTeaCount(entry.entry_id)}</span>
      </button>
      <button type="button" class="drawer-close" id="drawer-close-btn" aria-label="关闭详情抽屉">&times;</button>
    </div>
  `;

  const passValue = pt
    ? `${pt.passed}/${pt.total} · ${formatPct(entry.score.pass_rate, 0)}${timedOut ? ' (超时)' : ''}`
    : `${formatPct(entry.score.pass_rate)}${timedOut ? ' (超时)' : ''}`;

  const metrics: Array<{ label: string; value: string }> = [
    { label: '通过率 / 得分', value: passValue },
    { label: '单题耗时', value: formatDurationCompact(entry.score.wall_seconds) },
    { label: '共享池折算', value: formatUsd(entry.score.shared_gemini_usd_eq) },
    { label: '预估总费用', value: entry.score.estimated_total_usd !== null ? formatUsd(entry.score.estimated_total_usd) : '未报成本' },
  ];
  if (entry.track_kind === 'review') {
    metrics.push(
      { label: 'Review F1', value: formatPct(entry.score.review_f1) },
      { label: '缺陷召回率', value: formatPct(entry.score.finding_recall) },
      { label: '误拦率', value: formatPct(entry.score.false_block_rate) },
      { label: '可选命中率', value: formatPct(entry.score.optional_hit_rate) },
    );
  } else if (entry.track_kind === 'turing') {
    metrics.push(
      { label: '事实保留', value: formatPct(entry.score.turing_fact_retention) },
      { label: '去八股分', value: formatPct(entry.score.turing_anti_slop) },
      { label: '玩梗分寸', value: formatPct(entry.score.turing_meme_balance) },
      { label: '失败调用', value: String(entry.failed_calls) },
    );
  } else {
    metrics.push(
      { label: '代码整洁度', value: formatPct(entry.score.cleanliness) },
      {
        label: '改动行数',
        value:
          entry.reference_diff_lines > 0
            ? `${entry.changed_lines}（参考 ${entry.reference_diff_lines}）`
            : String(entry.changed_lines),
      },
      { label: '外部调用数', value: String(entry.score.external_calls) },
      { label: '失败调用数', value: String(entry.failed_calls) },
    );
  }

  const diffSection =
    entry.track_kind === 'coding' && entry.unified_diff
      ? `<details class="details-block">
          <summary>代码变更 Diff（共改动 ${entry.changed_lines} 行）</summary>
          <div class="details-content">
            <div class="diff-view" id="diff-view">${renderDiffLines(entry.unified_diff, 220)}</div>
            ${
              entry.unified_diff.split('\n').length > 220
                ? `<button type="button" class="btn-ghost" id="expand-diff-btn" style="margin-top:8px;">展开完整 Diff（共 ${entry.unified_diff.split('\n').length} 行）</button>`
                : ''
            }
          </div>
        </details>`
      : '';

  const caseSection =
    entry.track_kind === 'review' && entry.case_results.length > 0
      ? `<details class="details-block" open>
          <summary>代码审查用例明细（${entry.case_results.length} 个用例）</summary>
          <div class="details-content case-list">
            ${entry.case_results
              .map((c) => {
                const match = c.verdict === c.expected_verdict;
                const reqText =
                  c.required_hits.length > 0 ? c.required_hits.join(', ') : '无必查项';
                const optText =
                  c.optional_hits.length > 0 ? c.optional_hits.join(', ') : '无';
                return `
                  <div class="case-row">
                    <div class="case-row-head">
                      <span class="case-row-id">${escapeHtml(c.id)}</span>
                      <span class="case-row-verdict ${match ? 'status-text-ok' : 'status-text-err'}">
                        ${escapeHtml(c.verdict)}（期望 ${escapeHtml(c.expected_verdict)}）
                      </span>
                    </div>
                    <div class="case-row-hits">必查命中：${escapeHtml(reqText)} · 可选命中：${escapeHtml(optText)}</div>
                    ${
                      c.response
                        ? `<details style="margin-top:6px;">
                            <summary style="font-size:0.8125rem;color:var(--accent);cursor:pointer;">查看审查原文</summary>
                            <pre class="code-block case-response">${escapeHtml(c.response)}</pre>
                          </details>`
                        : ''
                    }
                  </div>`;
              })
              .join('')}
          </div>
        </details>`
      : '';

  const turingSection =
    entry.track_kind === 'turing' && entry.case_results.length > 0
      ? `<details class="details-block" open>
          <summary>T6 场景评分明细（${entry.case_results.length} 个场景）</summary>
          <div class="details-content case-list">
            ${entry.case_results
              .map((c) => {
                const sceneId = c.scene_id ?? c.id;
                const sceneTitle = c.title ?? sceneId;
                const scoreLine = [
                  c.fact_retention !== null && c.fact_retention !== undefined
                    ? `事实保留 ${formatPct(c.fact_retention, 0)}`
                    : '',
                  c.anti_slop_score !== null && c.anti_slop_score !== undefined
                    ? `去八股 ${formatPct(c.anti_slop_score, 0)}`
                    : '',
                  c.meme_balance !== null && c.meme_balance !== undefined
                    ? `玩梗分寸 ${formatPct(c.meme_balance, 0)}`
                    : '',
                ]
                  .filter(Boolean)
                  .join(' · ');
                return `
                  <div class="case-row">
                    <div class="case-row-head">
                      <span class="case-row-id">${escapeHtml(sceneTitle)}</span>
                      ${c.score !== null && c.score !== undefined ? `<span class="case-row-verdict">${formatPct(c.score, 0)}</span>` : ''}
                    </div>
                    ${scoreLine ? `<div class="case-row-hits">${escapeHtml(scoreLine)}</div>` : ''}
                    ${
                      c.response
                        ? `<pre class="code-block case-response">${escapeHtml(c.response)}</pre>`
                        : `<div class="case-row-hits">原文仅在「T6 匿名盲测 PK」中盲评展示，避免投票前剧透模型身份。</div>`
                    }
                  </div>`;
              })
              .join('')}
          </div>
        </details>`
      : '';

  const callRows = entry.calls
    .map(
      (c) => `
      <tr>
        <td class="mono">${escapeHtml(c.phase)}</td>
        <td>${escapeHtml(c.harness)}</td>
        <td class="mono">${escapeHtml(c.model)}</td>
        <td class="num">${formatSeconds(c.duration_seconds)}</td>
        <td class="num">${formatNumber(c.input_tokens)}</td>
        <td class="num">${formatNumber(c.output_tokens)}</td>
        <td class="${c.ok ? 'status-text-ok' : 'status-text-err'}">${c.ok ? '成功' : '失败'}</td>
      </tr>`,
    )
    .join('');

  body.innerHTML = `
    <div class="drawer-section">
      <div class="trust-notice tier-${escapeHtml(entry.trust_tier)}">${escapeHtml(noticeText)}</div>
      <div class="metric-grid">
        ${metrics
          .map(
            (m) => `
          <div class="metric-item">
            <span class="metric-label">${escapeHtml(m.label)}</span>
            <span class="metric-value">${escapeHtml(m.value)}</span>
          </div>`,
          )
          .join('')}
      </div>
    </div>

    <div class="drawer-section">
      <div class="drawer-section-head">
        <h3>执行工作流 DAG</h3>
        <span class="source-caption">${escapeHtml(formatTopology(entry.topology))} · ${entry.calls.length} 次调用</span>
      </div>
      <div id="dag-container"></div>
    </div>

    <div class="drawer-section">
      <div class="drawer-section-head">
        <h3>本地复现命令</h3>
        ${canCopyCli ? '<button type="button" class="btn-ghost" id="copy-cli-btn">复制命令</button>' : '<span class="source-caption">未复测记录</span>'}
      </div>
      <pre class="code-block">${escapeHtml(cliCommand)}</pre>
    </div>

    <div class="drawer-section">
      <div class="drawer-section-head">
        <h3>配方定义 (recipe.json)</h3>
        <button type="button" class="btn-ghost" id="copy-json-btn">复制 JSON</button>
      </div>
      <pre class="code-block">${escapeHtml(recipeJson)}</pre>
    </div>

    ${turingSection}
    ${caseSection}
    ${diffSection}

    <details class="details-block">
      <summary>调用轨迹明细（${entry.calls.length} 次）</summary>
      <div class="details-content table-scroll">
        <table class="trace-table">
          <thead>
            <tr>
              <th>阶段</th>
              <th>工具</th>
              <th>模型</th>
              <th class="num">耗时</th>
              <th class="num">输入 Token</th>
              <th class="num">输出 Token</th>
              <th>状态</th>
            </tr>
          </thead>
          <tbody>${callRows}</tbody>
        </table>
      </div>
    </details>
  `;

  renderWorkflowDag(document.getElementById('dag-container')!, entry);

  const copyCliBtn = document.getElementById('copy-cli-btn') as HTMLButtonElement | null;
  if (copyCliBtn && canCopyCli) {
    wireCopyButton(copyCliBtn, cliCommand);
  }
  wireCopyButton(document.getElementById('copy-json-btn') as HTMLButtonElement, recipeJson);

  const expandBtn = document.getElementById('expand-diff-btn');
  if (expandBtn) {
    expandBtn.addEventListener('click', () => {
      document.getElementById('diff-view')!.innerHTML = renderDiffLines(entry.unified_diff, 10000);
      expandBtn.remove();
    });
  }

  const backCompositeBtn = document.getElementById('drawer-back-composite-btn');
  if (backCompositeBtn && fromCompositeRow) {
    backCompositeBtn.addEventListener('click', () => openCompositeDrawer(fromCompositeRow));
  }
  document.getElementById('drawer-tea-btn')!.addEventListener('click', () => {
    void handleOfferEntryTea(entry.entry_id);
  });
  document.getElementById('drawer-close-btn')!.addEventListener('click', closeDrawer);

  drawer.setAttribute('aria-hidden', 'false');
  drawer.classList.add('is-open');
  backdrop.classList.add('is-open');
  (document.getElementById('drawer-close-btn') as HTMLButtonElement).focus();
}

function renderSubmitAuthBanner(): string {
  if (state.authLoading) {
    return '<div class="trust-notice">正在检查 GitHub 登录状态...</div>';
  }
  if (state.auth.authenticated && state.auth.user) {
    return `<div class="trust-notice tier-official">已使用 GitHub 账号 <strong>@${escapeHtml(state.auth.user.github_login)}</strong> 登录，上传成绩将自动绑定你的作者身份与头像。</div>`;
  }
  if (state.auth.mode === 'api' && state.auth.oauth_configured) {
    return `<div class="trust-notice tier-pending">通过接口直接上传成绩需要先登录 GitHub。<a href="/api/auth/github/login" style="font-weight:600;">立即登录 GitHub</a> 或在终端执行 <span class="mono">python -m homobench login</span>。</div>`;
  }
  if (state.auth.mode === 'api' && !state.auth.oauth_configured) {
    return '<div class="trust-notice tier-pending">当前实例未配置 GitHub OAuth 凭据，请使用下方「方式 A：GitHub PR 提交」。</div>';
  }
  return '<div class="trust-notice">当前为静态快照模式，请通过「方式 A：GitHub PR」提交，或将本地 CLI 指向已部署的线上接口。</div>';
}

function openSubmitDrawer(): void {
  state.openDrawer = 'submit';
  const header = document.getElementById('drawer-header')!;
  const body = document.getElementById('drawer-body')!;
  const drawer = document.getElementById('drawer')!;
  const backdrop = document.getElementById('drawer-backdrop')!;

  const endpoint =
    window.location.protocol === 'https:' ? window.location.origin : 'https://bench.homo.land';
  const packCmd =
    'python -m homobench pack results/my_run.json --author YOUR_HANDLE --out submissions/my_handle_20261220.bundle.json';
  const loginCmd = `python -m homobench login --endpoint ${endpoint}`;
  const submitCmd = `python -m homobench submit submissions/my_handle_20261220.bundle.json --endpoint ${endpoint}`;

  const authBannerHtml = renderSubmitAuthBanner();

  header.innerHTML = `
    <div class="drawer-header-main">
      <h2 class="drawer-title">派你的 Agent 来打擂</h2>
      <p class="drawer-meta">一条通用提示词托管本地任意工具链，也支持直接上传结果包或提 GitHub PR。</p>
    </div>
    <button type="button" class="drawer-close" id="drawer-close-btn" aria-label="关闭提交抽屉">&times;</button>
  `;

  body.innerHTML = `
    <div class="drawer-section">
      <div class="universal-prompt-box">
        <div class="drawer-section-head">
          <h3>一键托管给你的本地 Harness</h3>
          <button type="button" class="btn-primary" id="copy-universal-prompt-btn">复制提示词</button>
        </div>
        <p class="drawer-prose">
          粘贴到 Claude Code、Antigravity、Codex、OpenCode 或 Pi 任意会话中，即可自动探测环境、跑赛道、打包并引导登录上传。
        </p>
        <p class="universal-prompt-text">${escapeHtml(UNIVERSAL_RUNNER_PROMPT)}</p>
      </div>
    </div>

    <div class="drawer-section" id="submit-auth-banner">
      ${authBannerHtml}
    </div>

    <div class="drawer-section">
      <div class="drawer-section-head">
        <h3>方式 B：通过 Worker API 直接上传</h3>
        <button type="button" class="btn-ghost" id="copy-submit-btn">复制命令</button>
      </div>
      <p class="drawer-prose">
        通过 GitHub 登录后，直接将打包好的 <span class="mono">.bundle.json</span> 拖入下方（上限 2 MB）。服务端会绑定你的 GitHub 主页、计算 SHA-256 指纹并触发无密钥 CI 独立复测。
      </p>
      <pre class="code-block">${escapeHtml(`${loginCmd}\n${submitCmd}`)}</pre>
      <label class="dropzone" id="bundle-dropzone" for="bundle-file-input">
        <p class="dropzone-title">将 .bundle.json 拖到此处，或点击选择文件</p>
        <p class="dropzone-sub">提交至 POST /api/submissions（自动拦截模拟运行与超过 2 MB 的文件）</p>
        <input type="file" id="bundle-file-input" accept=".json,application/json" />
      </label>
      <div id="upload-status" hidden></div>
    </div>

    <div class="drawer-section">
      <div class="drawer-section-head">
        <h3>方式 A：通过 GitHub PR 提交</h3>
        <button type="button" class="btn-ghost" id="copy-pack-btn">复制命令</button>
      </div>
      <p class="drawer-prose">
        将实测结果打包为 Bundle v1 并放入 <span class="mono">submissions/</span> 目录提 PR。无密钥 CI 会校验赛道哈希并零 LLM 确定性重跑所有测试与评分规则。
      </p>
      <pre class="code-block">${escapeHtml(packCmd)}</pre>
    </div>

    <div class="drawer-section">
      <h3>可信度与防作弊规则</h3>
      <p class="drawer-prose">
        模拟运行（<span class="mono">mock: true</span> 或 <span class="mono">harness: "mock"</span>）会被自动拒绝；
        超时运行保留实测通过数并如实标注超时；
        通过独立确定性复测的社区提交会获得 <span class="mono">Diff 复测</span> 认证。
      </p>
    </div>
  `;

  wireCopyButton(
    document.getElementById('copy-universal-prompt-btn') as HTMLButtonElement,
    UNIVERSAL_RUNNER_PROMPT,
  );
  wireCopyButton(document.getElementById('copy-pack-btn') as HTMLButtonElement, packCmd);
  wireCopyButton(
    document.getElementById('copy-submit-btn') as HTMLButtonElement,
    `${loginCmd}\n${submitCmd}`,
  );
  document.getElementById('drawer-close-btn')!.addEventListener('click', closeDrawer);

  const dropzone = document.getElementById('bundle-dropzone')!;
  const fileInput = document.getElementById('bundle-file-input') as HTMLInputElement;
  const statusEl = document.getElementById('upload-status')!;

  const handleFile = async (file: File | undefined): Promise<void> => {
    if (!file) return;
    statusEl.hidden = false;
    statusEl.className = 'upload-status';
    statusEl.textContent = `正在校验并上传 ${file.name}...`;
    const result = await submitBundleFile(file);
    if (result.ok) {
      statusEl.className = 'upload-status is-success';
      statusEl.innerHTML = `已接收 (HTTP 202)。提交编号：<strong class="mono">${escapeHtml(result.data.submission_id)}</strong><br />SHA-256：<span class="mono">${escapeHtml(result.data.bundle_sha256)}</span><br />状态：${escapeHtml(trustLabel(result.data.trust_tier))}`;
      await refreshData();
    } else {
      statusEl.className = 'upload-status is-error';
      statusEl.textContent = result.error;
    }
  };

  fileInput.addEventListener('change', () => {
    void handleFile(fileInput.files?.[0]);
  });
  dropzone.addEventListener('dragover', (ev) => {
    ev.preventDefault();
    dropzone.classList.add('is-dragover');
  });
  dropzone.addEventListener('dragleave', () => {
    dropzone.classList.remove('is-dragover');
  });
  dropzone.addEventListener('drop', (ev) => {
    ev.preventDefault();
    dropzone.classList.remove('is-dragover');
    void handleFile(ev.dataTransfer?.files?.[0]);
  });

  drawer.setAttribute('aria-hidden', 'false');
  drawer.classList.add('is-open');
  backdrop.classList.add('is-open');
  (document.getElementById('drawer-close-btn') as HTMLButtonElement).focus();
}

function closeDrawer(): void {
  const drawer = document.getElementById('drawer')!;
  const backdrop = document.getElementById('drawer-backdrop')!;
  drawer.classList.remove('is-open');
  backdrop.classList.remove('is-open');
  drawer.setAttribute('aria-hidden', 'true');
  state.openDrawer = 'none';
}

async function refreshData(): Promise<void> {
  const seq = ++refreshSeq;
  try {
    const result = await loadLeaderboard(state.includePending);
    if (seq !== refreshSeq) return;
    state.payload = result.payload;
    state.mode = result.mode;
    populateFilterOptions(result.payload);
    renderAll();
  } catch (err) {
    if (seq !== refreshSeq) return;
    const container = document.getElementById('pareto-container')!;
    const msg = err instanceof Error ? err.message : '无法加载榜单数据。';
    container.innerHTML = `<div class="chart-empty"><p>${escapeHtml(msg)}</p></div>`;
    state.frontierIds = new Set();
  }
}

async function hydrateAncillary(): Promise<void> {
  const [auth, tea] = await Promise.all([fetchAuthMe(), fetchAllTea()]);
  state.auth = auth;
  state.authLoading = false;
  state.teaCounts = { ...tea.counts };
  renderAuthSlot();
  if (state.openDrawer === 'submit') {
    const banner = document.getElementById('submit-auth-banner');
    if (banner) {
      banner.innerHTML = renderSubmitAuthBanner();
    }
  }
  if (state.payload) {
    renderAll();
  }
}

renderShell();
applyTheme(state.theme);
void refreshData();
void hydrateAncillary();
