import './styles.css';
import { renderBubbleParetoChart, renderTernaryChart } from './charts.ts';
import { renderWorkflowDag } from './dag.ts';
import {
  aggregateCompositeRecipes,
  compareTrackOrder,
  compositeRowToChartDatum,
  computeEngineeringTitle,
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
  formatSeconds,
  formatTimestamp,
  formatTopology,
  formatUsd,
  getAuthorProfile,
  getEntryEffort,
  getPassedTotal,
  getReviewCompositeScore,
  getTrackWeight,
  isTimedOut,
  loadLeaderboard,
  logoutAuth,
  MODEL_FAMILY_META,
  offerTea,
  safeExternalUrl,
  safeGitHubProfileUrl,
  shortHash,
  shortTrackCode,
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
  SortColumn,
  ThemeMode,
  TrustTier,
  TuringMatchup,
  TuringRevealInfo,
  TuringVoteResponse,
  XAxisMetric,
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
  xAxis: XAxisMetric;
  xScaleMode: XScaleMode;
  yAxis: YAxisMetric;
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
  { id: 't1_state_machine', title: 'Ledger & Hold Settlement', kind: 'coding' as const },
  { id: 't2_parallel_hub', title: 'Telemetry & Report Plugin Hub', kind: 'coding' as const },
  { id: 't3_repo_debug', title: 'Multi-Subsystem Debug', kind: 'coding' as const },
  { id: 't4_review_audit', title: 'Cross-File Code Review', kind: 'review' as const },
  { id: 't5_mini_kv_engine', title: 'LSM + WAL + MVCC KV Engine', kind: 'coding' as const },
  { id: 't7_brownfield_feature_evolution', title: 'Brownfield SaaS Billing Evolution', kind: 'coding' as const },
  { id: 't8_consensus_chaos_engine', title: 'Raft-Lite KV Engine & Chaos Verifier', kind: 'coding' as const },
  { id: 't9_optimizing_compiler', title: 'Optimizing Compiler & 4-Reg Allocator', kind: 'coding' as const },
  { id: 't10_cost_query_optimizer', title: 'Cost-Based SQL Query Optimizer', kind: 'coding' as const },
  { id: 't11_perf_optimizer', title: 'TracePerf Incremental Time-Series & Dependency Analytics Optimizer', kind: 'coding' as const },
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
  chartViewMode: 'pareto',
  xAxis: 'wall_seconds',
  xScaleMode: 'log',
  yAxis: 'pass_rate',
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
  '加权综合分：基础 T1-T4 (1x) · 系统 T5/T7/T8 (1.5x) · 硬核 T9/T10/T11 (3x) · 不含 T6 说人话';

let refreshSeq = 0;

function formatDurationCompact(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) return 'N/A';
  if (seconds >= 3600) {
    const h = Math.floor(seconds / 3600);
    const m = Math.round((seconds % 3600) / 60);
    return `${h}h ${m}m`;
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
  if (usd >= 1) return `$${usd.toFixed(3)}`;
  return `$${usd.toFixed(4)}`;
}

function formatWeightLabel(weight: number): string {
  return `${weight}x`;
}

function renderFamilyDot(family: ModelFamily): string {
  const meta = MODEL_FAMILY_META[family] ?? MODEL_FAMILY_META.other;
  return `<span class="family-dot" style="background-color:var(${meta.cssVar});" title="${escapeHtml(meta.label)}" aria-hidden="true"></span>`;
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
    return `<a class="author-inline" href="${escapeHtml(profile.profileUrl)}" target="_blank" rel="noopener noreferrer"${stopAttr} title="GitHub profile: ${escapeHtml(profile.login)}">${avatarHtml}<span>${escapeHtml(profile.login)}</span></a>`;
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
          <a href="#top" class="brand-mark" aria-label="HomoBench home">
            ${renderEmblemSvg()}
            <span>HomoBench</span>
          </a>
          <a href="https://homo.land" target="_blank" rel="noopener noreferrer" class="brand-homoland">homo.land ↗</a>
        </div>
        <div class="masthead-actions">
          <span class="source-caption" id="source-caption">Loading...</span>
          <div class="theme-toggle" id="theme-toggle" role="group" aria-label="Theme mode">
            <button type="button" class="theme-toggle-btn${state.theme === 'tea' ? ' is-active' : ''}"
                    data-theme-btn="tea" aria-pressed="${state.theme === 'tea'}">午后红茶</button>
            <button type="button" class="theme-toggle-btn${state.theme === 'vhs' ? ' is-active' : ''}"
                    data-theme-btn="vhs" aria-pressed="${state.theme === 'vhs'}">夜间红茶</button>
          </div>
          <div class="auth-slot" id="auth-slot"></div>
          <button type="button" class="btn-primary" id="open-submit-btn">Submit run</button>
        </div>
      </div>
    </header>

    <main class="workspace" id="top">
      <section class="filter-bar" aria-label="Leaderboard filters">
        <div class="segmented" role="tablist" aria-label="Tracks" id="track-tabs"></div>
        <div class="filter-controls">
          <select class="control-select" id="harness-select" aria-label="Filter by harness">
            <option value="all">All harnesses</option>
          </select>
          <select class="control-select" id="topology-select" aria-label="Filter by topology">
            <option value="all">All topologies</option>
          </select>
          <select class="control-select" id="effort-select" aria-label="Filter by reasoning effort">
            <option value="all">All efforts</option>
          </select>
          <select class="control-select" id="tier-select" aria-label="Filter by trust tier">
            <option value="all">All trust tiers</option>
            <option value="official">Official</option>
            <option value="diff-verified">Diff verified</option>
            <option value="pending">Pending</option>
            <option value="rejected">Rejected</option>
          </select>
          <input type="search" class="control-search" id="search-input"
                 placeholder="Search recipes, models..." aria-label="Search leaderboard" />
          <label class="pending-toggle" id="pending-toggle-wrap" hidden>
            <input type="checkbox" id="pending-toggle" />
            Include pending
          </label>
        </div>
      </section>

      <div class="summary-strip" id="summary-strip"></div>

      <section class="panel" id="turing-pk-panel" aria-labelledby="turing-heading" hidden>
        <div class="panel-header">
          <div class="panel-heading-group">
            <h2 class="panel-title" id="turing-heading">T6 匿名盲测 PK</h2>
            <p class="panel-caption">
              下方榜单按确定性规则（事实保留、去八股、玩梗分寸）打分；这里随机抽两条 T6 回答盲评，投票后才揭晓模型与配方。
            </p>
          </div>
          <div class="segmented" role="tablist" aria-label="Turing scenes" id="turing-scene-tabs"></div>
        </div>
        <div id="turing-stage"></div>
      </section>

      <section class="panel" aria-labelledby="pareto-heading">
        <div class="panel-header">
          <div class="panel-heading-group">
            <h2 class="panel-title" id="pareto-heading">Pareto frontier</h2>
            <p class="panel-caption" id="pareto-caption">
              Lower X and higher Y win. Click any point to inspect its workflow DAG and diff.
            </p>
          </div>
          <div class="chart-controls">
            <div class="segmented" role="group" aria-label="Chart view mode" id="chartmode-toggle">
              <button type="button" class="segmented-item is-active" data-chartmode="pareto">帕累托气泡</button>
              <button type="button" class="segmented-item" data-chartmode="ternary">不可能三角</button>
            </div>
            <div class="segmented" role="group" aria-label="Y axis metric" id="yaxis-toggle" hidden>
              <button type="button" class="segmented-item is-active" data-yaxis="review_composite">综合 (F1+Recall)</button>
              <button type="button" class="segmented-item" data-yaxis="review_f1">Review F1</button>
              <button type="button" class="segmented-item" data-yaxis="pass_rate">Verdict</button>
            </div>
            <div class="segmented" role="group" aria-label="X axis metric" id="xaxis-toggle">
              <button type="button" class="segmented-item is-active" data-xaxis="wall_seconds">耗时 (Wall)</button>
              <button type="button" class="segmented-item" data-xaxis="estimated_total_usd">成本 (USD)</button>
            </div>
            <div class="segmented" role="group" aria-label="X axis scale" id="xscale-toggle">
              <button type="button" class="segmented-item is-active" data-xscale="log">对数 (Log)</button>
              <button type="button" class="segmented-item" data-xscale="linear">线性 (Linear)</button>
            </div>
          </div>
        </div>
        <div class="chart-body" id="pareto-container">
          <div class="chart-empty"><p>Loading leaderboard data...</p></div>
        </div>
        <div class="chart-footer" id="pareto-footer">
          <div class="chart-footer-top">
            <div class="legend-row" id="pareto-legend-row"></div>
            <span class="cost-footnote" id="cost-footnote" hidden></span>
          </div>
          <div class="weight-formula-note" id="weight-formula-note" hidden>${WEIGHT_FORMULA_TEXT}</div>
        </div>
      </section>

      <section class="panel" aria-labelledby="table-heading">
        <div class="panel-header">
          <div class="panel-heading-group">
            <h2 class="panel-title" id="table-heading">Leaderboard</h2>
            <p class="panel-caption" id="table-caption">
              Click column headers to sort. Click a row to inspect its recipe, or offer tea (☕) to your favorite run.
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
            <h2 class="panel-title partial-title" id="partial-heading">部分覆盖配方（未满 ${CORE_ENGINEERING_TRACKS.length}/${CORE_ENGINEERING_TRACKS.length} 工程赛道，不纳入综合帕累托前沿）</h2>
            <p class="panel-caption">
              以下配方尚未完成全部 ${CORE_ENGINEERING_TRACKS.length} 条核心工程赛道（或仅含待复核 pending 提交），仅作进度参考展示，不参与主榜综合前沿计算。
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
      <span>HomoBench v0.5 · <a href="https://homo.land" target="_blank" rel="noopener noreferrer">homo.land</a> · zero-LLM deterministic grading.</span>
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
      state.chartViewMode = btn.dataset.chartmode === 'ternary' ? 'ternary' : 'pareto';
      renderAll();
    });
  });

  document.querySelectorAll<HTMLButtonElement>('#xaxis-toggle button').forEach((btn) => {
    btn.addEventListener('click', () => {
      state.xAxis = btn.dataset.xaxis as XAxisMetric;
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
        <button type="button" class="auth-logout-btn" id="auth-logout-btn">Sign out</button>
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
    slot.innerHTML = `<a class="auth-link" href="/api/auth/github/login">Sign in with GitHub</a>`;
    return;
  }

  // In static mode or when OAuth is not configured on local API, still show a clean non-broken action.
  slot.innerHTML = `<button type="button" class="auth-link" id="auth-static-btn">Sign in with GitHub</button>`;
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
    '<option value="all">All harnesses</option>',
    ...Array.from(harnessSet)
      .sort()
      .map((h) => `<option value="${escapeHtml(h)}">${escapeHtml(h)}</option>`),
  ].join('');
  harnessSelect.value = harnessSet.has(prevHarness) ? prevHarness : 'all';
  state.harnessFilter = harnessSelect.value;

  const topoSelect = document.getElementById('topology-select') as HTMLSelectElement;
  const prevTopo = state.topologyFilter;
  topoSelect.innerHTML = [
    '<option value="all">All topologies</option>',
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
    '<option value="all">All efforts</option>',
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
    { id: 'all', label: 'All Bench', kind: 'all' },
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
      } else {
        state.yAxis = 'pass_rate';
      }
      renderAll();
    });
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
      return entry.score.pass_rate;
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

function renderTable(entries: LeaderboardEntry[]): void {
  const thead = document.getElementById('table-head')!;
  const tbody = document.getElementById('table-body')!;
  const countEl = document.getElementById('table-count')!;

  countEl.textContent = `${entries.length} ${entries.length === 1 ? 'entry' : 'entries'}`;

  const columns: Array<{ key: SortColumn; label: string; align?: 'right' }> = [
    { key: 'rank', label: 'Rank' },
    { key: 'recipe_name', label: 'Recipe & author' },
    { key: 'topology', label: 'Topology' },
    { key: 'harnesses', label: 'Harnesses / models' },
    { key: 'pass_rate', label: 'Pass / score', align: 'right' },
    { key: 'wall_seconds', label: 'Wall (s)', align: 'right' },
    { key: 'shared_gemini_usd_eq', label: 'Shared USD', align: 'right' },
    { key: 'estimated_total_usd', label: 'Total USD', align: 'right' },
    { key: 'cleanliness', label: 'Clean', align: 'right' },
    { key: 'review_f1', label: 'F1 / Recall', align: 'right' },
    { key: 'trust_tier', label: 'Trust' },
    { key: 'tea', label: '奉茶', align: 'right' },
  ];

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
    tbody.innerHTML = `<tr><td colspan="${columns.length}" class="table-empty">No runs recorded for this filter yet.</td></tr>`;
    return;
  }

  const lowestCostByTrack = computeLowestCostByTrack(state.payload?.entries ?? entries);
  const showTrack = state.trackFilter === 'all';
  tbody.innerHTML = entries
    .map((entry, idx) => {
      const isSelected = state.selectedEntryId === entry.entry_id;
      const isFrontier = state.frontierIds.has(entry.entry_id);
      const timedOut = isTimedOut(entry);
      const engTitle = computeEngineeringTitle(entry, isFrontier, lowestCostByTrack);
      const trackMeta = showTrack ? `<span>· ${escapeHtml(shortTrackCode(entry.track_id))}</span>` : '';
      const countMeta =
        entry.submission_count > 1 ? `<span>· ${entry.submission_count} subs</span>` : '';
      const failMeta =
        entry.failed_calls > 0
          ? `<span class="cell-fail">· ${entry.failed_calls} failed</span>`
          : '';
      const engTitleHtml = engTitle
        ? `<span class="eng-title tone-${engTitle.tone}">· ${escapeHtml(engTitle.label)}</span>`
        : '';
      const effort = getEntryEffort(entry);
      const effortHtml = effort
        ? `<span class="model-cell-effort"> · ${escapeHtml(effort)}</span>`
        : '';
      const reviewCell =
        entry.score.review_f1 !== null
          ? `${formatPct(entry.score.review_f1)} / ${formatPct(entry.score.finding_recall)}`
          : 'N/A';

      return `<tr class="${isSelected ? 'is-selected' : ''}" data-entry-id="${escapeHtml(entry.entry_id)}" tabindex="0">
        <td class="rank-cell">${idx + 1}${isFrontier ? '<span class="rank-frontier-dot" title="Pareto optimal"></span>' : ''}</td>
        <td>
          <span class="recipe-cell-name">${escapeHtml(entry.recipe_name)}</span>
          <span class="recipe-cell-meta">${renderAuthorChip(entry, true)}${trackMeta}${engTitleHtml}${countMeta}${failMeta}</span>
        </td>
        <td>${escapeHtml(formatTopology(entry.topology))}</td>
        <td>
          <span class="model-cell-harness">${escapeHtml(entry.harnesses.join(' + '))}${effortHtml}</span>
          <span class="model-cell-names">${escapeHtml(entry.models.join(', '))}</span>
        </td>
        <td class="align-right">
          <span class="pass-cell-main">${escapeHtml(formatPassDisplay(entry))}</span>
          ${timedOut ? '<span class="pass-timeout-note">(timeout)</span>' : ''}
        </td>
        <td class="align-right">${entry.score.wall_seconds.toFixed(2)}</td>
        <td class="align-right${entry.score.shared_gemini_usd_eq === null ? ' cell-muted' : ''}">${formatUsd(entry.score.shared_gemini_usd_eq)}</td>
        <td class="align-right${entry.score.estimated_total_usd === null ? ' cell-muted' : ''}">${formatUsd(entry.score.estimated_total_usd)}</td>
        <td class="align-right${entry.score.cleanliness === null ? ' cell-muted' : ''}">${formatPct(entry.score.cleanliness)}</td>
        <td class="align-right${entry.score.review_f1 === null ? ' cell-muted' : ''}">${reviewCell}</td>
        <td><span class="trust-pill tier-${escapeHtml(entry.trust_tier)}">${escapeHtml(trustLabel(entry.trust_tier))}</span></td>
        <td class="align-right tea-cell">
          <button type="button" class="row-tea-btn${state.teaOfferedKeys.has(entry.entry_id) ? ' is-offered' : ''}"
                  data-tea-key="${escapeHtml(entry.entry_id)}"
                  ${state.teaBusyKeys.has(entry.entry_id) ? 'disabled' : ''}
                  title="给这条木毛记录奉一杯红茶">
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
  // B5: Pre-aggregation filter ONLY by trust_tier / includePending so recipe core-track integrity stays intact.
  const preFiltered = entries.filter((entry) => {
    if (entry.trust_tier === 'rejected') return false;
    if (!state.includePending && entry.trust_tier === 'pending') return false;
    if (state.tierFilter !== 'all' && entry.trust_tier !== state.tierFilter) return false;
    return true;
  });

  const aggregated = aggregateCompositeRecipes(preFiltered, {
    includePending: state.includePending,
  });

  // Post-aggregation filter applies uniformly to fullSuite and partial without splitting members.
  const q = state.searchQuery.trim().toLowerCase();
  const matchesPostFilter = (row: CompositeRecipeRow): boolean => {
    if (state.harnessFilter !== 'all' && !row.harnesses.includes(state.harnessFilter)) return false;
    if (state.topologyFilter !== 'all' && row.topology !== state.topologyFilter) return false;
    if (state.effortFilter !== 'all' && row.effort !== state.effortFilter) return false;
    if (q) {
      const effortText = `${row.effort ?? ''} ${formatEffortLabel(row.effort)}`.toLowerCase();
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
      ? `<span class="cell-fail">· ${row.failed_calls_total} failed</span>`
      : '';
  const authorsText = row.authors.length > 0 ? row.authors.join(', ') : '';

  return `<tr class="${isSelected ? 'is-selected' : ''}" data-composite-id="${escapeHtml(row.id)}" tabindex="0">
    <td class="rank-cell">${idx + 1}${isFrontier ? '<span class="rank-frontier-dot" title="帕累托最优"></span>' : ''}</td>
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
      <span class="model-cell-names">${escapeHtml(row.models.join(', '))}</span>
    </td>
    <td class="align-right">
      <span class="pass-cell-main">${formatPct(row.weighted_score, 1)}</span>
      <span class="pass-subline">均分 ${formatPct(row.unweighted_score, 1)}</span>
      ${timeoutTag}
    </td>
    <td class="align-right">${escapeHtml(formatDurationCompact(row.total_wall_seconds))}</td>
    <td class="align-right${costClass}">${escapeHtml(costText)}</td>
    <td class="align-right${row.mean_cleanliness === null ? ' cell-muted' : ''}">${formatPct(row.mean_cleanliness)}</td>
    <td class="align-right"><span class="coverage-pill ${coverageClass}">${row.covered_count}/${row.core_total}</span></td>
    <td class="align-right action-cell">
      <button type="button" class="btn-ghost row-detail-btn" data-open-composite="${escapeHtml(row.id)}">查看详情</button>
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
  countEl.textContent = `${fullSuite.length} ${fullSuite.length === 1 ? 'recipe' : 'recipes'} (${coreTotal}/${coreTotal})`;

  const columns: Array<{ key: SortColumn | null; label: string; align?: 'right' }> = [
    { key: 'rank', label: 'Rank' },
    { key: 'recipe_name', label: 'Recipe & family' },
    { key: 'topology', label: 'Topology' },
    { key: 'harnesses', label: 'Harnesses / models' },
    { key: 'weighted_score', label: '加权综合分', align: 'right' },
    { key: 'wall_seconds', label: '总耗时', align: 'right' },
    { key: 'estimated_total_usd', label: '总成本', align: 'right' },
    { key: 'cleanliness', label: 'Clean', align: 'right' },
    { key: 'covered_count', label: '覆盖', align: 'right' },
    { key: null, label: '操作', align: 'right' },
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
        ? `当前筛选下无跑满 ${coreTotal}/${coreTotal} 核心工程赛道的配方。请在下方查看部分覆盖配方，或切换单赛道。`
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
  partialCount.textContent = `${partial.length} ${partial.length === 1 ? 'recipe' : 'recipes'} (部分覆盖)`;
  partialHead.innerHTML = `<tr>
    <th>Rank</th>
    <th>Recipe & family</th>
    <th>Topology</th>
    <th>Harnesses / models</th>
    <th class="align-right">已测加权分</th>
    <th class="align-right">累计耗时</th>
    <th class="align-right">累计成本</th>
    <th class="align-right">Clean</th>
    <th class="align-right">覆盖</th>
    <th class="align-right">操作</th>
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
  const legendRow = document.getElementById('pareto-legend-row');
  const weightNote = document.getElementById('weight-formula-note');
  const footnote = document.getElementById('cost-footnote')!;
  if (!legendRow || !weightNote) return;

  const isTernary = state.chartViewMode === 'ternary';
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

  const sizeLabel = isTernary
    ? '气泡面积 = 综合均衡强度'
    : state.xAxis === 'wall_seconds'
      ? '气泡面积 = 成本 (USD)'
      : '气泡面积 = 耗时 (Wall)';

  const parts: string[] = [];
  if (familySwatches) parts.push(familySwatches);
  parts.push(
    `<span class="legend-item"><span class="legend-size-sample" aria-hidden="true"></span>${escapeHtml(sizeLabel)}</span>`,
  );
  if (isTernary) {
    parts.push(
      '<span class="legend-item"><span class="legend-dot is-3d-frontier"></span>3D 帕累托最优</span>',
    );
  } else {
    parts.push(
      '<span class="legend-item"><span class="legend-dot is-frontier"></span>帕累托最优</span>',
    );
    parts.push(
      '<span class="legend-item"><span class="legend-dash"></span>前沿线</span>',
    );
  }
  if (chartResult.unpricedCount > 0 || state.xAxis === 'wall_seconds' || isTernary) {
    parts.push(
      '<span class="legend-item"><span class="legend-unpriced-ring" aria-hidden="true"></span>◌ 订阅/未报成本</span>',
    );
  }
  if (chartResult.timedOutCount > 0) {
    parts.push(
      '<span class="legend-item"><span class="legend-timeout-pip" aria-hidden="true"></span>超时部分分</span>',
    );
  }
  if (chartResult.effortFamilyCount > 0) {
    parts.push(
      '<span class="legend-item"><span class="legend-effort-line" aria-hidden="true"></span>Effort 阶梯箭头</span>',
    );
  }
  parts.push(
    '<span class="legend-item"><span class="legend-dot is-selected"></span>已选中</span>',
  );

  legendRow.innerHTML = parts.join('');
  weightNote.hidden = !isComposite;
  weightNote.textContent = WEIGHT_FORMULA_TEXT;

  const notes: string[] = [];
  if (!isTernary && state.xAxis === 'estimated_total_usd' && chartResult.excludedNullCostCount > 0) {
    const n = chartResult.excludedNullCostCount;
    notes.push(`${n} 个配方未报完整成本，已从成本轴省略（绝不按 $0 绘制）。`);
  }
  if (chartResult.timedOutCount > 0) {
    notes.push(`${chartResult.timedOutCount} 个点含超时部分分（右上角琥珀色角标）。`);
  }
  if (!isTernary && state.xScaleMode === 'log' && !chartResult.usedLogScale && chartResult.plottedCount > 0) {
    notes.push('当前数据不含正值 X，已回退线性比例尺。');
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

  const sourceCaption = document.getElementById('source-caption')!;
  sourceCaption.textContent =
    state.mode === 'api' || state.payload.source === 'hybrid'
      ? 'Hybrid live API'
      : 'Static snapshot';

  document.getElementById('pending-toggle-wrap')!.hidden = state.mode !== 'api';

  const footerMeta = document.getElementById('footer-meta')!;
  footerMeta.textContent = `Updated ${formatTimestamp(state.payload.generated_at)} · schema v${state.payload.schema_version}`;

  const isAllBench = state.trackFilter === 'all';
  const tracks = getMergedTracks();
  const activeTrack = tracks.find((t) => t.id === state.trackFilter);
  const isTernary = state.chartViewMode === 'ternary';

  document.getElementById('yaxis-toggle')!.hidden = isAllBench || activeTrack?.kind !== 'review';
  document.getElementById('xaxis-toggle')!.hidden = isTernary;
  document.getElementById('xscale-toggle')!.hidden = isTernary;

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
  document.querySelectorAll<HTMLButtonElement>('#xaxis-toggle button').forEach((btn) => {
    btn.classList.toggle('is-active', btn.dataset.xaxis === state.xAxis);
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
          ? `当前筛选下没有跑满 ${coreTotal}/${coreTotal} 核心工程赛道的配方。请在下方查看部分覆盖配方，或切换上方单赛道。`
          : '当前筛选条件下没有匹配的工程配方。'
        : undefined;

    const onSelectCompositeDatum = (datum: ChartDatum): void => {
      const row = byCompositeId.get(datum.id);
      if (row) openCompositeDrawer(row);
    };

    const chartResult: ChartRenderResult = isTernary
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
      : renderBubbleParetoChart(
          chartContainer,
          chartData,
          {
            xAxis: state.xAxis,
            xScale: state.xScaleMode,
            yLabel: '加权综合分',
            selectedId: state.selectedCompositeId,
            showEffortLadders: true,
            emptyMessage,
          },
          onSelectCompositeDatum,
        );

    state.frontierIds = chartResult.frontierIds ?? new Set();

    paretoHeading.textContent = isTernary ? '不可能三角 (质量 × 速度 × 省钱)' : 'All Bench 帕累托气泡图';
    paretoCaption.textContent = isTernary
      ? `仅纳入跑满 ${coreTotal}/${coreTotal} 核心工程赛道的配方；未报成本配方独立列于左侧「仅质×速」参考轨，点击气泡查看赛道明细。`
      : `仅纳入跑满 ${coreTotal}/${coreTotal} 核心工程赛道的配方。越靠左上越强，气泡面积编码第三维指标；点击气泡查看赛道明细。`;

    renderChartFooter(chartData, chartResult, true);

    tableHeading.textContent = 'All Bench 综合榜单';
    tableCaption.textContent =
      `按 ${coreTotal} 条核心工程赛道加权聚合（不含 T6 说人话）。点击表头排序，点击任意行展开赛道明细。`;

    const frontierLabel =
      chartResult.frontierDimension === '3d' ? '3D 帕累托最优' : '帕累托最优';
    summaryEl.innerHTML = `
      <span class="tabular">
        <strong>${fullSuite.length}</strong> 个满覆盖配方 (${coreTotal}/${coreTotal}) ·
        <strong>${partial.length}</strong> 个部分覆盖配方 ·
        <strong>${state.frontierIds.size}</strong> ${frontierLabel}
        ${!isTernary && state.xAxis === 'estimated_total_usd' && chartResult.excludedNullCostCount > 0 ? ` · ${chartResult.excludedNullCostCount} 个缺报价` : ''}
      </span>
      ${hasActiveFilters() ? '<button type="button" class="link-reset" id="reset-filters-btn">Clear filters</button>' : ''}
    `;

    const sortedFull = sortCompositeRows(fullSuite);
    const sortedPartial = sortCompositeRows(partial);
    renderCompositeTables(sortedFull, sortedPartial);
  } else {
    document.getElementById('partial-coverage-section')!.hidden = true;
    const filtered = getFilteredEntries();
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
        ? 'Review 综合 (F1+Recall)'
        : state.yAxis === 'review_f1'
          ? 'Review F1'
          : isTuringTrack
            ? '拟人综合分'
            : 'Pass / accuracy';

    const onSelectEntryDatum = (datum: ChartDatum): void => {
      const entry = byEntryId.get(datum.id);
      if (entry) openRecipeDrawer(entry);
    };

    const chartResult: ChartRenderResult = isTernary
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
      : renderBubbleParetoChart(
          chartContainer,
          chartData,
          {
            xAxis: state.xAxis,
            xScale: state.xScaleMode,
            yLabel,
            selectedId: state.selectedEntryId,
            showEffortLadders: true,
            emptyMessage:
              state.xAxis === 'estimated_total_usd'
                ? '当前筛选下没有上报完整成本的记录，无法绘制成本轴。'
                : '当前筛选条件下没有匹配的记录。',
          },
          onSelectEntryDatum,
        );

    state.frontierIds = chartResult.frontierIds ?? new Set();

    paretoHeading.textContent = isTernary ? '不可能三角 (质量 × 速度 × 省钱)' : 'Pareto frontier';
    paretoCaption.textContent = activeTrack
      ? isTernary
        ? `${activeTrack.title}. 三角形内展示已报价记录，左侧参考轨展示未报成本记录；点击气泡查看详情。`
        : `${activeTrack.title}. Lower X and higher Y win; click any point to inspect.`
      : 'Lower X and higher Y win; click any point to inspect.';

    renderChartFooter(chartData, chartResult, false);

    tableHeading.textContent = 'Leaderboard';
    tableCaption.textContent =
      'Click column headers to sort. Click a row to inspect its recipe, or offer tea (☕) to your favorite run.';

    const frontierLabel =
      chartResult.frontierDimension === '3d' ? '3D 帕累托最优' : 'Pareto optimal';
    summaryEl.innerHTML = `
      <span class="tabular">
        <strong>${filtered.length}</strong> ${filtered.length === 1 ? 'run' : 'runs'} ·
        <strong>${state.frontierIds.size}</strong> ${frontierLabel}
        ${!isTernary && state.xAxis === 'estimated_total_usd' && chartResult.excludedNullCostCount > 0 ? ` · ${chartResult.excludedNullCostCount} missing token cost` : ''}
      </span>
      ${hasActiveFilters() ? '<button type="button" class="link-reset" id="reset-filters-btn">Clear filters</button>' : ''}
    `;

    const sorted = sortEntries(filtered);
    renderTable(sorted);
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
  state.turingLoading = true;
  state.turingVote = null;
  state.turingError = null;
  renderTuringStage();
  try {
    const entries = state.payload?.entries ?? [];
    const matchup = await fetchTuringMatchup(state.turingSceneId, entries, state.turingDemoEnabled);
    state.turingMatchup = matchup;
  } catch (err) {
    state.turingError = err instanceof Error ? err.message : 'Unable to load matchup.';
    state.turingMatchup = null;
  } finally {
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
    scoreParts.push(`<span>Fact <strong>${formatPct(info.fact_retention, 0)}</strong></span>`);
  }
  if (info.anti_slop_score !== null && info.anti_slop_score !== undefined) {
    scoreParts.push(`<span>Anti-Slop <strong>${formatPct(info.anti_slop_score, 0)}</strong></span>`);
  }
  if (info.meme_balance !== null && info.meme_balance !== undefined) {
    scoreParts.push(`<span>Meme <strong>${formatPct(info.meme_balance, 0)}</strong></span>`);
  }
  if (info.overall_score !== null && info.overall_score !== undefined) {
    scoreParts.push(`<span>Total <strong>${formatPct(info.overall_score, 0)}</strong></span>`);
  }

  return `
    <div class="turing-reveal-block">
      <div class="turing-reveal-name">${escapeHtml(info.recipe_name)}</div>
      <div class="turing-reveal-spec">${escapeHtml(info.harnesses.join(' + '))} / ${escapeHtml(info.models.join(', '))}</div>
      <div class="cell-muted">Author: ${authorHtml}</div>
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
    stage.innerHTML = `${promptBar}<div class="turing-empty"><p>Fetching anonymous matchup...</p></div>`;
    return;
  }

  if (state.turingError) {
    stage.innerHTML = `${promptBar}<div class="turing-empty"><h3>Failed to load matchup</h3><p>${escapeHtml(state.turingError)}</p><button type="button" class="btn-ghost" id="turing-retry-btn">Retry</button></div>`;
    document.getElementById('turing-retry-btn')!.addEventListener('click', () => void loadTuringRound());
    return;
  }

  const matchup = state.turingMatchup;
  if (!matchup) {
    const runCmd = 'python -m homobench run --tracks t6_homo_turing --recipes recipes/solo-neon-high.json';
    stage.innerHTML = `
      ${promptBar}
      <div class="turing-empty">
        <h3>No T6 submissions yet</h3>
        <p>Run <span class="mono">t6_homo_turing</span> with at least two recipes and upload the results to unlock live anonymous blind voting, or preview the arena flow with the built-in sample comparison.</p>
        <pre class="code-block" style="text-align:left;max-width:100%;">${escapeHtml(runCmd)}</pre>
        <button type="button" class="btn-primary" id="turing-demo-btn">开启演示对决 (Demo preview)</button>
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
      ? 'Votes saved to Worker D1'
      : matchup.source === 'demo'
        ? 'Built-in preview matchup (not counted on leaderboard)'
        : 'Static snapshot shuffle (votes tallied locally in this browser)';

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
        <span>${escapeHtml(sourceNote)}${vote ? ` · Session tally: A ${vote.stats.left_votes} / B ${vote.stats.right_votes} (${vote.stats.total_votes} votes)` : ''}</span>
        <div style="display:flex;gap:8px;align-items:center;">
          ${matchup.source === 'demo' ? '<button type="button" class="btn-ghost" id="turing-exit-demo-btn">Exit demo</button>' : ''}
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
        state.turingError = err instanceof Error ? err.message : 'Unable to submit vote.';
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
  const defaultLabel = button.textContent ?? 'Copy';
  button.addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(text);
      button.textContent = 'Copied';
      window.setTimeout(() => {
        button.textContent = defaultLabel;
      }, 1500);
    } catch {
      button.textContent = 'Select manually';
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
      ? '跨提交聚合视图：本配方各工程赛道均为 official 官方复核结果。'
      : row.min_trust_tier === 'pending'
        ? '跨提交聚合视图：包含待复核 (pending) 提交，暂不计入满覆盖主榜或帕累托前沿；耗时、Token 与成本为自报数据。'
        : '跨提交聚合视图：由该配方在多个独立工程赛道的提交汇总而成。耗时、Token 与成本为自报遥测数据（除非全部成员为 official）。';

  const costSummary =
    row.total_estimated_usd !== null
      ? `${formatCompositeCost(row.total_estimated_usd)} (${row.usd_covered_count}/${row.covered_count} 报价)`
      : `未报成本 (${row.usd_covered_count}/${row.covered_count} 报价)`;

  header.innerHTML = `
    <div>
      <h2 class="drawer-title">${escapeHtml(row.recipe_name)}</h2>
      <div class="drawer-meta">
        <span class="family-inline">${renderFamilyDot(row.family)}${escapeHtml(familyMeta.label)}</span>
        <span class="drawer-meta-effort">Effort: ${escapeHtml(formatEffortLabel(row.effort))}</span>
        <span class="coverage-pill ${coverageClass}">${row.covered_count}/${row.core_total} 工程赛道</span>
        <span class="trust-pill tier-${escapeHtml(row.min_trust_tier)}">${escapeHtml(trustLabel(row.min_trust_tier))}</span>
      </div>
    </div>
    <div class="drawer-header-actions">
      <button type="button" class="drawer-close" id="drawer-close-btn" aria-label="Close inspector">&times;</button>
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
        ? `<span class="pass-subline">F1 ${formatPct(e.score.review_f1)} / Recall ${formatPct(e.score.finding_recall)}</span>`
        : '';
      const timeoutLine = timedOut ? '<span class="pass-timeout-note">(timeout)</span>' : '';
      const costText =
        e.score.estimated_total_usd !== null
          ? formatUsd(e.score.estimated_total_usd, 4)
          : '未报成本';
      return `
        <tr>
          <td><strong>${escapeHtml(shortTrackLabel(item.track_id))}</strong></td>
          <td class="num">${escapeHtml(formatWeightLabel(getTrackWeight(item.track_id)))}</td>
          <td class="num">
            <span class="pass-cell-main">${escapeHtml(scoreMainText)}</span>
            ${reviewSubline}
            ${timeoutLine}
          </td>
          <td class="num">${escapeHtml(formatDurationCompact(e.score.wall_seconds))}</td>
          <td class="num${e.score.estimated_total_usd === null ? ' cell-muted' : ''}">${escapeHtml(costText)}</td>
          <td><span class="trust-pill tier-${escapeHtml(e.trust_tier)}">${escapeHtml(trustLabel(e.trust_tier))}</span></td>
          <td class="num">
            <button type="button" class="btn-ghost row-detail-btn" data-track-detail="${escapeHtml(e.entry_id)}">单赛道详情 →</button>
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
        </div>
        <div class="metric-item">
          <span class="metric-label">简单均分</span>
          <span class="metric-value">${formatPct(row.unweighted_score, 1)}</span>
        </div>
        <div class="metric-item">
          <span class="metric-label">总耗时</span>
          <span class="metric-value">${escapeHtml(formatDurationCompact(row.total_wall_seconds))}</span>
        </div>
        <div class="metric-item">
          <span class="metric-label">总成本</span>
          <span class="metric-value">${escapeHtml(costSummary)}</span>
        </div>
        <div class="metric-item">
          <span class="metric-label">Cleanliness</span>
          <span class="metric-value">${formatPct(row.mean_cleanliness)}</span>
        </div>
      </div>
      <div class="composite-weight-note">${escapeHtml(WEIGHT_FORMULA_TEXT)}</div>
    </div>

    <div class="drawer-section">
      <div class="drawer-section-head">
        <h3>各赛道明细 (${row.covered_count}/${row.core_total})</h3>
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
              <th class="num">成本</th>
              <th>Trust</th>
              <th class="num">操作</th>
            </tr>
          </thead>
          <tbody>${breakdownRows}</tbody>
        </table>
      </div>
    </div>

    <div class="drawer-section">
      <h3>Harnesses 与模型</h3>
      <div class="model-cell-harness">${escapeHtml(row.harnesses.join(' + '))}</div>
      <div class="model-cell-names">${escapeHtml(row.models.join(', '))}</div>
      <p class="drawer-prose" style="margin-top:4px;">如需查看 Workflow DAG、Diff、Case Results 或给某条记录奉茶 (☕)，请点击对应赛道的「单赛道详情 →」。</p>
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
    : 'Reproduce command is enabled only after deterministic verification.';
  const recipeJson = JSON.stringify(entry.recipe, null, 2);
  const noticeText = entry.trace_notice || trustScopeText(entry.trust_tier);
  const timedOut = isTimedOut(entry);
  const pt = getPassedTotal(entry);
  const effort = getEntryEffort(entry);

  const backBtnHtml = fromCompositeRow
    ? `<button type="button" class="drawer-back-btn" id="drawer-back-composite-btn">← 返回综合概览</button>`
    : '';

  header.innerHTML = `
    <div>
      ${backBtnHtml}
      <h2 class="drawer-title">${escapeHtml(entry.recipe_name)}</h2>
      <div class="drawer-meta">
        <span>${escapeHtml(shortTrackLabel(entry.track_id))}</span>
        <span class="drawer-meta-effort">Effort: ${escapeHtml(formatEffortLabel(effort))}</span>
        ${renderAuthorChip(entry)}
        <span class="mono" title="Recipe fingerprint">${escapeHtml(shortHash(entry.recipe_fingerprint, 12))}</span>
        <span class="trust-pill tier-${escapeHtml(entry.trust_tier)}">${escapeHtml(trustLabel(entry.trust_tier))}</span>
      </div>
    </div>
    <div class="drawer-header-actions">
      <button type="button" class="tea-btn${state.teaOfferedKeys.has(entry.entry_id) ? ' is-offered' : ''}"
              id="drawer-tea-btn" data-tea-key="${escapeHtml(entry.entry_id)}"
              ${state.teaBusyKeys.has(entry.entry_id) ? 'disabled' : ''}
              title="给这个配方记录奉一杯红茶">
        <span aria-hidden="true">☕</span>
        <span>奉茶</span>
        <span class="tea-count tabular">${getEntryTeaCount(entry.entry_id)}</span>
      </button>
      <button type="button" class="drawer-close" id="drawer-close-btn" aria-label="Close inspector">&times;</button>
    </div>
  `;

  const passValue = pt
    ? `${pt.passed}/${pt.total} · ${formatPct(entry.score.pass_rate, 0)}${timedOut ? ' (timeout)' : ''}`
    : `${formatPct(entry.score.pass_rate)}${timedOut ? ' (timeout)' : ''}`;

  const metrics: Array<{ label: string; value: string }> = [
    { label: 'Pass / score', value: passValue },
    { label: 'Wall clock', value: formatSeconds(entry.score.wall_seconds) },
    { label: 'Shared Gemini USD', value: formatUsd(entry.score.shared_gemini_usd_eq) },
    { label: 'Estimated total USD', value: formatUsd(entry.score.estimated_total_usd) },
  ];
  if (entry.track_kind === 'review') {
    metrics.push(
      { label: 'Review F1', value: formatPct(entry.score.review_f1) },
      { label: 'Finding recall', value: formatPct(entry.score.finding_recall) },
      { label: 'False block rate', value: formatPct(entry.score.false_block_rate) },
      { label: 'Optional hit rate', value: formatPct(entry.score.optional_hit_rate) },
    );
  } else if (entry.track_kind === 'turing') {
    metrics.push(
      { label: 'Fact retention', value: formatPct(entry.score.turing_fact_retention) },
      { label: 'Anti-slop', value: formatPct(entry.score.turing_anti_slop) },
      { label: 'Meme balance', value: formatPct(entry.score.turing_meme_balance) },
      { label: 'Failed calls', value: String(entry.failed_calls) },
    );
  } else {
    metrics.push(
      { label: 'Cleanliness', value: formatPct(entry.score.cleanliness) },
      {
        label: 'Changed lines',
        value:
          entry.reference_diff_lines > 0
            ? `${entry.changed_lines} (ref ${entry.reference_diff_lines})`
            : String(entry.changed_lines),
      },
      { label: 'External calls', value: String(entry.score.external_calls) },
      { label: 'Failed calls', value: String(entry.failed_calls) },
    );
  }

  const diffSection =
    entry.track_kind === 'coding' && entry.unified_diff
      ? `<details class="details-block">
          <summary>Unified diff (${entry.changed_lines} changed lines)</summary>
          <div class="details-content">
            <div class="diff-view" id="diff-view">${renderDiffLines(entry.unified_diff, 220)}</div>
            ${
              entry.unified_diff.split('\n').length > 220
                ? `<button type="button" class="btn-ghost" id="expand-diff-btn" style="margin-top:8px;">Show full diff (${entry.unified_diff.split('\n').length} lines)</button>`
                : ''
            }
          </div>
        </details>`
      : '';

  const caseSection =
    entry.track_kind === 'review' && entry.case_results.length > 0
      ? `<details class="details-block" open>
          <summary>Case review verdicts (${entry.case_results.length} cases)</summary>
          <div class="details-content case-list">
            ${entry.case_results
              .map((c) => {
                const match = c.verdict === c.expected_verdict;
                const reqText =
                  c.required_hits.length > 0 ? c.required_hits.join(', ') : 'None required';
                const optText =
                  c.optional_hits.length > 0 ? c.optional_hits.join(', ') : 'None';
                return `
                  <div class="case-row">
                    <div class="case-row-head">
                      <span class="case-row-id">${escapeHtml(c.id)}</span>
                      <span class="case-row-verdict ${match ? 'status-text-ok' : 'status-text-err'}">
                        ${escapeHtml(c.verdict)} (expected ${escapeHtml(c.expected_verdict)})
                      </span>
                    </div>
                    <div class="case-row-hits">Required hits: ${escapeHtml(reqText)} · Optional hits: ${escapeHtml(optText)}</div>
                    ${
                      c.response
                        ? `<details style="margin-top:6px;">
                            <summary style="font-size:0.8125rem;color:var(--accent);cursor:pointer;">Read review output</summary>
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
          <summary>Turing scene outputs (${entry.case_results.length} scenes)</summary>
          <div class="details-content case-list">
            ${entry.case_results
              .map((c) => {
                const sceneId = c.scene_id ?? c.id;
                const sceneTitle = c.title ?? sceneId;
                const scoreLine = [
                  c.fact_retention !== null && c.fact_retention !== undefined
                    ? `Fact ${formatPct(c.fact_retention, 0)}`
                    : '',
                  c.anti_slop_score !== null && c.anti_slop_score !== undefined
                    ? `Anti-slop ${formatPct(c.anti_slop_score, 0)}`
                    : '',
                  c.meme_balance !== null && c.meme_balance !== undefined
                    ? `Meme ${formatPct(c.meme_balance, 0)}`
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
        <td class="num">${c.duration_seconds.toFixed(2)}s</td>
        <td class="num">${formatNumber(c.input_tokens)}</td>
        <td class="num">${formatNumber(c.output_tokens)}</td>
        <td class="${c.ok ? 'status-text-ok' : 'status-text-err'}">${c.ok ? 'OK' : 'Fail'}</td>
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
        <h3>Workflow DAG</h3>
        <span class="source-caption">${escapeHtml(formatTopology(entry.topology))} · ${entry.calls.length} calls</span>
      </div>
      <div id="dag-container"></div>
    </div>

    <div class="drawer-section">
      <div class="drawer-section-head">
        <h3>Reproduce this recipe</h3>
        ${canCopyCli ? '<button type="button" class="btn-ghost" id="copy-cli-btn">Copy command</button>' : '<span class="source-caption">Unverified entry</span>'}
      </div>
      <pre class="code-block">${escapeHtml(cliCommand)}</pre>
    </div>

    <div class="drawer-section">
      <div class="drawer-section-head">
        <h3>Recipe specification</h3>
        <button type="button" class="btn-ghost" id="copy-json-btn">Copy recipe.json</button>
      </div>
      <pre class="code-block">${escapeHtml(recipeJson)}</pre>
    </div>

    ${turingSection}
    ${caseSection}
    ${diffSection}

    <details class="details-block">
      <summary>Call trace (${entry.calls.length})</summary>
      <div class="details-content table-scroll">
        <table class="trace-table">
          <thead>
            <tr>
              <th>Phase</th>
              <th>Harness</th>
              <th>Model</th>
              <th class="num">Time</th>
              <th class="num">In tok</th>
              <th class="num">Out tok</th>
              <th>Status</th>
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
    return '<div class="trust-notice">Checking Worker API authentication status...</div>';
  }
  if (state.auth.authenticated && state.auth.user) {
    return `<div class="trust-notice tier-official">Signed in as <strong>@${escapeHtml(state.auth.user.github_login)}</strong>. Uploads will bind author identity and GitHub avatar automatically.</div>`;
  }
  if (state.auth.mode === 'api' && state.auth.oauth_configured) {
    return `<div class="trust-notice tier-pending">GitHub sign-in required for API uploads. <a href="/api/auth/github/login" style="font-weight:600;">Sign in with GitHub</a> or run <span class="mono">python -m homobench login</span>.</div>`;
  }
  if (state.auth.mode === 'api' && !state.auth.oauth_configured) {
    return '<div class="trust-notice tier-pending">Live Worker API active, but GitHub OAuth credentials are not configured on this deployment yet. Use Path A (GitHub PR) or configure GITHUB_CLIENT_ID / GITHUB_CLIENT_SECRET.</div>';
  }
  return '<div class="trust-notice">Static snapshot mode detected: use Path A (GitHub PR) or point your local CLI to a deployed Arena Worker with GitHub OAuth configured.</div>';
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
    'python -m homobench pack results/my_run.json --author YOUR_HANDLE --out submissions/my_handle_20261219.bundle.json';
  const loginCmd = `python -m homobench login --endpoint ${endpoint}`;
  const submitCmd = `python -m homobench submit submissions/my_handle_20261219.bundle.json --endpoint ${endpoint}`;

  const authBannerHtml = renderSubmitAuthBanner();

  header.innerHTML = `
    <div>
      <h2 class="drawer-title">派你的 Agent 来打擂</h2>
      <p class="drawer-meta">One universal prompt for any local harness, plus direct bundle upload and GitHub PR paths.</p>
    </div>
    <button type="button" class="drawer-close" id="drawer-close-btn" aria-label="Close submit drawer">&times;</button>
  `;

  body.innerHTML = `
    <div class="drawer-section">
      <div class="universal-prompt-box">
        <div class="drawer-section-head">
          <h3>一键托管给你的本地 Harness</h3>
          <button type="button" class="btn-primary" id="copy-universal-prompt-btn">复制提示词</button>
        </div>
        <p class="drawer-prose">
          粘贴到 Claude Code、Antigravity、Codex、OpenCode 或 Pi 任意会话中即可自动探测工具链、跑赛道、打包并引导登录上传。
        </p>
        <p class="universal-prompt-text">${escapeHtml(UNIVERSAL_RUNNER_PROMPT)}</p>
      </div>
    </div>

    <div class="drawer-section" id="submit-auth-banner">
      ${authBannerHtml}
    </div>

    <div class="drawer-section">
      <div class="drawer-section-head">
        <h3>Path B: Worker API upload</h3>
        <button type="button" class="btn-ghost" id="copy-submit-btn">Copy commands</button>
      </div>
      <p class="drawer-prose">
        Sign in with GitHub via Device Flow or Web OAuth, then drop your <span class="mono">.bundle.json</span> file below (2 MB max).
        The server binds your verified GitHub profile, assigns an immutable SHA-256 digest, and dispatches async CI re-grading.
      </p>
      <pre class="code-block">${escapeHtml(`${loginCmd}\n${submitCmd}`)}</pre>
      <label class="dropzone" id="bundle-dropzone" for="bundle-file-input">
        <p class="dropzone-title">Drop a .bundle.json file here or click to browse</p>
        <p class="dropzone-sub">Posts to POST /api/submissions with credentials (rejects mock bundles and payloads over 2 MB)</p>
        <input type="file" id="bundle-file-input" accept=".json,application/json" />
      </label>
      <div id="upload-status" hidden></div>
    </div>

    <div class="drawer-section">
      <div class="drawer-section-head">
        <h3>Path A: GitHub pull request</h3>
        <button type="button" class="btn-ghost" id="copy-pack-btn">Copy command</button>
      </div>
      <p class="drawer-prose">
        Pack your run into a Bundle v1 file, commit it under <span class="mono">submissions/</span>, and open a pull request.
        A secret-free CI job verifies track hashes and deterministically re-grades coding tests, T4 review rubrics, and T6 Turing scenes.
      </p>
      <pre class="code-block">${escapeHtml(packCmd)}</pre>
    </div>

    <div class="drawer-section">
      <h3>Trust and verification policy</h3>
      <p class="drawer-prose">
        Mock runs (<span class="mono">mock: true</span> or <span class="mono">harness: "mock"</span>) are rejected automatically.
        Timed-out runs preserve partial credit and are flagged honestly as <span class="mono">(timeout)</span> instead of zeroing out.
        Community submissions passing independent re-grading earn <span class="mono">diff-verified</span> status.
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
    statusEl.textContent = `Validating and uploading ${file.name}...`;
    const result = await submitBundleFile(file);
    if (result.ok) {
      statusEl.className = 'upload-status is-success';
      statusEl.innerHTML = `Accepted (HTTP 202). ID: <strong class="mono">${escapeHtml(result.data.submission_id)}</strong><br />SHA-256: <span class="mono">${escapeHtml(result.data.bundle_sha256)}</span><br />Status: ${escapeHtml(result.data.trust_tier)}`;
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
    const msg = err instanceof Error ? err.message : 'Unable to load leaderboard data.';
    container.innerHTML = `<div class="chart-empty"><p>${escapeHtml(msg)}</p></div>`;
    document.getElementById('source-caption')!.textContent = 'Load failed';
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
