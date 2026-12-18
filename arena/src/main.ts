import './styles.css';
import { renderParetoChart } from './charts.ts';
import { renderWorkflowDag } from './dag.ts';
import {
  escapeHtml,
  formatNumber,
  formatPct,
  formatSeconds,
  formatTimestamp,
  formatTopology,
  formatUsd,
  loadLeaderboard,
  shortHash,
  shortTrackCode,
  shortTrackLabel,
  submitBundleFile,
  trustLabel,
  trustScopeText,
} from './data.ts';
import type {
  LeaderboardEntry,
  LeaderboardPayload,
  SortColumn,
  TrustTier,
  XAxisMetric,
  YAxisMetric,
} from './types.ts';

interface AppState {
  payload: LeaderboardPayload | null;
  mode: 'api' | 'static';
  trackFilter: string;
  harnessFilter: string;
  topologyFilter: string;
  tierFilter: string;
  searchQuery: string;
  includePending: boolean;
  xAxis: XAxisMetric;
  yAxis: YAxisMetric;
  sortCol: SortColumn;
  sortDir: 'asc' | 'desc';
  selectedEntryId: string | null;
  openDrawer: 'none' | 'recipe' | 'submit';
  frontierIds: Set<string>;
}

const TRUST_ORDER: Record<TrustTier, number> = {
  official: 0,
  'diff-verified': 1,
  pending: 2,
  rejected: 3,
};

const state: AppState = {
  payload: null,
  mode: 'static',
  trackFilter: 'all',
  harnessFilter: 'all',
  topologyFilter: 'all',
  tierFilter: 'all',
  searchQuery: '',
  includePending: false,
  xAxis: 'wall_seconds',
  yAxis: 'pass_rate',
  sortCol: 'pass_rate',
  sortDir: 'desc',
  selectedEntryId: null,
  openDrawer: 'none',
  frontierIds: new Set(),
};

const appRoot = document.querySelector<HTMLDivElement>('#app')!;

function renderShell(): void {
  appRoot.innerHTML = `
    <header class="masthead" id="masthead">
      <div class="masthead-inner">
        <div class="brand-group">
          <a href="#top" class="brand-mark" aria-label="HomoBench Arena home">
            <span class="brand-square" aria-hidden="true"></span>
            HomoBench Arena
          </a>
          <span class="brand-subtitle">Multi-harness workflow benchmark</span>
        </div>
        <div class="masthead-actions">
          <span class="source-caption" id="source-caption">Loading snapshot...</span>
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
          <select class="control-select" id="tier-select" aria-label="Filter by trust tier">
            <option value="all">All trust tiers</option>
            <option value="official">Official</option>
            <option value="diff-verified">Diff verified</option>
            <option value="pending">Pending</option>
            <option value="rejected">Rejected</option>
          </select>
          <input type="search" class="control-search" id="search-input"
                 placeholder="Search recipes, models, authors" aria-label="Search leaderboard" />
          <label class="pending-toggle" id="pending-toggle-wrap" hidden>
            <input type="checkbox" id="pending-toggle" />
            Include pending
          </label>
        </div>
      </section>

      <div class="summary-strip" id="summary-strip"></div>

      <section class="panel" aria-labelledby="pareto-heading">
        <div class="panel-header">
          <div class="panel-heading-group">
            <h2 class="panel-title" id="pareto-heading">Pareto frontier</h2>
            <p class="panel-caption" id="pareto-caption">
              Lower X and higher Y win. Click any point to inspect its workflow DAG and diff.
            </p>
          </div>
          <div class="chart-controls">
            <div class="segmented" role="group" aria-label="Y axis metric" id="yaxis-toggle" hidden>
              <button type="button" class="segmented-item is-active" data-yaxis="pass_rate">Pass rate</button>
              <button type="button" class="segmented-item" data-yaxis="review_f1">Review F1</button>
            </div>
            <div class="segmented" role="group" aria-label="X axis metric" id="xaxis-toggle">
              <button type="button" class="segmented-item is-active" data-xaxis="wall_seconds">Wall clock (s)</button>
              <button type="button" class="segmented-item" data-xaxis="estimated_total_usd">Estimated total USD</button>
            </div>
          </div>
        </div>
        <div class="chart-body" id="pareto-container">
          <div class="chart-empty"><p>Loading leaderboard data...</p></div>
        </div>
        <div class="chart-footer" id="pareto-footer">
          <div class="legend-row">
            <span class="legend-item"><span class="legend-dot is-frontier"></span>Pareto optimal</span>
            <span class="legend-item"><span class="legend-dot is-other"></span>Other runs</span>
            <span class="legend-item"><span class="legend-dot is-selected"></span>Selected</span>
            <span class="legend-item"><span class="legend-dash"></span>Frontier curve</span>
          </div>
          <span class="cost-footnote" id="cost-footnote" hidden></span>
        </div>
      </section>

      <section class="panel" aria-labelledby="table-heading">
        <div class="panel-header">
          <div class="panel-heading-group">
            <h2 class="panel-title" id="table-heading">Leaderboard</h2>
            <p class="panel-caption" id="table-caption">
              Click column headers to sort. Click a row to open the recipe inspector.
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
    </main>

    <footer class="site-footer">
      <span>HomoBench Arena v0.2: zero-LLM deterministic re-grading for multi-harness recipes.</span>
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

  document.querySelectorAll<HTMLButtonElement>('#xaxis-toggle button').forEach((btn) => {
    btn.addEventListener('click', () => {
      state.xAxis = btn.dataset.xaxis as XAxisMetric;
      renderAll();
    });
  });

  document.querySelectorAll<HTMLButtonElement>('#yaxis-toggle button').forEach((btn) => {
    btn.addEventListener('click', () => {
      state.yAxis = btn.dataset.yaxis as YAxisMetric;
      renderAll();
    });
  });
}

function populateFilterOptions(payload: LeaderboardPayload): void {
  const harnessSet = new Set<string>();
  const topologySet = new Set<string>();
  for (const e of payload.entries) {
    e.harnesses.forEach((h) => harnessSet.add(h));
    topologySet.add(e.topology);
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
}

function renderTrackTabs(): void {
  const container = document.getElementById('track-tabs')!;
  const tracks = state.payload?.tracks ?? [];
  const items = [
    { id: 'all', label: 'All tracks' },
    ...tracks.map((t) => ({ id: t.id, label: shortTrackLabel(t.id) })),
  ];
  container.innerHTML = items
    .map(
      (item) => `
      <button type="button" role="tab"
              aria-selected="${state.trackFilter === item.id ? 'true' : 'false'}"
              class="segmented-item${state.trackFilter === item.id ? ' is-active' : ''}"
              data-track="${escapeHtml(item.id)}">${escapeHtml(item.label)}</button>`,
    )
    .join('');

  container.querySelectorAll<HTMLButtonElement>('button').forEach((btn) => {
    btn.addEventListener('click', () => {
      const nextTrack = btn.dataset.track ?? 'all';
      state.trackFilter = nextTrack;
      const trackMeta = state.payload?.tracks.find((t) => t.id === nextTrack);
      if (trackMeta?.kind !== 'review' && state.yAxis === 'review_f1') {
        state.yAxis = 'pass_rate';
      } else if (trackMeta?.kind === 'review') {
        state.yAxis = 'review_f1';
      }
      renderAll();
    });
  });
}

function getFilteredEntries(): LeaderboardEntry[] {
  const entries = state.payload?.entries ?? [];
  const q = state.searchQuery.trim().toLowerCase();

  return entries.filter((entry) => {
    if (state.trackFilter !== 'all' && entry.track_id !== state.trackFilter) return false;
    if (state.harnessFilter !== 'all' && !entry.harnesses.includes(state.harnessFilter)) return false;
    if (state.topologyFilter !== 'all' && entry.topology !== state.topologyFilter) return false;
    if (state.tierFilter !== 'all' && entry.trust_tier !== state.tierFilter) return false;
    if (q) {
      const haystack = [
        entry.recipe_name,
        entry.recipe_id,
        entry.author,
        entry.topology,
        entry.track_id,
        entry.harnesses.join(' '),
        entry.models.join(' '),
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
    if (va === null) return 1; // Nulls always sort last
    if (vb === null) return -1;
    if (typeof va === 'string' && typeof vb === 'string') {
      const cmp = va.localeCompare(vb);
      if (cmp !== 0) return cmp * dir;
    } else {
      const cmp = (va as number) - (vb as number);
      if (Math.abs(cmp) > 1e-9) return cmp * dir;
    }
    // Tie-breakers: higher pass rate, then faster wall clock
    if (Math.abs(b.score.pass_rate - a.score.pass_rate) > 1e-9) {
      return b.score.pass_rate - a.score.pass_rate;
    }
    return a.score.wall_seconds - b.score.wall_seconds;
  });
}

function hasActiveFilters(): boolean {
  return (
    state.trackFilter !== 'all' ||
    state.harnessFilter !== 'all' ||
    state.topologyFilter !== 'all' ||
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
    { key: 'pass_rate', label: 'Pass / accuracy', align: 'right' },
    { key: 'wall_seconds', label: 'Wall (s)', align: 'right' },
    { key: 'shared_gemini_usd_eq', label: 'Shared Gemini USD', align: 'right' },
    { key: 'estimated_total_usd', label: 'Total USD', align: 'right' },
    { key: 'cleanliness', label: 'Cleanliness', align: 'right' },
    { key: 'review_f1', label: 'Review F1 / Recall', align: 'right' },
    { key: 'trust_tier', label: 'Trust' },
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
    tbody.innerHTML = `<tr><td colspan="${columns.length}" class="table-empty">No runs match the current filters.</td></tr>`;
    return;
  }

  const showTrack = state.trackFilter === 'all';
  tbody.innerHTML = entries
    .map((entry, idx) => {
      const isSelected = state.selectedEntryId === entry.entry_id;
      const isFrontier = state.frontierIds.has(entry.entry_id);
      const trackMeta = showTrack ? ` · ${shortTrackCode(entry.track_id)}` : '';
      const countMeta = entry.submission_count > 1 ? ` · ${entry.submission_count} submissions` : '';
      const failMeta = entry.failed_calls > 0 ? ` · ${entry.failed_calls} failed call` : '';
      const reviewCell =
        entry.score.review_f1 !== null
          ? `${formatPct(entry.score.review_f1)} / ${formatPct(entry.score.finding_recall)}`
          : 'N/A';

      return `<tr class="${isSelected ? 'is-selected' : ''}" data-entry-id="${escapeHtml(entry.entry_id)}" tabindex="0">
        <td class="rank-cell">${idx + 1}${isFrontier ? '<span class="rank-frontier-dot" title="Pareto optimal"></span>' : ''}</td>
        <td>
          <span class="recipe-cell-name">${escapeHtml(entry.recipe_name)}</span>
          <span class="recipe-cell-meta">${escapeHtml(entry.author)}${escapeHtml(trackMeta)}${escapeHtml(countMeta)}${entry.failed_calls > 0 ? `<span class="cell-fail">${escapeHtml(failMeta)}</span>` : ''}</span>
        </td>
        <td>${escapeHtml(formatTopology(entry.topology))}</td>
        <td>
          <span class="model-cell-harness">${escapeHtml(entry.harnesses.join(' + '))}</span>
          <span class="model-cell-names">${escapeHtml(entry.models.join(', '))}</span>
        </td>
        <td class="align-right">${formatPct(entry.score.pass_rate)}</td>
        <td class="align-right">${entry.score.wall_seconds.toFixed(2)}</td>
        <td class="align-right${entry.score.shared_gemini_usd_eq === null ? ' cell-muted' : ''}">${formatUsd(entry.score.shared_gemini_usd_eq)}</td>
        <td class="align-right${entry.score.estimated_total_usd === null ? ' cell-muted' : ''}">${formatUsd(entry.score.estimated_total_usd)}</td>
        <td class="align-right${entry.score.cleanliness === null ? ' cell-muted' : ''}">${formatPct(entry.score.cleanliness)}</td>
        <td class="align-right${entry.score.review_f1 === null ? ' cell-muted' : ''}">${reviewCell}</td>
        <td><span class="trust-pill tier-${escapeHtml(entry.trust_tier)}">${escapeHtml(trustLabel(entry.trust_tier))}</span></td>
      </tr>`;
    })
    .join('');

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

  const activeTrack = state.payload.tracks.find((t) => t.id === state.trackFilter);
  const yAxisToggle = document.getElementById('yaxis-toggle')!;
  yAxisToggle.hidden = activeTrack?.kind !== 'review';

  document.querySelectorAll<HTMLButtonElement>('#xaxis-toggle button').forEach((btn) => {
    btn.classList.toggle('is-active', btn.dataset.xaxis === state.xAxis);
  });
  document.querySelectorAll<HTMLButtonElement>('#yaxis-toggle button').forEach((btn) => {
    btn.classList.toggle('is-active', btn.dataset.yaxis === state.yAxis);
  });

  const filtered = getFilteredEntries();
  const chartContainer = document.getElementById('pareto-container')!;
  const chartResult = renderParetoChart(
    chartContainer,
    filtered,
    state.xAxis,
    state.yAxis,
    state.selectedEntryId,
    state.trackFilter === 'all',
    (entry) => openRecipeDrawer(entry),
  );
  state.frontierIds = chartResult.frontierIds;

  const paretoCaption = document.getElementById('pareto-caption')!;
  if (state.trackFilter === 'all') {
    paretoCaption.textContent =
      'Showing all matching runs across tracks. Select a single track above for an apples-to-apples frontier.';
  } else if (activeTrack) {
    paretoCaption.textContent = `${activeTrack.title}. Lower X and higher Y win; click any point to inspect.`;
  }

  const footnote = document.getElementById('cost-footnote')!;
  if (state.xAxis === 'estimated_total_usd' && chartResult.excludedNullCostCount > 0) {
    footnote.hidden = false;
    const n = chartResult.excludedNullCostCount;
    footnote.textContent = `${n} ${n === 1 ? 'run' : 'runs'} omitted from cost frontier: token counts or pricing unreported (never plotted as $0).`;
  } else {
    footnote.hidden = true;
    footnote.textContent = '';
  }

  const trackCount = new Set(filtered.map((e) => e.track_id)).size;
  const summaryEl = document.getElementById('summary-strip')!;
  summaryEl.innerHTML = `
    <span class="tabular">
      <strong>${filtered.length}</strong> ${filtered.length === 1 ? 'run' : 'runs'} across
      <strong>${trackCount}</strong> ${trackCount === 1 ? 'track' : 'tracks'} ·
      <strong>${chartResult.frontierIds.size}</strong> Pareto optimal
      ${state.xAxis === 'estimated_total_usd' && chartResult.excludedNullCostCount > 0 ? ` · ${chartResult.excludedNullCostCount} missing token cost` : ''}
    </span>
    ${hasActiveFilters() ? '<button type="button" class="link-reset" id="reset-filters-btn">Clear filters</button>' : ''}
  `;
  const resetBtn = document.getElementById('reset-filters-btn');
  if (resetBtn) {
    resetBtn.addEventListener('click', () => {
      state.trackFilter = 'all';
      state.harnessFilter = 'all';
      state.topologyFilter = 'all';
      state.tierFilter = 'all';
      state.searchQuery = '';
      state.yAxis = 'pass_rate';
      (document.getElementById('harness-select') as HTMLSelectElement).value = 'all';
      (document.getElementById('topology-select') as HTMLSelectElement).value = 'all';
      (document.getElementById('tier-select') as HTMLSelectElement).value = 'all';
      (document.getElementById('search-input') as HTMLInputElement).value = '';
      renderAll();
    });
  }

  const sorted = sortEntries(filtered);
  renderTable(sorted);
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
  const body = shown
    .map((line) => {
      let cls = '';
      if (line.startsWith('+++') || line.startsWith('---') || line.startsWith('diff ')) cls = 'is-file';
      else if (line.startsWith('@@')) cls = 'is-hunk';
      else if (line.startsWith('+')) cls = 'is-add';
      else if (line.startsWith('-')) cls = 'is-del';
      return `<div class="diff-line ${cls}">${escapeHtml(line || ' ')}</div>`;
    })
    .join('');
  return body;
}

function openRecipeDrawer(entry: LeaderboardEntry): void {
  state.selectedEntryId = entry.entry_id;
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

  header.innerHTML = `
    <div>
      <h2 class="drawer-title">${escapeHtml(entry.recipe_name)}</h2>
      <div class="drawer-meta">
        <span>${escapeHtml(shortTrackLabel(entry.track_id))}</span>
        <span>${escapeHtml(entry.author)}</span>
        <span class="mono" title="Recipe fingerprint">${escapeHtml(shortHash(entry.recipe_fingerprint, 12))}</span>
        <span class="trust-pill tier-${escapeHtml(entry.trust_tier)}">${escapeHtml(trustLabel(entry.trust_tier))}</span>
      </div>
    </div>
    <button type="button" class="drawer-close" id="drawer-close-btn" aria-label="Close inspector">&times;</button>
  `;

  const metrics: Array<{ label: string; value: string }> = [
    { label: 'Pass / accuracy', value: formatPct(entry.score.pass_rate) },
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
                            <summary style="font-size:0.8125rem;color:var(--cobalt);cursor:pointer;">Read review output</summary>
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

  document.getElementById('drawer-close-btn')!.addEventListener('click', closeDrawer);

  drawer.setAttribute('aria-hidden', 'false');
  drawer.classList.add('is-open');
  backdrop.classList.add('is-open');
  (document.getElementById('drawer-close-btn') as HTMLButtonElement).focus();
}

function openSubmitDrawer(): void {
  state.openDrawer = 'submit';
  const header = document.getElementById('drawer-header')!;
  const body = document.getElementById('drawer-body')!;
  const drawer = document.getElementById('drawer')!;
  const backdrop = document.getElementById('drawer-backdrop')!;

  const packCmd =
    'python -m homobench pack results/my_run.json --author YOUR_HANDLE --out submissions/my_handle_20261219.bundle.json';
  const submitCmd =
    'python -m homobench submit submissions/my_handle_20261219.bundle.json --api https://<your-arena-worker>';

  header.innerHTML = `
    <div>
      <h2 class="drawer-title">Submit a benchmark run</h2>
      <p class="drawer-meta">Both paths feed the same deterministic re-grader and leaderboard schema.</p>
    </div>
    <button type="button" class="drawer-close" id="drawer-close-btn" aria-label="Close submit drawer">&times;</button>
  `;

  body.innerHTML = `
    <div class="drawer-section">
      <div class="drawer-section-head">
        <h3>Path A: GitHub pull request</h3>
        <button type="button" class="btn-ghost" id="copy-pack-btn">Copy command</button>
      </div>
      <p class="drawer-prose">
        Pack your run into a Bundle v1 file, commit it under <span class="mono">submissions/</span>, and open a pull request.
        A secret-free CI job verifies track hashes and deterministically re-grades coding tests and T4 rubrics.
      </p>
      <pre class="code-block">${escapeHtml(packCmd)}</pre>
    </div>

    <div class="drawer-section">
      <div class="drawer-section-head">
        <h3>Path B: Worker API upload</h3>
        <button type="button" class="btn-ghost" id="copy-submit-btn">Copy command</button>
      </div>
      <p class="drawer-prose">
        Upload directly via CLI or drop a <span class="mono">.bundle.json</span> file below (2 MB max).
        The server assigns an immutable ID and SHA-256 digest, marks the run pending, and dispatches async CI re-grading.
      </p>
      <pre class="code-block">${escapeHtml(submitCmd)}</pre>
      <label class="dropzone" id="bundle-dropzone" for="bundle-file-input">
        <p class="dropzone-title">Drop a .bundle.json file here or click to browse</p>
        <p class="dropzone-sub">Posts to POST /api/submissions (rejects mock bundles and payloads over 2 MB)</p>
        <input type="file" id="bundle-file-input" accept=".json,application/json" />
      </label>
      <div id="upload-status" hidden></div>
    </div>

    <div class="drawer-section">
      <h3>Trust and verification policy</h3>
      <p class="drawer-prose">
        Mock runs (<span class="mono">mock: true</span> or <span class="mono">harness: "mock"</span>) are rejected automatically.
        Community submissions that pass independent re-grading earn <span class="mono">diff-verified</span> status; wall clock,
        token usage, and harness claims remain self-declared unless executed on the official maintainer runner.
      </p>
    </div>
  `;

  wireCopyButton(document.getElementById('copy-pack-btn') as HTMLButtonElement, packCmd);
  wireCopyButton(document.getElementById('copy-submit-btn') as HTMLButtonElement, submitCmd);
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
  try {
    const result = await loadLeaderboard(state.includePending);
    state.payload = result.payload;
    state.mode = result.mode;
    populateFilterOptions(result.payload);
    renderAll();
  } catch (err) {
    const container = document.getElementById('pareto-container')!;
    const msg = err instanceof Error ? err.message : 'Unable to load leaderboard data.';
    container.innerHTML = `<div class="chart-empty"><p>${escapeHtml(msg)}</p></div>`;
    document.getElementById('source-caption')!.textContent = 'Load failed';
  }
}

renderShell();
void refreshData();
