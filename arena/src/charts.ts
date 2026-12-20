import {
  EFFORT_ORDER,
  MODEL_FAMILY_META,
  computePareto2D,
  computeScorecardRows,
  computeTernaryCoords,
  disambiguateChartLabels,
  entryToChartDatum,
  escapeHtml,
  formatEffortLabel,
  formatPct,
  formatReadableModelSummary,
  formatTopology,
} from './data.ts';
import type {
  ChartDatum,
  ChartRenderResult,
  LeaderboardEntry,
  ModelFamily,
  ScorecardRow,
  ScorecardSortKey,
  XAxisMetric,
  XScaleMode,
  YAxisMetric,
} from './types.ts';

export interface BubbleParetoOptions {
  xAxis: XAxisMetric;
  xScale: XScaleMode;
  yLabel: string;
  selectedId: string | null;
  showEffortLadders: boolean;
  emptyMessage?: string;
}

export interface DualParetoOptions {
  xScale: XScaleMode;
  yLabel: string;
  isComposite: boolean;
  selectedId: string | null;
  showEffortLadders: boolean;
  emptyMessage?: string;
}

export interface ScorecardOptions {
  yLabel: string;
  isComposite: boolean;
  selectedId: string | null;
  sortBy: ScorecardSortKey;
  onSortChange?: (next: ScorecardSortKey) => void;
  emptyMessage?: string;
}

export interface TernaryChartOptions {
  yLabel: string;
  selectedId: string | null;
  showEffortLadders: boolean;
  emptyMessage?: string;
}

export interface ParetoRenderResult {
  frontierIds: Set<string>;
  plottedCount: number;
  excludedNullCostCount: number;
  excludedNullYCount: number;
  timedOutCount: number;
  effortFamilyCount: number;
}

interface RectBox {
  x: number;
  y: number;
  w: number;
  h: number;
}

interface PositionedNode {
  datum: ChartDatum;
  displayLabel: string;
  cx: number;
  cy: number;
  radius: number;
  isFrontier: boolean;
  isUnpriced: boolean;
  familyKey: string | null;
}

interface BubblePlotPoint extends PositionedNode {
  xVal: number;
  yVal: number;
}

interface TernaryPlotPoint extends PositionedNode {
  zone: 'priced' | 'rail';
  wQ: number;
  wS: number;
  wC: number;
  railT: number;
  strength: number;
}

interface EffortFamilyGroup<T extends PositionedNode> {
  key: string;
  family: ModelFamily;
  zone: 'pareto' | 'priced' | 'rail';
  points: T[];
}

interface YDomain {
  yMin: number;
  yMax: number;
  ticks: number[];
  broken: boolean;
}

interface PlotGeometry {
  viewW: number;
  viewH: number;
  pad: { top: number; right: number; bottom: number; left: number };
  plotW: number;
  plotH: number;
}

const ALL_MODEL_FAMILIES: readonly ModelFamily[] = [
  'helium',
  'astra',
  'carbon',
  'neon',
  'claude',
  'open',
  'multi',
  'other',
];

const SINGLE_GEOM: PlotGeometry = {
  viewW: 920,
  viewH: 380,
  pad: { top: 30, right: 36, bottom: 54, left: 68 },
  plotW: 920 - 68 - 36,
  plotH: 380 - 30 - 54,
};

const DUAL_GEOM: PlotGeometry = {
  viewW: 580,
  viewH: 372,
  pad: { top: 28, right: 26, bottom: 52, left: 58 },
  plotW: 580 - 58 - 26,
  plotH: 372 - 28 - 52,
};

const TERNARY_VIEW_W = 920;
const TERNARY_VIEW_H = 420;
const TRI_SIDE = 340;
const TRI_H = (TRI_SIDE * Math.sqrt(3)) / 2;
const TRI_Q = { x: 520, y: 66 };
const TRI_S = { x: TRI_Q.x - TRI_SIDE / 2, y: TRI_Q.y + TRI_H };
const TRI_C = { x: TRI_Q.x + TRI_SIDE / 2, y: TRI_Q.y + TRI_H };
const RAIL_SHIFT_X = -96;
const RAIL_Q = { x: TRI_Q.x + RAIL_SHIFT_X, y: TRI_Q.y };
const RAIL_S = { x: TRI_S.x + RAIL_SHIFT_X, y: TRI_S.y };

const WALL_LOG_TICKS = [1, 2, 5, 10, 30, 60, 120, 300, 600, 1200, 1800, 3600, 7200, 14400, 28800];
const USD_LOG_TICKS = [0.01, 0.02, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 25, 50, 100, 250, 500];

const UNIFORM_DOT_R = 6.2;
const FRONTIER_DOT_R = 7.2;
const MIN_BUBBLE_R = 6;
const MAX_BUBBLE_R = 16;
const UNPRICED_BUBBLE_R = 6.5;
const TERNARY_MIN_R = 6.5;
const TERNARY_MAX_R = 14;

let chartInstanceSeq = 0;

function isValidUsd(value: number | null | undefined): value is number {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0;
}

function clamp(val: number, min: number, max: number): number {
  return Math.max(min, Math.min(max, val));
}

function effortRank(effort: string | null): number {
  if (!effort) return -1;
  return (EFFORT_ORDER as readonly string[]).indexOf(effort.trim().toLowerCase());
}

function shortEffortTag(effort: string | null): string {
  if (!effort) return '';
  const norm = effort.trim().toLowerCase();
  const map: Readonly<Record<string, string>> = {
    off: 'Off',
    minimal: 'Min',
    low: 'L',
    medium: 'M',
    high: 'H',
    xhigh: 'XH',
    max: 'Max',
    mixed: 'Mix',
  };
  return map[norm] ?? norm.toUpperCase();
}

function formatDurationHuman(seconds: number): string {
  if (!Number.isFinite(seconds)) return 'N/A';
  if (seconds < 60) {
    return seconds >= 10 ? `${seconds.toFixed(1)}s` : `${seconds.toFixed(2)}s`;
  }
  const rounded = Math.round(seconds);
  if (rounded < 3600) {
    const mins = Math.floor(rounded / 60);
    const secs = rounded % 60;
    return secs === 0 ? `${mins}m` : `${mins}m ${secs}s`;
  }
  const hours = Math.floor(rounded / 3600);
  const mins = Math.floor((rounded % 3600) / 60);
  return mins === 0 ? `${hours}h` : `${hours}h ${mins}m`;
}

function formatCostSmart(usd: number | null | undefined): string {
  if (!isValidUsd(usd)) return '订阅制 / 未报';
  if (usd >= 10) return `$${usd.toFixed(2)}`;
  if (usd >= 1) return `$${usd.toFixed(2)}`;
  if (usd >= 0.01) return `$${usd.toFixed(3)}`;
  return `$${usd.toFixed(4)}`;
}

function formatCompactNumber(val: number): string {
  if (Number.isInteger(val)) return String(val);
  if (val >= 10) return val.toFixed(0);
  if (val >= 1) return Number(val.toFixed(2)).toString();
  return Number(val.toFixed(3)).toString();
}

function formatXTick(value: number, xAxis: XAxisMetric): string {
  if (xAxis === 'estimated_total_usd') {
    if (value === 0) return '$0';
    return `$${formatCompactNumber(value)}`;
  }
  if (value === 0) return '0s';
  if (value < 60) return `${formatCompactNumber(value)}s`;
  if (value < 3600) return `${formatCompactNumber(value / 60)}m`;
  return `${formatCompactNumber(value / 3600)}h`;
}

function niceDomainMax(maxVal: number, isCost: boolean): number {
  if (maxVal <= 0) return isCost ? 1 : 60;
  const padded = maxVal * 1.12;
  const magnitude = Math.pow(10, Math.floor(Math.log10(padded)));
  const normalized = padded / magnitude;
  let step: number;
  if (normalized <= 1.2) step = 1.2;
  else if (normalized <= 1.5) step = 1.5;
  else if (normalized <= 2) step = 2;
  else if (normalized <= 2.5) step = 2.5;
  else if (normalized <= 3) step = 3;
  else if (normalized <= 4) step = 4;
  else if (normalized <= 5) step = 5;
  else if (normalized <= 6) step = 6;
  else if (normalized <= 8) step = 8;
  else step = 10;
  return step * magnitude;
}

function computeAdaptiveYDomain(minY: number, maxY: number): YDomain {
  let yMin = 0;
  let yMax = Math.min(1.05, Math.max(1.02, maxY + 0.05));

  if (minY >= 0.45) {
    yMin = Math.min(0.85, Math.max(0, Math.floor((minY - 0.06) * 20) / 20));
    yMax = Math.min(1.02, Math.max(1.0, maxY + 0.02));
  }
  if (yMax <= yMin + 0.01) {
    yMax = yMin + 0.1;
  }

  const ceiling = Math.min(1.0, yMax);
  const candidateSteps = [0.02, 0.05, 0.1, 0.2, 0.25];
  let bestTicks: number[] = [yMin, ceiling];
  let bestScore = Infinity;

  for (const step of candidateSteps) {
    const start = Math.ceil((yMin - 1e-9) / step) * step;
    const ticks: number[] = [];
    for (let v = start; v <= ceiling + 1e-9; v += step) {
      ticks.push(Number(v.toFixed(4)));
    }
    if (ticks.length < 3 || ticks.length > 7) continue;
    const hitsCeiling = Math.abs(ticks[ticks.length - 1] - ceiling) < 1e-4;
    const score = Math.abs(ticks.length - 5) + (hitsCeiling ? 0 : 0.6);
    if (score < bestScore) {
      bestScore = score;
      bestTicks = ticks;
    }
  }

  if (bestTicks.length === 2) {
    const step = (ceiling - yMin) / 4;
    bestTicks = Array.from({ length: 5 }, (_, i) => Number((yMin + i * step).toFixed(4)));
  }

  return { yMin, yMax, ticks: bestTicks, broken: yMin > 0 };
}

function selectLogTicks(
  xAxis: XAxisMetric,
  logMin: number,
  logMax: number,
  scaleX: (val: number) => number,
  geom: PlotGeometry,
): number[] {
  const candidates = xAxis === 'wall_seconds' ? WALL_LOG_TICKS : USD_LOG_TICKS;
  const minVal = Math.pow(10, logMin);
  const maxVal = Math.pow(10, logMax);
  const inRange = candidates.filter((v) => v >= minVal * 0.999 && v <= maxVal * 1.001);
  const minGapPx = geom.viewW < 640 ? 52 : 58;

  const pickWithSpacing = (pool: number[]): number[] => {
    const chosen: number[] = [];
    let lastPx = -Infinity;
    for (const val of pool) {
      const px = scaleX(val);
      if (px < geom.pad.left - 4 || px > geom.viewW - geom.pad.right + 4) continue;
      if (px - lastPx >= minGapPx) {
        chosen.push(val);
        lastPx = px;
      }
    }
    return chosen;
  };

  let chosen = pickWithSpacing(inRange);
  if (chosen.length >= 2) return chosen;

  const span = logMax - logMin;
  const steps = Math.max(2, Math.min(4, Math.floor(geom.plotW / 110)));
  const fallback: number[] = [];
  for (let i = 0; i <= steps; i++) {
    fallback.push(Math.pow(10, logMin + (span * i) / steps));
  }
  chosen = pickWithSpacing(fallback);
  return chosen.length > 0 ? chosen : [Math.pow(10, (logMin + logMax) / 2)];
}

function rectOverlapArea(a: RectBox, b: RectBox): number {
  const ox = Math.max(0, Math.min(a.x + a.w, b.x + b.w) - Math.max(a.x, b.x));
  const oy = Math.max(0, Math.min(a.y + a.h, b.y + b.h) - Math.max(a.y, b.y));
  return ox * oy;
}

function estimateTextWidth(text: string, charPx = 6.3): number {
  let width = 0;
  for (const ch of text) {
    width += ch.charCodeAt(0) > 127 ? charPx * 1.72 : charPx;
  }
  return width + 8;
}

function buildMarkerDefs(prefix: string): string {
  const markers = ALL_MODEL_FAMILIES.map(
    (fam) => `
      <marker id="${prefix}-${fam}" viewBox="0 0 8 8" refX="6.5" refY="4"
              markerWidth="6.5" markerHeight="6.5" orient="auto-start-reverse">
        <path d="M 0 1 L 7 4 L 0 7 z" fill="var(${MODEL_FAMILY_META[fam].cssVar})" />
      </marker>`,
  ).join('');
  return `<defs>${markers}</defs>`;
}

function computeSqrtRadii(values: readonly number[], minR: number, maxR: number): number[] {
  if (values.length === 0) return [];
  const sqrts = values.map((v) => Math.sqrt(Math.max(0, v)));
  const minS = Math.min(...sqrts);
  const maxS = Math.max(...sqrts);
  const span = maxS - minS;
  if (span <= 1e-9) {
    return values.map(() => (minR + maxR) * 0.45);
  }
  return sqrts.map((s) => minR + ((s - minS) / span) * (maxR - minR));
}

function groupEffortFamilies<T extends PositionedNode>(
  points: readonly T[],
  zone: 'pareto' | 'priced' | 'rail',
): EffortFamilyGroup<T>[] {
  const grouped = new Map<string, T[]>();
  for (const pt of points) {
    if (!pt.datum.effort_group_key) continue;
    if (effortRank(pt.datum.effort) < 0) continue;
    const list = grouped.get(pt.datum.effort_group_key) ?? [];
    list.push(pt);
    grouped.set(pt.datum.effort_group_key, list);
  }

  const families: EffortFamilyGroup<T>[] = [];
  for (const [key, list] of grouped.entries()) {
    const distinctEfforts = new Set(list.map((p) => p.datum.effort!.trim().toLowerCase()));
    if (distinctEfforts.size < 2) continue;

    list.sort((a, b) => {
      const rankDiff = effortRank(a.datum.effort) - effortRank(b.datum.effort);
      if (rankDiff !== 0) return rankDiff;
      if (Math.abs(a.cx - b.cx) > 0.5) return a.cx - b.cx;
      return b.cy - a.cy;
    });

    for (const pt of list) {
      pt.familyKey = key;
    }
    families.push({
      key,
      family: list[list.length - 1].datum.family,
      zone,
      points: list,
    });
  }
  return families;
}

function buildTrajectorySvgs<T extends PositionedNode>(
  families: readonly EffortFamilyGroup<T>[],
  markerPrefix: string,
  selectedFamilyKey: string | null,
  placedLabels: readonly RectBox[],
  bounds: { left: number; right: number; top: number; bottom: number },
): { lineSvgs: string[]; labelSvgs: string[] } {
  const lineSvgs: string[] = [];
  const labelSvgs: string[] = [];

  for (const fam of families) {
    const isActive = selectedFamilyKey !== null && fam.key === selectedFamilyKey;
    const markerUrl = `url(#${markerPrefix}-${fam.family})`;
    const segParts: string[] = [];

    for (let i = 0; i < fam.points.length - 1; i++) {
      const a = fam.points[i];
      const b = fam.points[i + 1];
      const dx = b.cx - a.cx;
      const dy = b.cy - a.cy;
      const dist = Math.hypot(dx, dy);
      if (dist < 1) continue;

      const ux = dx / dist;
      const uy = dy / dist;
      const startPad = a.radius + 1.5;
      const endPad = b.radius + 4;
      const hasArrowSpace = dist > startPad + endPad + 4;

      if (hasArrowSpace) {
        const x1 = a.cx + ux * startPad;
        const y1 = a.cy + uy * startPad;
        const x2 = b.cx - ux * endPad;
        const y2 = b.cy - uy * endPad;
        segParts.push(
          `<line x1="${x1.toFixed(1)}" y1="${y1.toFixed(1)}" x2="${x2.toFixed(1)}" y2="${y2.toFixed(1)}"
                 class="chart-trajectory-line fam-${fam.family}" data-family-tone="${fam.family}"
                 marker-end="${markerUrl}" />`,
        );
      } else {
        segParts.push(
          `<line x1="${a.cx.toFixed(1)}" y1="${a.cy.toFixed(1)}" x2="${b.cx.toFixed(1)}" y2="${b.cy.toFixed(1)}"
                 class="chart-trajectory-line fam-${fam.family}" data-family-tone="${fam.family}" />`,
        );
      }
    }

    const placedTags: RectBox[] = [];
    const tags = fam.points
      .map((pt) => {
        const tag = shortEffortTag(pt.datum.effort);
        if (!tag) return '';
        const estW = estimateTextWidth(tag, 5.8);
        const tagH = 12;
        const offset = pt.radius + 6;
        const nearRight = pt.cx > bounds.right - 36;
        const nearTop = pt.cy < bounds.top + 18;
        const baseDx = nearRight ? -offset : offset;
        const baseAnchor: 'start' | 'end' = nearRight ? 'end' : 'start';
        const baseDy = nearTop ? 14 : -6;
        const altDx = nearRight ? offset : -offset;
        const altAnchor: 'start' | 'end' = nearRight ? 'start' : 'end';

        const candidates: Array<{ dx: number; dy: number; anchor: 'start' | 'end'; bias: number }> = [
          { dx: baseDx, dy: baseDy, anchor: baseAnchor, bias: 0 },
          { dx: baseDx, dy: baseDy + 13, anchor: baseAnchor, bias: 1 },
          { dx: baseDx, dy: baseDy - 13, anchor: baseAnchor, bias: 2 },
          { dx: altDx, dy: baseDy, anchor: altAnchor, bias: 3 },
          { dx: altDx, dy: baseDy + 13, anchor: altAnchor, bias: 4 },
          { dx: altDx, dy: baseDy - 13, anchor: altAnchor, bias: 5 },
        ];

        let best: { tx: number; ty: number; anchor: 'start' | 'end'; box: RectBox; score: number } | null = null;
        for (const c of candidates) {
          const tx = pt.cx + c.dx;
          const ty = pt.cy + c.dy;
          const box: RectBox = {
            x: c.anchor === 'start' ? tx : tx - estW,
            y: ty - 10,
            w: estW,
            h: tagH,
          };
          let overlap = 0;
          for (const b of placedTags) {
            overlap += rectOverlapArea(box, b);
          }
          for (const b of placedLabels) {
            overlap += rectOverlapArea(box, b) * 0.6;
          }
          let oob = 0;
          if (box.x < bounds.left) oob += bounds.left - box.x;
          if (box.x + box.w > bounds.right) oob += box.x + box.w - bounds.right;
          if (box.y < bounds.top) oob += bounds.top - box.y;
          if (box.y + box.h > bounds.bottom) oob += box.y + box.h - bounds.bottom;

          const score = overlap * 100 + oob * 120 + c.bias;
          if (!best || score < best.score) {
            best = { tx, ty, anchor: c.anchor, box, score };
          }
        }
        placedTags.push(best!.box);
        return `<text x="${best!.tx.toFixed(1)}" y="${best!.ty.toFixed(1)}"
                      text-anchor="${best!.anchor}" class="chart-effort-tag fam-${fam.family}">${escapeHtml(tag)}</text>`;
      })
      .join('');

    lineSvgs.push(
      `<g class="chart-trajectory${isActive ? ' is-active' : ''}" data-family="${escapeHtml(fam.key)}" aria-hidden="true">
        ${segParts.join('')}
      </g>`,
    );
    labelSvgs.push(
      `<g class="chart-effort-labels${isActive ? ' is-active' : ''}" data-family="${escapeHtml(fam.key)}" aria-hidden="true">
        ${tags}
      </g>`,
    );
  }

  return { lineSvgs, labelSvgs };
}

function placeSmartLabels<T extends PositionedNode>(
  allPoints: readonly T[],
  candidatesToLabel: readonly T[],
  selectedId: string | null,
  bounds: { left: number; right: number; top: number; bottom: number },
  preferLeftIds?: ReadonlySet<string>,
  forbiddenZones: readonly RectBox[] = [],
  compact = false,
): { placedBoxes: RectBox[]; leaderSvgs: string[]; labelSvgs: string[] } {
  const placedBoxes: RectBox[] = [];
  const leaderSvgs: string[] = [];
  const labelSvgs: string[] = [];
  const charPx = compact ? 5.9 : 6.5;
  const labelH = compact ? 14 : 15;

  for (const pt of candidatesToLabel) {
    const text = pt.displayLabel || pt.datum.short_label || pt.datum.label;
    const estW = estimateTextWidth(text, charPx);
    const gap = pt.radius + 6;
    const preferLeft = preferLeftIds?.has(pt.datum.id) ?? false;

    const ring1 = preferLeft
      ? [
          { dx: -(gap + 3), dy: 4, anchor: 'end' as const, bias: 0, leader: false },
          { dx: -(gap + 3), dy: -9, anchor: 'end' as const, bias: 2, leader: false },
          { dx: -(gap + 3), dy: 15, anchor: 'end' as const, bias: 3, leader: false },
          { dx: gap + 3, dy: 4, anchor: 'start' as const, bias: 6, leader: false },
          { dx: 0, dy: -(gap + 5), anchor: 'middle' as const, bias: 8, leader: false },
          { dx: 0, dy: gap + 12, anchor: 'middle' as const, bias: 9, leader: false },
        ]
      : [
          { dx: gap, dy: 4, anchor: 'start' as const, bias: 0, leader: false },
          { dx: 0, dy: -(gap + 5), anchor: 'middle' as const, bias: 2, leader: false },
          { dx: -gap, dy: 4, anchor: 'end' as const, bias: 3, leader: false },
          { dx: 0, dy: gap + 12, anchor: 'middle' as const, bias: 4, leader: false },
          { dx: gap, dy: -8, anchor: 'start' as const, bias: 6, leader: false },
          { dx: gap, dy: 15, anchor: 'start' as const, bias: 7, leader: false },
          { dx: -gap, dy: -8, anchor: 'end' as const, bias: 8, leader: false },
          { dx: -gap, dy: 15, anchor: 'end' as const, bias: 9, leader: false },
        ];

    // Ring 2 fanned slots with crisp subtle leader lines to clear dense clusters.
    const ring2 = [
      { dx: gap + 16, dy: -16, anchor: 'start' as const, bias: 22, leader: true },
      { dx: gap + 16, dy: 22, anchor: 'start' as const, bias: 23, leader: true },
      { dx: -(gap + 16), dy: -16, anchor: 'end' as const, bias: 24, leader: true },
      { dx: -(gap + 16), dy: 22, anchor: 'end' as const, bias: 25, leader: true },
      { dx: 0, dy: -(gap + 22), anchor: 'middle' as const, bias: 26, leader: true },
      { dx: 0, dy: gap + 28, anchor: 'middle' as const, bias: 27, leader: true },
      { dx: gap + 26, dy: -28, anchor: 'start' as const, bias: 34, leader: true },
      { dx: gap + 26, dy: 34, anchor: 'start' as const, bias: 35, leader: true },
      { dx: -(gap + 26), dy: -28, anchor: 'end' as const, bias: 36, leader: true },
      { dx: -(gap + 26), dy: 34, anchor: 'end' as const, bias: 37, leader: true },
      { dx: gap + 36, dy: 4, anchor: 'start' as const, bias: 40, leader: true },
      { dx: -(gap + 36), dy: 4, anchor: 'end' as const, bias: 41, leader: true },
      { dx: 0, dy: gap + 44, anchor: 'middle' as const, bias: 44, leader: true },
      { dx: 0, dy: -(gap + 38), anchor: 'middle' as const, bias: 45, leader: true },
    ];

    const offsets = [...ring1, ...ring2];

    let best: {
      lx: number;
      ly: number;
      anchor: 'start' | 'middle' | 'end';
      box: RectBox;
      score: number;
      leader: boolean;
    } | null = null;

    for (const c of offsets) {
      const lx = pt.cx + c.dx;
      const ly = pt.cy + c.dy;
      const box: RectBox = {
        x: c.anchor === 'start' ? lx : c.anchor === 'end' ? lx - estW : lx - estW / 2,
        y: ly - (labelH - 3),
        w: estW,
        h: labelH,
      };

      let penalty = c.bias;
      if (box.x < bounds.left) penalty += (bounds.left - box.x) * 140;
      if (box.x + box.w > bounds.right) penalty += (box.x + box.w - bounds.right) * 140;
      if (box.y < bounds.top) penalty += (bounds.top - box.y) * 160;
      if (box.y + box.h > bounds.bottom) penalty += (box.y + box.h - bounds.bottom) * 160;

      const paddedBox: RectBox = {
        x: box.x - 2,
        y: box.y - 2,
        w: box.w + 4,
        h: box.h + 4,
      };

      for (const other of allPoints) {
        const extraHalo = other.datum.id === selectedId ? 6 : other.isFrontier ? 4.5 : 2;
        const r = other.radius + extraHalo;
        const dotBox: RectBox = { x: other.cx - r, y: other.cy - r, w: r * 2, h: r * 2 };
        const area = rectOverlapArea(paddedBox, dotBox);
        if (area > 0) penalty += 2400 + area * 10;
      }

      for (const z of forbiddenZones) {
        const area = rectOverlapArea(paddedBox, z);
        if (area > 0) penalty += 3600 + area * 14;
      }

      for (const placed of placedBoxes) {
        const area = rectOverlapArea(
          { x: box.x - 3, y: box.y - 1.5, w: box.w + 6, h: box.h + 3 },
          placed,
        );
        if (area > 0) penalty += 4600 + area * 18;
      }

      // Penalize leader lines that cross over already placed labels or other dots.
      if (c.leader) {
        const targetX =
          c.anchor === 'start'
            ? box.x - 2
            : c.anchor === 'end'
              ? box.x + box.w + 2
              : box.x + box.w / 2;
        const targetY = box.y + box.h / 2;
        for (const t of [0.25, 0.5, 0.75]) {
          const sx = pt.cx + (targetX - pt.cx) * t;
          const sy = pt.cy + (targetY - pt.cy) * t;
          for (const placed of placedBoxes) {
            if (
              sx >= placed.x - 2 &&
              sx <= placed.x + placed.w + 2 &&
              sy >= placed.y - 2 &&
              sy <= placed.y + placed.h + 2
            ) {
              penalty += 1800;
            }
          }
          for (const other of allPoints) {
            if (other.datum.id === pt.datum.id) continue;
            if (Math.hypot(sx - other.cx, sy - other.cy) < other.radius + 4) {
              penalty += 1400;
            }
          }
        }
      }

      if (!best || penalty < best.score) {
        best = { lx, ly, anchor: c.anchor, box, score: penalty, leader: c.leader };
      }
    }

    const isPriority = pt.datum.id === selectedId || pt.isFrontier || pt.datum.topology !== 'solo';
    const threshold = pt.datum.id === selectedId ? 4500 : isPriority ? 2600 : 1400;
    if (best && best.score < threshold) {
      placedBoxes.push(best.box);
      const idAttr = escapeHtml(pt.datum.id);
      if (best.leader) {
        const targetX =
          best.anchor === 'start'
            ? best.box.x - 2
            : best.anchor === 'end'
              ? best.box.x + best.box.w + 2
              : best.box.x + best.box.w / 2;
        const targetY = best.box.y + best.box.h / 2;
        const dx = targetX - pt.cx;
        const dy = targetY - pt.cy;
        const dist = Math.hypot(dx, dy);
        if (dist > pt.radius + 5) {
          const sx = pt.cx + (dx / dist) * (pt.radius + 3);
          const sy = pt.cy + (dy / dist) * (pt.radius + 3);
          leaderSvgs.push(
            `<line x1="${sx.toFixed(1)}" y1="${sy.toFixed(1)}" x2="${targetX.toFixed(1)}" y2="${targetY.toFixed(1)}"
                   class="chart-leader-line" data-label-for="${idAttr}" aria-hidden="true" />`,
          );
        }
      }
      labelSvgs.push(
        `<text x="${best.lx.toFixed(1)}" y="${best.ly.toFixed(1)}"
               text-anchor="${best.anchor}"
               data-label-for="${idAttr}"
               class="chart-point-label${compact ? ' is-compact' : ''}${pt.isFrontier ? ' is-frontier' : ''}">${escapeHtml(text)}</text>`,
      );
    }
  }

  return { placedBoxes, leaderSvgs, labelSvgs };
}

function prioritizeLabelCandidates<T extends PositionedNode>(
  points: readonly T[],
  families: readonly EffortFamilyGroup<T>[],
  selectedId: string | null,
): T[] {
  const endpointIds = new Set<string>();
  for (const fam of families) {
    if (fam.points.length > 0) {
      endpointIds.add(fam.points[0].datum.id);
      endpointIds.add(fam.points[fam.points.length - 1].datum.id);
    }
  }

  return [...points].sort((a, b) => {
    const scoreOf = (p: T): number =>
      (p.datum.id === selectedId ? 16 : 0) +
      (p.isFrontier ? 8 : 0) +
      (p.datum.topology !== 'solo' ? 4 : 0) +
      (endpointIds.has(p.datum.id) ? 2 : 0);
    const diff = scoreOf(b) - scoreOf(a);
    if (diff !== 0) return diff;
    if (Math.abs(b.datum.y_val - a.datum.y_val) > 1e-6) {
      return b.datum.y_val - a.datum.y_val;
    }
    return a.cx - b.cx;
  });
}

function renderDotNode(
  pt: PositionedNode,
  isSelected: boolean,
  is3DFrontier: boolean,
  ariaLabel: string,
  hitRadiusOverride?: number,
): string {
  const fam = pt.datum.family;
  const stateClass = isSelected
    ? 'is-selected'
    : pt.isFrontier
      ? 'is-frontier'
      : pt.datum.failed
        ? 'is-failed'
        : 'is-other';
  const unpricedClass = pt.isUnpriced ? ' is-unpriced' : '';
  const hitR = hitRadiusOverride ?? Math.max(13, pt.radius + 5);

  const halos: string[] = [];
  if (pt.isFrontier) {
    if (is3DFrontier) {
      halos.push(
        `<circle cx="${pt.cx.toFixed(1)}" cy="${pt.cy.toFixed(1)}" r="${(pt.radius + 4.5).toFixed(1)}" class="chart-halo is-3d-frontier" />`,
      );
      halos.push(
        `<circle cx="${pt.cx.toFixed(1)}" cy="${pt.cy.toFixed(1)}" r="${(pt.radius + 8).toFixed(1)}" class="chart-halo is-3d-frontier is-outer" />`,
      );
    } else {
      halos.push(
        `<circle cx="${pt.cx.toFixed(1)}" cy="${pt.cy.toFixed(1)}" r="${(pt.radius + 4.2).toFixed(1)}" class="chart-halo is-frontier" />`,
      );
    }
  }
  if (isSelected) {
    halos.push(
      `<circle cx="${pt.cx.toFixed(1)}" cy="${pt.cy.toFixed(1)}" r="${(pt.radius + 6.5).toFixed(1)}" class="chart-halo is-selected" />`,
    );
  }

  const timeoutPip = pt.datum.timed_out
    ? `<circle cx="${(pt.cx + pt.radius * 0.78).toFixed(1)}" cy="${(pt.cy - pt.radius * 0.78).toFixed(1)}"
               r="3.2" class="chart-timeout-pip" aria-hidden="true" />`
    : '';

  const familyAttr = pt.familyKey ? ` data-family="${escapeHtml(pt.familyKey)}"` : '';
  const timeoutAttr = pt.datum.timed_out ? ' data-timed-out="true"' : '';

  return `
    <g class="chart-node" tabindex="0" role="button"
       data-datum-id="${escapeHtml(pt.datum.id)}"
       data-family-tone="${fam}"${familyAttr}${timeoutAttr}
       aria-label="${escapeHtml(ariaLabel)}">
      ${halos.join('')}
      <circle cx="${pt.cx.toFixed(1)}" cy="${pt.cy.toFixed(1)}" r="${hitR.toFixed(1)}" fill="transparent" />
      <circle cx="${pt.cx.toFixed(1)}" cy="${pt.cy.toFixed(1)}" r="${pt.radius.toFixed(1)}"
              data-family-tone="${fam}"
              class="chart-dot fam-${fam} ${stateClass}${unpricedClass}" />
      ${timeoutPip}
    </g>`;
}

function positionTooltip(
  stage: HTMLElement,
  tooltip: HTMLElement,
  svgX: number,
  svgY: number,
  viewW: number,
  viewH: number,
  radius: number,
): void {
  const stageRect = stage.getBoundingClientRect();
  if (stageRect.width <= 0 || stageRect.height <= 0) return;
  const xPx = (svgX / viewW) * stageRect.width;
  const yPx = (svgY / viewH) * stageRect.height;

  const tipW = tooltip.offsetWidth || 268;
  const tipH = tooltip.offsetHeight || 128;
  const gap = Math.max(12, (radius / viewW) * stageRect.width + 10);

  let left = xPx + gap;
  if (left + tipW > stageRect.width - 6) {
    left = Math.max(6, xPx - tipW - gap);
  }
  let top = yPx - tipH - 10;
  if (top < 6) {
    top = Math.min(Math.max(6, stageRect.height - tipH - 6), yPx + gap);
  }
  tooltip.style.transform = `translate3d(${Math.round(left)}px, ${Math.round(top)}px, 0)`;
}

function setHoverHighlightState(
  root: HTMLElement,
  datumId: string | null,
  familyKey: string | null,
  fallbackFamilyKey: string | null,
): void {
  const activeFamily = familyKey ?? fallbackFamilyKey;
  root.classList.toggle('has-hover', datumId !== null);

  root.querySelectorAll<SVGGElement>('.chart-node').forEach((el) => {
    const id = el.dataset.datumId ?? '';
    const isMatch = datumId !== null && id === datumId;
    const isSibling =
      datumId !== null && familyKey !== null && el.dataset.family === familyKey;
    el.classList.toggle('is-hovered', isMatch);
    el.classList.toggle('is-hover-sibling', !isMatch && isSibling);
  });

  root.querySelectorAll<SVGElement>('[data-label-for]').forEach((el) => {
    const id = el.dataset.labelFor ?? '';
    el.classList.toggle('is-hovered', datumId !== null && id === datumId);
  });

  root
    .querySelectorAll<SVGGElement>('.chart-trajectory, .chart-effort-labels')
    .forEach((g) => {
      g.classList.toggle('is-active', activeFamily !== null && g.dataset.family === activeFamily);
    });
}

/**
 * Synchronously highlights a datum (and its effort family) inside the rendered chart container.
 * Used when hovering Quick-Pick cards or table rows.
 */
export function highlightChartDatum(container: HTMLElement, datumId: string | null): void {
  // Also support highlighting inside the 3D Scorecard view.
  const scorecardList = container.querySelector<HTMLElement>('.scorecard-list');
  if (scorecardList) {
    scorecardList.classList.toggle('has-hover', datumId !== null);
    scorecardList.querySelectorAll<HTMLElement>('.scorecard-row').forEach((row) => {
      row.classList.toggle('is-hovered', datumId !== null && row.dataset.scId === datumId);
    });
    return;
  }

  const scope = container.querySelector<HTMLElement>('.dual-chart-grid, .chart-stage') ?? container;
  if (!datumId) {
    const selectedNode = scope.querySelector<SVGGElement>('.chart-node .chart-halo.is-selected')?.closest<SVGGElement>('.chart-node');
    const selectedFamily = selectedNode?.dataset.family ?? null;
    setHoverHighlightState(scope, null, null, selectedFamily);
    return;
  }
  const matchingNode = Array.from(scope.querySelectorAll<SVGGElement>('.chart-node')).find(
    (node) => node.dataset.datumId === datumId,
  );
  const familyKey = matchingNode?.dataset.family ?? null;
  setHoverHighlightState(scope, datumId, familyKey, null);
}

function wireChartInteractions<T extends PositionedNode>(
  rootScope: HTMLElement,
  panelScope: HTMLElement,
  nodeMap: Map<string, T>,
  selectedFamilyKey: string | null,
  onShowTooltip: (pt: T) => void,
  onHideTooltip: () => void,
  onSelect: (datum: ChartDatum) => void,
): void {
  panelScope.querySelectorAll<SVGGElement>('.chart-node').forEach((node) => {
    const id = node.dataset.datumId ?? '';
    const pt = nodeMap.get(id);
    if (!pt) return;

    const onEnter = (): void => {
      onShowTooltip(pt);
      setHoverHighlightState(rootScope, pt.datum.id, pt.familyKey, selectedFamilyKey);
    };
    const onLeave = (): void => {
      onHideTooltip();
      setHoverHighlightState(rootScope, null, null, selectedFamilyKey);
    };

    node.addEventListener('pointerenter', onEnter);
    node.addEventListener('pointerleave', onLeave);
    node.addEventListener('focus', onEnter);
    node.addEventListener('blur', onLeave);
    node.addEventListener('click', () => onSelect(pt.datum));
    node.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter' || ev.key === ' ') {
        ev.preventDefault();
        onSelect(pt.datum);
      }
    });
  });
}

function renderEmptyChart(container: HTMLElement, message: string): void {
  container.innerHTML = `<div class="chart-empty"><p>${escapeHtml(message)}</p></div>`;
}

interface SinglePlotBuilt {
  svgHtml: string;
  points: BubblePlotPoint[];
  frontierIds: Set<string>;
  effortFamilyCount: number;
  usedLogScale: boolean;
  pricedCount: number;
  unpricedCount: number;
  excludedNullCostCount: number;
  timedOutCount: number;
  selectedFamilyKey: string | null;
}

function build2DPlotSvg(
  data: readonly ChartDatum[],
  labelMap: ReadonlyMap<string, string>,
  config: {
    xAxis: XAxisMetric;
    xScale: XScaleMode;
    yLabel: string;
    xTitle: string;
    idealCue: string;
    selectedId: string | null;
    showEffortLadders: boolean;
    geom: PlotGeometry;
    sharedYDomain?: YDomain;
    uniformRadius: boolean;
    compactLabels: boolean;
  },
): SinglePlotBuilt | null {
  const valid: Array<{ datum: ChartDatum; xVal: number; yVal: number }> = [];
  let excludedNullCostCount = 0;
  let timedOutCount = 0;
  let pricedCount = 0;
  let unpricedCount = 0;

  for (const datum of data) {
    if (!Number.isFinite(datum.y_val)) continue;
    let xVal: number;
    if (config.xAxis === 'estimated_total_usd') {
      if (!isValidUsd(datum.estimated_total_usd)) {
        excludedNullCostCount += 1;
        continue;
      }
      xVal = datum.estimated_total_usd;
    } else {
      if (!Number.isFinite(datum.wall_seconds) || datum.wall_seconds < 0) continue;
      xVal = datum.wall_seconds;
    }

    if (datum.timed_out) timedOutCount += 1;
    if (isValidUsd(datum.estimated_total_usd)) pricedCount += 1;
    else unpricedCount += 1;
    valid.push({ datum, xVal, yVal: datum.y_val });
  }

  if (valid.length === 0) return null;

  const { geom } = config;
  const frontierIds = computePareto2D(
    valid.map((p) => ({ id: p.datum.id, x: p.xVal, y: p.yVal })),
  );

  let yDomain = config.sharedYDomain;
  if (!yDomain) {
    let minY = Infinity;
    let maxY = -Infinity;
    for (const p of valid) {
      if (p.yVal < minY) minY = p.yVal;
      if (p.yVal > maxY) maxY = p.yVal;
    }
    yDomain = computeAdaptiveYDomain(minY, maxY);
  }

  const scaleY = (val: number): number =>
    geom.pad.top +
    geom.plotH -
    ((val - yDomain.yMin) / (yDomain.yMax - yDomain.yMin)) * geom.plotH;

  const positiveXs = valid.filter((p) => p.xVal > 0).map((p) => p.xVal);
  const usedLogScale = config.xScale === 'log' && positiveXs.length > 0;
  let scaleX: (val: number) => number;
  let xTicks: number[];

  if (usedLogScale) {
    const minPos = Math.min(...positiveXs);
    const maxPos = Math.max(...positiveXs);
    const safeX = (v: number): number => (v > 0 ? v : minPos * 0.5);
    const logVals = valid.map((p) => Math.log10(safeX(p.xVal)));
    const logMinRaw = Math.min(...logVals);
    const logMaxRaw = Math.log10(maxPos);
    const rawSpan = logMaxRaw - logMinRaw;
    const logMin = rawSpan < 0.15 ? logMinRaw - 0.3 : logMinRaw - rawSpan * 0.1;
    const logMax = rawSpan < 0.15 ? logMaxRaw + 0.3 : logMaxRaw + rawSpan * 0.1;

    scaleX = (val: number): number =>
      geom.pad.left + ((Math.log10(safeX(val)) - logMin) / (logMax - logMin)) * geom.plotW;
    xTicks = selectLogTicks(config.xAxis, logMin, logMax, scaleX, geom);
  } else {
    const rawMaxX = Math.max(...valid.map((p) => p.xVal));
    const xMax = niceDomainMax(rawMaxX, config.xAxis === 'estimated_total_usd');
    scaleX = (val: number): number => geom.pad.left + (val / xMax) * geom.plotW;
    const tickCount = geom.viewW < 640 ? 4 : 5;
    xTicks = Array.from({ length: tickCount + 1 }, (_, i) => (xMax / tickCount) * i);
  }

  const radii: number[] = new Array(valid.length).fill(UNIFORM_DOT_R);
  if (config.uniformRadius) {
    for (let i = 0; i < valid.length; i++) {
      radii[i] = frontierIds.has(valid[i].datum.id) ? FRONTIER_DOT_R : UNIFORM_DOT_R;
    }
  } else if (config.xAxis === 'wall_seconds') {
    const pricedIndices: number[] = [];
    const pricedUsdVals: number[] = [];
    for (let i = 0; i < valid.length; i++) {
      const usd = valid[i].datum.estimated_total_usd;
      if (isValidUsd(usd)) {
        pricedIndices.push(i);
        pricedUsdVals.push(usd);
      } else {
        radii[i] = UNPRICED_BUBBLE_R;
      }
    }
    const mapped = computeSqrtRadii(pricedUsdVals, MIN_BUBBLE_R, MAX_BUBBLE_R);
    for (let j = 0; j < pricedIndices.length; j++) {
      radii[pricedIndices[j]] = mapped[j];
    }
  } else {
    const wallVals = valid.map((p) => p.datum.wall_seconds);
    const mapped = computeSqrtRadii(wallVals, MIN_BUBBLE_R, MAX_BUBBLE_R);
    for (let i = 0; i < valid.length; i++) {
      radii[i] = mapped[i];
    }
  }

  const points: BubblePlotPoint[] = valid.map((p, i) => ({
    datum: p.datum,
    displayLabel: labelMap.get(p.datum.id) ?? p.datum.short_label,
    xVal: p.xVal,
    yVal: p.yVal,
    cx: scaleX(p.xVal),
    cy: scaleY(p.yVal),
    radius: radii[i],
    isFrontier: frontierIds.has(p.datum.id),
    isUnpriced: !isValidUsd(p.datum.estimated_total_usd),
    familyKey: null,
  }));

  const effortFamilies = config.showEffortLadders ? groupEffortFamilies(points, 'pareto') : [];
  const selectedFamilyKey =
    (config.selectedId
      ? points.find((p) => p.datum.id === config.selectedId)?.familyKey
      : null) ?? null;

  const frontierLinePts = points
    .filter((p) => p.isFrontier)
    .sort((a, b) => (Math.abs(a.cx - b.cx) > 0.2 ? a.cx - b.cx : a.cy - b.cy));
  const lineCoords: Array<{ cx: number; cy: number }> = [];
  for (const pt of frontierLinePts) {
    const prev = lineCoords[lineCoords.length - 1];
    if (!prev || Math.abs(prev.cx - pt.cx) > 0.5 || Math.abs(prev.cy - pt.cy) > 0.5) {
      lineCoords.push({ cx: pt.cx, cy: pt.cy });
    }
  }
  const frontierPathD =
    lineCoords.length > 1
      ? lineCoords
          .map((c, idx) => `${idx === 0 ? 'M' : 'L'} ${c.cx.toFixed(1)} ${c.cy.toFixed(1)}`)
          .join(' ')
      : '';

  const gridSvg = [
    ...yDomain.ticks.map((t) => {
      const y = scaleY(t).toFixed(1);
      const isCeiling = Math.abs(t - 1.0) < 1e-4;
      const pctDigits = t * 100 === Math.round(t * 100) ? 0 : 1;
      return `
        <line x1="${geom.pad.left}" y1="${y}" x2="${geom.viewW - geom.pad.right}" y2="${y}"
              class="${isCeiling ? 'chart-grid-ceiling' : 'chart-grid-line'}" />
        <text x="${geom.pad.left - 8}" y="${(scaleY(t) + 4).toFixed(1)}"
              text-anchor="end" class="chart-tick">${(t * 100).toFixed(pctDigits)}%</text>`;
    }),
    ...xTicks.map((t) => {
      const x = scaleX(t).toFixed(1);
      return `
        <line x1="${x}" y1="${geom.pad.top}" x2="${x}" y2="${geom.pad.top + geom.plotH}"
              class="chart-grid-vert" />
        <text x="${x}" y="${geom.pad.top + geom.plotH + 19}"
              text-anchor="middle" class="chart-tick">${escapeHtml(formatXTick(t, config.xAxis))}</text>`;
    }),
  ].join('');

  const axisBreakSvg = yDomain.broken
    ? `<g class="chart-axis-break-group" aria-label="纵轴自 ${Math.round(yDomain.yMin * 100)}% 起截断放大">
         <rect x="${geom.pad.left - 7}" y="${geom.pad.top + geom.plotH - 18}" width="14" height="10"
               fill="var(--surface, #fbf7ee)" />
         <text x="${geom.pad.left}" y="${geom.pad.top + geom.plotH - 9}"
               text-anchor="middle" class="chart-axis-break">≈</text>
       </g>`
    : '';

  const idealCueBox: RectBox = {
    x: geom.pad.left + 8,
    y: geom.pad.top + 4,
    w: estimateTextWidth(config.idealCue, 6.0) + 10,
    h: 20,
  };
  const idealCueSvg = config.idealCue
    ? `<g class="chart-ideal-cue" aria-hidden="true">
         <rect x="${idealCueBox.x}" y="${idealCueBox.y}" width="${idealCueBox.w.toFixed(0)}" height="${idealCueBox.h}" rx="3" class="chart-ideal-bg" />
         <text x="${idealCueBox.x + 7}" y="${idealCueBox.y + 14}" class="chart-ideal-text">${escapeHtml(config.idealCue)}</text>
       </g>`
    : '';

  const labelBounds = {
    left: geom.pad.left + 4,
    right: geom.viewW - geom.pad.right - 2,
    top: 8,
    bottom: geom.pad.top + geom.plotH - 4,
  };

  const labeledCandidates = prioritizeLabelCandidates(points, effortFamilies, config.selectedId);
  const { placedBoxes, leaderSvgs, labelSvgs } = placeSmartLabels(
    points,
    labeledCandidates,
    config.selectedId,
    labelBounds,
    undefined,
    config.idealCue ? [idealCueBox] : [],
    config.compactLabels,
  );

  const markerPrefix = `hb-arr-${++chartInstanceSeq}`;
  const { lineSvgs: trajLineSvgs, labelSvgs: trajLabelSvgs } = buildTrajectorySvgs(
    effortFamilies,
    markerPrefix,
    selectedFamilyKey,
    placedBoxes,
    {
      left: geom.pad.left + 2,
      right: geom.viewW - geom.pad.right - 2,
      top: geom.pad.top + 4,
      bottom: geom.pad.top + geom.plotH - 4,
    },
  );

  const orderedDots = [...points].sort((a, b) => {
    const aOrder = (a.datum.id === config.selectedId ? 8 : 0) + (a.isFrontier ? 4 : 0);
    const bOrder = (b.datum.id === config.selectedId ? 8 : 0) + (b.isFrontier ? 4 : 0);
    return aOrder - bOrder;
  });

  const dotsSvg = orderedDots
    .map((pt) => {
      const isSelected = pt.datum.id === config.selectedId;
      const effortNote = pt.datum.effort ? ` (${formatEffortLabel(pt.datum.effort)})` : '';
      const xText =
        config.xAxis === 'wall_seconds'
          ? formatDurationHuman(pt.xVal)
          : formatCostSmart(pt.xVal);
      const ariaLabel = `${pt.datum.label}${effortNote}: ${pt.datum.y_display}, ${xText}`;
      let minDist = Infinity;
      for (const other of points) {
        if (other.datum.id === pt.datum.id) continue;
        const d = Math.hypot(other.cx - pt.cx, other.cy - pt.cy);
        if (d < minDist) minDist = d;
      }
      const adaptiveHitR = Math.max(pt.radius + 1.5, Math.min(13, minDist * 0.48));
      return renderDotNode(pt, isSelected, false, ariaLabel, adaptiveHitR);
    })
    .join('');

  const scaleNote = usedLogScale ? '对数轴' : '线性轴';
  const axisTitleX = `${config.xTitle}（${scaleNote}）`;

  const svgHtml = `
    <svg class="pareto-svg${config.compactLabels ? ' is-dual' : ''}" viewBox="0 0 ${geom.viewW} ${geom.viewH}" role="img"
         aria-label="${escapeHtml(config.yLabel)} 与 ${escapeHtml(config.xTitle)} 帕累托散点图">
      ${buildMarkerDefs(markerPrefix)}
      ${gridSvg}
      <line x1="${geom.pad.left}" y1="${geom.pad.top}" x2="${geom.pad.left}" y2="${geom.pad.top + geom.plotH}" class="chart-axis-line" />
      <line x1="${geom.pad.left}" y1="${geom.pad.top + geom.plotH}" x2="${geom.viewW - geom.pad.right}" y2="${geom.pad.top + geom.plotH}" class="chart-axis-line" />
      ${axisBreakSvg}
      ${idealCueSvg}
      ${trajLineSvgs.join('')}
      ${frontierPathD ? `<path d="${frontierPathD}" fill="none" class="chart-frontier-line" />` : ''}
      ${leaderSvgs.join('')}
      ${labelSvgs.join('')}
      ${dotsSvg}
      ${trajLabelSvgs.join('')}
      <text x="${geom.pad.left + geom.plotW / 2}" y="${geom.viewH - 12}" text-anchor="middle" class="chart-axis-title">
        ${escapeHtml(axisTitleX)}
      </text>
      <text x="16" y="${geom.pad.top + geom.plotH / 2}" text-anchor="middle"
            transform="rotate(-90 16 ${geom.pad.top + geom.plotH / 2})" class="chart-axis-title">
        ${escapeHtml(config.yLabel)}
      </text>
    </svg>`;

  return {
    svgHtml,
    points,
    frontierIds,
    effortFamilyCount: effortFamilies.length,
    usedLogScale,
    pricedCount,
    unpricedCount,
    excludedNullCostCount,
    timedOutCount,
    selectedFamilyKey,
  };
}

function renderTooltipHtml(
  d: ChartDatum,
  yLabel: string,
  statusTags: string[],
): string {
  const famMeta = MODEL_FAMILY_META[d.family];
  const effortPart = d.effort ? ` · ${escapeHtml(formatEffortLabel(d.effort))}` : '';
  const statusPart = statusTags.length > 0 ? ` · ${escapeHtml(statusTags.join(' / '))}` : '';
  const timeoutNote = d.timed_out ? ' (超时部分分)' : '';
  const costText = isValidUsd(d.estimated_total_usd)
    ? formatCostSmart(d.estimated_total_usd)
    : '订阅制 / 未报成本';
  const modelText = formatReadableModelSummary(d.models);
  return `
    <div class="tt-title">${escapeHtml(d.label)}</div>
    <div class="tt-sub">${escapeHtml(famMeta.label)}${effortPart} · ${escapeHtml(formatTopology(d.topology))}${statusPart}</div>
    <div class="tt-models">${escapeHtml(d.harnesses.join(' + '))} · ${escapeHtml(modelText)}</div>
    <div class="tt-metrics">
      <span>${escapeHtml(yLabel)}: <strong>${escapeHtml(d.y_display + timeoutNote)}</strong></span>
      <span>耗时: <strong>${escapeHtml(formatDurationHuman(d.wall_seconds))}</strong></span>
      <span>费用: <strong>${escapeHtml(costText)}</strong></span>
      <span>${escapeHtml(d.secondary_metric)}</span>
    </div>
    <div class="tt-hint">点击查看配方详情与赛道明细</div>
  `;
}

/**
 * Linked Side-by-Side Dual 2D Pareto Charts (Quality vs Speed | Quality vs Cost).
 * Shares the exact same Y-axis scale across both panels and synchronizes hover
 * highlighting + effort trajectories across panels.
 */
export function renderDualParetoCharts(
  container: HTMLElement,
  data: readonly ChartDatum[],
  options: DualParetoOptions,
  onSelect: (datum: ChartDatum) => void,
): ChartRenderResult {
  const validAll = data.filter(
    (d) => Number.isFinite(d.y_val) && Number.isFinite(d.wall_seconds) && d.wall_seconds >= 0,
  );
  const excludedNullYCount = data.filter((d) => !Number.isFinite(d.y_val)).length;

  if (validAll.length === 0) {
    renderEmptyChart(container, options.emptyMessage || '当前筛选条件下没有可绘制的数据点。');
    return {
      frontierIds: new Set(),
      frontierDimension: 'none',
      frontierSpeedIds: new Set(),
      frontierCostIds: new Set(),
      plottedCount: 0,
      pricedCount: 0,
      unpricedCount: 0,
      excludedNullCostCount: 0,
      excludedNullYCount,
      timedOutCount: 0,
      effortFamilyCount: 0,
      usedLogScale: false,
    };
  }

  let minY = Infinity;
  let maxY = -Infinity;
  for (const d of validAll) {
    if (d.y_val < minY) minY = d.y_val;
    if (d.y_val > maxY) maxY = d.y_val;
  }
  const sharedYDomain = computeAdaptiveYDomain(minY, maxY);
  const labelMap = disambiguateChartLabels(validAll);

  const speedTitle = options.isComposite ? '10 题总耗时，越左越快' : '单题耗时，越左越快';
  const costTitle = options.isComposite ? '10 题总费用 USD，越左越省' : '单题费用 USD，越左越省';

  const speedBuilt = build2DPlotSvg(validAll, labelMap, {
    xAxis: 'wall_seconds',
    xScale: options.xScale,
    yLabel: options.yLabel,
    xTitle: speedTitle,
    idealCue: '',
    selectedId: options.selectedId,
    showEffortLadders: options.showEffortLadders,
    geom: DUAL_GEOM,
    sharedYDomain,
    uniformRadius: true,
    compactLabels: true,
  })!;

  const costBuilt = build2DPlotSvg(validAll, labelMap, {
    xAxis: 'estimated_total_usd',
    xScale: options.xScale,
    yLabel: options.yLabel,
    xTitle: costTitle,
    idealCue: '',
    selectedId: options.selectedId,
    showEffortLadders: options.showEffortLadders,
    geom: DUAL_GEOM,
    sharedYDomain,
    uniformRadius: true,
    compactLabels: true,
  });

  const frontierSpeedIds = speedBuilt.frontierIds;
  const frontierCostIds = costBuilt?.frontierIds ?? new Set<string>();
  const unionFrontier = new Set<string>([...frontierSpeedIds, ...frontierCostIds]);
  const unpricedCount = speedBuilt.unpricedCount;
  const pricedCount = speedBuilt.pricedCount;

  const costHeaderNote =
    unpricedCount > 0
      ? `<span class="dual-panel-note"><span class="dual-ideal-inline">★ 左上又准又省</span> · 省略 ${unpricedCount} 个未报成本</span>`
      : `<span class="dual-panel-note"><span class="dual-ideal-inline">★ 左上又准又省</span> · ${pricedCount} 个含完整报价</span>`;

  const costStageHtml = costBuilt
    ? `<div class="chart-stage" data-panel="cost">
         ${costBuilt.svgHtml}
         <div class="chart-tooltip" hidden role="status" aria-live="polite"></div>
       </div>`
    : `<div class="chart-empty chart-empty-compact">
         <p>当前筛选的配方均未上报完整费用（多为订阅制），仅在左侧「质量 vs 耗时」中展示，绝不伪造 $0。</p>
       </div>`;

  container.innerHTML = `
    <div class="dual-chart-grid">
      <div class="dual-chart-pane">
        <div class="dual-pane-head">
          <h3 class="dual-pane-title">质量 vs 耗时</h3>
          <span class="dual-panel-note"><span class="dual-ideal-inline">★ 左上又准又快</span> · ${frontierSpeedIds.size} 个前沿最优</span>
        </div>
        <div class="chart-stage" data-panel="speed">
          ${speedBuilt.svgHtml}
          <div class="chart-tooltip" hidden role="status" aria-live="polite"></div>
        </div>
      </div>
      <div class="dual-chart-pane">
        <div class="dual-pane-head">
          <h3 class="dual-pane-title">质量 vs 费用</h3>
          ${costHeaderNote}
        </div>
        ${costStageHtml}
      </div>
    </div>
  `;

  const gridRoot = container.querySelector<HTMLElement>('.dual-chart-grid')!;
  const speedStage = container.querySelector<HTMLElement>('[data-panel="speed"]')!;
  const speedTooltip = speedStage.querySelector<HTMLElement>('.chart-tooltip')!;
  const speedMap = new Map(speedBuilt.points.map((p) => [p.datum.id, p]));

  const buildStatusTags = (id: string): string[] => {
    const inS = frontierSpeedIds.has(id);
    const inC = frontierCostIds.has(id);
    if (inS && inC) return ['耗时+费用双前沿最优'];
    if (inS) return ['耗时前沿最优'];
    if (inC) return ['费用前沿最优'];
    return [];
  };

  wireChartInteractions(
    gridRoot,
    speedStage,
    speedMap,
    speedBuilt.selectedFamilyKey,
    (pt) => {
      speedTooltip.innerHTML = renderTooltipHtml(pt.datum, options.yLabel, buildStatusTags(pt.datum.id));
      speedTooltip.hidden = false;
      positionTooltip(speedStage, speedTooltip, pt.cx, pt.cy, DUAL_GEOM.viewW, DUAL_GEOM.viewH, pt.radius);
    },
    () => {
      speedTooltip.hidden = true;
    },
    onSelect,
  );

  if (costBuilt) {
    const costStage = container.querySelector<HTMLElement>('[data-panel="cost"]')!;
    const costTooltip = costStage.querySelector<HTMLElement>('.chart-tooltip')!;
    const costMap = new Map(costBuilt.points.map((p) => [p.datum.id, p]));

    wireChartInteractions(
      gridRoot,
      costStage,
      costMap,
      costBuilt.selectedFamilyKey ?? speedBuilt.selectedFamilyKey,
      (pt) => {
        costTooltip.innerHTML = renderTooltipHtml(pt.datum, options.yLabel, buildStatusTags(pt.datum.id));
        costTooltip.hidden = false;
        positionTooltip(costStage, costTooltip, pt.cx, pt.cy, DUAL_GEOM.viewW, DUAL_GEOM.viewH, pt.radius);
      },
      () => {
        costTooltip.hidden = true;
      },
      onSelect,
    );
  }

  return {
    frontierIds: unionFrontier,
    frontierDimension: '2d',
    frontierSpeedIds,
    frontierCostIds,
    plottedCount: speedBuilt.points.length,
    pricedCount,
    unpricedCount,
    excludedNullCostCount: unpricedCount,
    excludedNullYCount,
    timedOutCount: speedBuilt.timedOutCount,
    effortFamilyCount: Math.max(speedBuilt.effortFamilyCount, costBuilt?.effortFamilyCount ?? 0),
    usedLogScale: speedBuilt.usedLogScale || Boolean(costBuilt?.usedLogScale),
  };
}

function sortScorecardRows(rows: ScorecardRow[], sortBy: ScorecardSortKey): ScorecardRow[] {
  return [...rows].sort((a, b) => {
    if (sortBy === 'balance') {
      if (b.balanceScore !== a.balanceScore) return b.balanceScore - a.balanceScore;
      return b.datum.y_val - a.datum.y_val;
    }
    if (sortBy === 'speed') {
      if (a.datum.wall_seconds !== b.datum.wall_seconds) {
        return a.datum.wall_seconds - b.datum.wall_seconds;
      }
      return b.datum.y_val - a.datum.y_val;
    }
    if (sortBy === 'cost') {
      const aHas = isValidUsd(a.datum.estimated_total_usd);
      const bHas = isValidUsd(b.datum.estimated_total_usd);
      if (aHas && bHas) {
        const diff = (a.datum.estimated_total_usd as number) - (b.datum.estimated_total_usd as number);
        if (Math.abs(diff) > 1e-9) return diff;
      } else if (aHas !== bHas) {
        return aHas ? -1 : 1;
      }
      return b.datum.y_val - a.datum.y_val;
    }
    // Default: quality DESC -> wall ASC
    if (Math.abs(b.datum.y_val - a.datum.y_val) > 1e-9) {
      return b.datum.y_val - a.datum.y_val;
    }
    return a.datum.wall_seconds - b.datum.wall_seconds;
  });
}

/**
 * Renders the 3-Dimension Scorecard (Quality / Speed / Cost bars side-by-side)
 * so any visitor can immediately compare all three trade-off axes without reading a ternary diagram.
 */
export function renderScorecardMatrix(
  container: HTMLElement,
  data: readonly ChartDatum[],
  options: ScorecardOptions,
  onSelect: (datum: ChartDatum) => void,
): ChartRenderResult {
  const excludedNullYCount = data.filter((d) => !Number.isFinite(d.y_val)).length;
  const rawRows = computeScorecardRows(data);

  if (rawRows.length === 0) {
    renderEmptyChart(container, options.emptyMessage || '当前筛选条件下没有可展示的三维对比数据。');
    return {
      frontierIds: new Set(),
      frontierDimension: 'none',
      plottedCount: 0,
      pricedCount: 0,
      unpricedCount: 0,
      excludedNullCostCount: 0,
      excludedNullYCount,
      timedOutCount: 0,
      effortFamilyCount: 0,
      usedLogScale: false,
    };
  }

  const sorted = sortScorecardRows(rawRows, options.sortBy);
  const frontier3D = new Set(rawRows.filter((r) => r.isFrontier3D).map((r) => r.datum.id));
  const frontierSpeed = new Set(rawRows.filter((r) => r.isFrontierSpeed).map((r) => r.datum.id));
  const frontierCost = new Set(rawRows.filter((r) => r.isFrontierCost).map((r) => r.datum.id));
  const pricedCount = rawRows.filter((r) => r.costScore !== null).length;
  const unpricedCount = rawRows.length - pricedCount;
  const timedOutCount = rawRows.filter((r) => r.datum.timed_out).length;

  const sortOptions: Array<{ key: ScorecardSortKey; label: string }> = [
    { key: 'quality', label: '按质量排序' },
    { key: 'balance', label: '按三维均衡' },
    { key: 'speed', label: '按速度最快' },
    { key: 'cost', label: '按费用最低' },
  ];

  const rowsHtml = sorted
    .map((row, idx) => {
      const d = row.datum;
      const meta = MODEL_FAMILY_META[d.family] ?? MODEL_FAMILY_META.other;
      const isSelected = options.selectedId === d.id;
      const effortText = d.effort ? ` · ${formatEffortLabel(d.effort)}` : '';
      const frontierCue = row.isFrontier3D
        ? '<span class="sc-frontier-mark is-3d" title="在质量、速度、费用三维均不被全面超越">3D 前沿最优</span>'
        : row.isFrontierSpeed
          ? '<span class="sc-frontier-mark" title="在质量与耗时维度不可被超越">速度前沿</span>'
          : '';
      const costBarHtml =
        row.costScore !== null
          ? `<div class="sc-bar-wrap">
               <div class="sc-bar-track"><div class="sc-bar-fill is-cost" style="width:${row.costScore}%;"></div></div>
               <span class="sc-bar-val tabular">${escapeHtml(formatCostSmart(d.estimated_total_usd))}</span>
             </div>`
          : `<div class="sc-bar-wrap is-unpriced">
               <div class="sc-bar-track is-unpriced"></div>
               <span class="sc-bar-val cell-muted">订阅制/未报</span>
             </div>`;

      const qualityValueText = options.isComposite
        ? formatPct(d.y_val, 1)
        : d.y_display;

      return `
        <button type="button" class="scorecard-row${isSelected ? ' is-selected' : ''}" data-sc-id="${escapeHtml(d.id)}">
          <span class="sc-col-name">
            <span class="sc-rank tabular">${idx + 1}</span>
            <span class="family-dot" style="background-color:var(${meta.cssVar});" aria-hidden="true"></span>
            <span class="sc-name-stack">
              <span class="sc-name-top">
                <span class="sc-recipe-title">${escapeHtml(d.label)}</span>
                ${frontierCue}
              </span>
              <span class="sc-name-sub">${escapeHtml(d.harnesses.join(' + '))}${escapeHtml(effortText)} · ${escapeHtml(formatTopology(d.topology))}</span>
            </span>
          </span>
          <span class="sc-col-bar">
            <span class="sc-mobile-label">质量</span>
            <div class="sc-bar-wrap">
              <div class="sc-bar-track"><div class="sc-bar-fill is-quality" style="width:${row.qualityScore}%;"></div></div>
              <span class="sc-bar-val tabular"><strong>${escapeHtml(qualityValueText)}</strong></span>
            </div>
          </span>
          <span class="sc-col-bar">
            <span class="sc-mobile-label">速度</span>
            <div class="sc-bar-wrap">
              <div class="sc-bar-track"><div class="sc-bar-fill is-speed" style="width:${row.speedScore}%;"></div></div>
              <span class="sc-bar-val tabular">${escapeHtml(formatDurationHuman(d.wall_seconds))}</span>
            </div>
          </span>
          <span class="sc-col-bar">
            <span class="sc-mobile-label">省钱</span>
            ${costBarHtml}
          </span>
        </button>`;
    })
    .join('');

  container.innerHTML = `
    <div class="scorecard-wrap">
      <div class="scorecard-toolbar">
        <div class="segmented" role="group" aria-label="三维能力条排序">
          ${sortOptions
            .map(
              (opt) =>
                `<button type="button" class="segmented-item${options.sortBy === opt.key ? ' is-active' : ''}" data-sc-sort="${opt.key}">${opt.label}</button>`,
            )
            .join('')}
        </div>
        <span class="scorecard-hint">进度条越满越优：质量为真实得分，速度与省钱按当前配方对数位置折算</span>
      </div>
      <div class="scorecard-head" aria-hidden="true">
        <span>配方与工具</span>
        <span>质量（越高越好）</span>
        <span>速度（越快越满）</span>
        <span>省钱（越便宜越满）</span>
      </div>
      <div class="scorecard-list">${rowsHtml}</div>
    </div>
  `;

  const byId = new Map(rawRows.map((r) => [r.datum.id, r.datum]));
  container.querySelectorAll<HTMLButtonElement>('button[data-sc-id]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const datum = byId.get(btn.dataset.scId ?? '');
      if (datum) onSelect(datum);
    });
  });

  container.querySelectorAll<HTMLButtonElement>('button[data-sc-sort]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const next = btn.dataset.scSort as ScorecardSortKey;
      if (options.onSortChange) {
        options.onSortChange(next);
      } else {
        renderScorecardMatrix(container, data, { ...options, sortBy: next }, onSelect);
      }
    });
  });

  return {
    frontierIds: pricedCount > 0 ? frontier3D : frontierSpeed,
    frontierDimension: pricedCount > 0 ? '3d' : '2d',
    frontierSpeedIds: frontierSpeed,
    frontierCostIds: frontierCost,
    plottedCount: rawRows.length,
    pricedCount,
    unpricedCount,
    excludedNullCostCount: 0,
    excludedNullYCount,
    timedOutCount,
    effortFamilyCount: 0,
    usedLogScale: false,
  };
}

export function renderBubbleParetoChart(
  container: HTMLElement,
  data: readonly ChartDatum[],
  options: BubbleParetoOptions,
  onSelect: (datum: ChartDatum) => void,
): ChartRenderResult {
  const excludedNullYCount = data.filter((d) => !Number.isFinite(d.y_val)).length;
  const labelMap = disambiguateChartLabels(data);
  const xTitle =
    options.xAxis === 'wall_seconds'
      ? '总耗时，越左越快'
      : '总费用 USD，越左越省';
  const built = build2DPlotSvg(data, labelMap, {
    xAxis: options.xAxis,
    xScale: options.xScale,
    yLabel: options.yLabel || '得分',
    xTitle,
    idealCue: options.xAxis === 'wall_seconds' ? '★ 又准又快' : '★ 又准又省',
    selectedId: options.selectedId,
    showEffortLadders: options.showEffortLadders,
    geom: SINGLE_GEOM,
    uniformRadius: false,
    compactLabels: false,
  });

  if (!built) {
    const excludedNullCostCount =
      options.xAxis === 'estimated_total_usd'
        ? data.filter((d) => Number.isFinite(d.y_val) && !isValidUsd(d.estimated_total_usd)).length
        : 0;
    renderEmptyChart(container, options.emptyMessage || '当前筛选条件下没有可绘制的数据点。');
    return {
      frontierIds: new Set(),
      frontierDimension: 'none',
      plottedCount: 0,
      pricedCount: 0,
      unpricedCount: 0,
      excludedNullCostCount,
      excludedNullYCount,
      timedOutCount: 0,
      effortFamilyCount: 0,
      usedLogScale: false,
    };
  }

  container.innerHTML = `
    <div class="chart-stage">
      ${built.svgHtml}
      <div class="chart-tooltip" hidden role="status" aria-live="polite"></div>
    </div>
  `;

  const stage = container.querySelector<HTMLElement>('.chart-stage')!;
  const tooltip = container.querySelector<HTMLElement>('.chart-tooltip')!;
  const nodeMap = new Map(built.points.map((p) => [p.datum.id, p]));

  wireChartInteractions(
    stage,
    stage,
    nodeMap,
    built.selectedFamilyKey,
    (pt) => {
      tooltip.innerHTML = renderTooltipHtml(
        pt.datum,
        options.yLabel || '得分',
        pt.isFrontier ? ['2D 帕累托最优'] : [],
      );
      tooltip.hidden = false;
      positionTooltip(stage, tooltip, pt.cx, pt.cy, SINGLE_GEOM.viewW, SINGLE_GEOM.viewH, pt.radius);
    },
    () => {
      tooltip.hidden = true;
    },
    onSelect,
  );

  return {
    frontierIds: built.frontierIds,
    frontierDimension: '2d',
    plottedCount: built.points.length,
    pricedCount: built.pricedCount,
    unpricedCount: built.unpricedCount,
    excludedNullCostCount: built.excludedNullCostCount,
    excludedNullYCount,
    timedOutCount: built.timedOutCount,
    effortFamilyCount: built.effortFamilyCount,
    usedLogScale: built.usedLogScale,
  };
}

function baryToXY(wQ: number, wS: number, wC: number): { x: number; y: number } {
  return {
    x: wQ * TRI_Q.x + wS * TRI_S.x + wC * TRI_C.x,
    y: wQ * TRI_Q.y + wS * TRI_S.y + wC * TRI_C.y,
  };
}

function railTToXY(railT: number): { x: number; y: number } {
  const t = clamp(railT, 0, 1);
  return {
    x: RAIL_S.x + t * (RAIL_Q.x - RAIL_S.x),
    y: RAIL_S.y + t * (RAIL_Q.y - RAIL_S.y),
  };
}

function buildTernaryGridSvg(): string {
  const levels = [0.25, 0.5, 0.75];
  const lines: string[] = [];
  for (const l of levels) {
    const rem = 1 - l;
    const q1 = baryToXY(l, rem, 0);
    const q2 = baryToXY(l, 0, rem);
    lines.push(
      `<line x1="${q1.x.toFixed(1)}" y1="${q1.y.toFixed(1)}" x2="${q2.x.toFixed(1)}" y2="${q2.y.toFixed(1)}" class="ternary-grid" />`,
    );
    const s1 = baryToXY(rem, l, 0);
    const s2 = baryToXY(0, l, rem);
    lines.push(
      `<line x1="${s1.x.toFixed(1)}" y1="${s1.y.toFixed(1)}" x2="${s2.x.toFixed(1)}" y2="${s2.y.toFixed(1)}" class="ternary-grid" />`,
    );
    const c1 = baryToXY(rem, 0, l);
    const c2 = baryToXY(0, rem, l);
    lines.push(
      `<line x1="${c1.x.toFixed(1)}" y1="${c1.y.toFixed(1)}" x2="${c2.x.toFixed(1)}" y2="${c2.y.toFixed(1)}" class="ternary-grid" />`,
    );
  }
  const centroid = baryToXY(1 / 3, 1 / 3, 1 / 3);
  lines.push(
    `<text x="${centroid.x.toFixed(1)}" y="${(centroid.y + 34).toFixed(1)}" text-anchor="middle" class="ternary-zone-hint is-watermark">均衡区</text>`,
  );
  return lines.join('');
}

export function renderTernaryChart(
  container: HTMLElement,
  data: readonly ChartDatum[],
  options: TernaryChartOptions,
  onSelect: (datum: ChartDatum) => void,
): ChartRenderResult {
  const valid: ChartDatum[] = [];
  let excludedNullYCount = 0;
  let timedOutCount = 0;

  for (const datum of data) {
    if (!Number.isFinite(datum.y_val)) {
      excludedNullYCount += 1;
      continue;
    }
    if (!Number.isFinite(datum.wall_seconds) || datum.wall_seconds < 0) continue;
    if (datum.timed_out) timedOutCount += 1;
    valid.push(datum);
  }

  if (valid.length === 0) {
    renderEmptyChart(
      container,
      options.emptyMessage || '当前筛选条件下没有可绘制的不可能三角数据点。',
    );
    return {
      frontierIds: new Set(),
      frontierDimension: 'none',
      plottedCount: 0,
      pricedCount: 0,
      unpricedCount: 0,
      excludedNullCostCount: 0,
      excludedNullYCount,
      timedOutCount: 0,
      effortFamilyCount: 0,
      usedLogScale: false,
    };
  }

  const labelMap = disambiguateChartLabels(valid);
  const datumById = new Map(valid.map((d) => [d.id, d]));
  const layout = computeTernaryCoords(
    valid.map((d) => ({
      id: d.id,
      y: d.y_val,
      wall: d.wall_seconds,
      usd: isValidUsd(d.estimated_total_usd) ? d.estimated_total_usd : null,
    })),
  );

  const pricedPoints: TernaryPlotPoint[] = layout.priced.map((coord) => {
    const datum = datumById.get(coord.id)!;
    const pos = baryToXY(coord.wQ, coord.wS, coord.wC);
    const normStrength = clamp((coord.strength - 0.08) / 0.92, 0, 1);
    const radius = TERNARY_MIN_R + normStrength * (TERNARY_MAX_R - TERNARY_MIN_R);
    return {
      datum,
      displayLabel: labelMap.get(datum.id) ?? datum.short_label,
      zone: 'priced',
      cx: pos.x,
      cy: pos.y,
      radius,
      isFrontier: coord.isFrontier,
      isUnpriced: false,
      familyKey: null,
      wQ: coord.wQ,
      wS: coord.wS,
      wC: coord.wC,
      railT: 0,
      strength: coord.strength,
    };
  });

  const railPoints: TernaryPlotPoint[] = layout.rail.map((coord) => {
    const datum = datumById.get(coord.id)!;
    const pos = railTToXY(coord.railT);
    return {
      datum,
      displayLabel: labelMap.get(datum.id) ?? datum.short_label,
      zone: 'rail',
      cx: pos.x,
      cy: pos.y,
      radius: UNPRICED_BUBBLE_R,
      isFrontier: false,
      isUnpriced: true,
      familyKey: null,
      wQ: coord.qNorm / (coord.qNorm + coord.sNorm || 1),
      wS: coord.sNorm / (coord.qNorm + coord.sNorm || 1),
      wC: 0,
      railT: coord.railT,
      strength: coord.strength,
    };
  });

  const allPoints: TernaryPlotPoint[] = [...pricedPoints, ...railPoints];
  const pricedFamilies = options.showEffortLadders ? groupEffortFamilies(pricedPoints, 'priced') : [];
  const railFamilies = options.showEffortLadders ? groupEffortFamilies(railPoints, 'rail') : [];
  const allFamilies = [...pricedFamilies, ...railFamilies];
  const uniqueEffortFamilyKeys = new Set(allFamilies.map((f) => f.key));

  const selectedFamilyKey =
    (options.selectedId
      ? allPoints.find((p) => p.datum.id === options.selectedId)?.familyKey
      : null) ?? null;

  const railIdSet = new Set(railPoints.map((p) => p.datum.id));
  const forbiddenZones: RectBox[] = [
    { x: TRI_Q.x - 74, y: 14, w: 148, h: 42 },
    { x: TRI_S.x - 68, y: TRI_S.y + 8, w: 120, h: 42 },
    { x: TRI_C.x - 52, y: TRI_C.y + 8, w: 120, h: 42 },
    { x: RAIL_Q.x - 122, y: 14, w: 132, h: 42 },
  ];

  const labeledCandidates = prioritizeLabelCandidates(allPoints, allFamilies, options.selectedId);
  const { placedBoxes, leaderSvgs, labelSvgs } = placeSmartLabels(
    allPoints,
    labeledCandidates,
    options.selectedId,
    { left: 10, right: TERNARY_VIEW_W - 10, top: 8, bottom: TERNARY_VIEW_H - 8 },
    railIdSet,
    forbiddenZones,
    false,
  );

  const markerPrefix = `hb-arr-${++chartInstanceSeq}`;
  const { lineSvgs: trajLineSvgs, labelSvgs: trajLabelSvgs } = buildTrajectorySvgs(
    allFamilies,
    markerPrefix,
    selectedFamilyKey,
    placedBoxes,
    { left: 10, right: TERNARY_VIEW_W - 10, top: 10, bottom: TERNARY_VIEW_H - 10 },
  );

  const orderedDots = [...allPoints].sort((a, b) => {
    const aOrder = (a.datum.id === options.selectedId ? 8 : 0) + (a.isFrontier ? 4 : 0) - a.radius * 0.1;
    const bOrder = (b.datum.id === options.selectedId ? 8 : 0) + (b.isFrontier ? 4 : 0) - b.radius * 0.1;
    return aOrder - bOrder;
  });

  const yLabel = options.yLabel || '得分';
  const dotsSvg = orderedDots
    .map((pt) => {
      const isSelected = pt.datum.id === options.selectedId;
      const effortNote = pt.datum.effort ? ` (${formatEffortLabel(pt.datum.effort)})` : '';
      const zoneNote = pt.zone === 'rail' ? ' 未报成本侧轨' : pt.isFrontier ? ' 3D 帕累托最优' : '';
      const ariaLabel = `${pt.datum.label}${effortNote}${zoneNote}: ${pt.datum.y_display}`;
      return renderDotNode(pt, isSelected, pt.zone === 'priced' && pt.isFrontier, ariaLabel);
    })
    .join('');

  const railMid = railTToXY(0.5);
  const railSvg =
    railPoints.length > 0
      ? `<g class="ternary-rail-group">
           <line x1="${RAIL_S.x.toFixed(1)}" y1="${RAIL_S.y.toFixed(1)}"
                 x2="${RAIL_Q.x.toFixed(1)}" y2="${RAIL_Q.y.toFixed(1)}"
                 class="ternary-rail-line" />
           <line x1="${(RAIL_Q.x - 5).toFixed(1)}" y1="${RAIL_Q.y.toFixed(1)}"
                 x2="${(RAIL_Q.x + 5).toFixed(1)}" y2="${RAIL_Q.y.toFixed(1)}"
                 class="ternary-grid" />
           <line x1="${(railMid.x - 4).toFixed(1)}" y1="${railMid.y.toFixed(1)}"
                 x2="${(railMid.x + 4).toFixed(1)}" y2="${railMid.y.toFixed(1)}"
                 class="ternary-grid" />
           <line x1="${(RAIL_S.x - 5).toFixed(1)}" y1="${RAIL_S.y.toFixed(1)}"
                 x2="${(RAIL_S.x + 5).toFixed(1)}" y2="${RAIL_S.y.toFixed(1)}"
                 class="ternary-grid" />
           <text x="${(RAIL_Q.x - 4).toFixed(1)}" y="31" text-anchor="end" class="ternary-rail-title">订阅/未报成本</text>
           <text x="${(RAIL_Q.x - 4).toFixed(1)}" y="47" text-anchor="end" class="ternary-vertex-sub">仅质×速</text>
           <text x="${(RAIL_Q.x + 16).toFixed(1)}" y="${(RAIL_Q.y + 4).toFixed(1)}" text-anchor="start" class="ternary-rail-end">↑ 偏质</text>
           <text x="${(RAIL_S.x + 16).toFixed(1)}" y="${(RAIL_S.y + 4).toFixed(1)}" text-anchor="start" class="ternary-rail-end">↓ 偏速</text>
         </g>`
      : '';

  const triPointsAttr = `${TRI_Q.x.toFixed(1)},${TRI_Q.y.toFixed(1)} ${TRI_S.x.toFixed(1)},${TRI_S.y.toFixed(1)} ${TRI_C.x.toFixed(1)},${TRI_C.y.toFixed(1)}`;
  const hasPriced = pricedPoints.length > 0;
  const noPricedHint = !hasPriced
    ? `<text x="${TRI_Q.x.toFixed(1)}" y="${(TRI_Q.y + TRI_H * 0.56).toFixed(1)}" text-anchor="middle" class="ternary-zone-hint">当前无报价配方，仅展示左侧订阅制轨</text>`
    : '';

  container.innerHTML = `
    <div class="chart-stage">
      <svg class="pareto-svg ternary-svg" viewBox="0 0 ${TERNARY_VIEW_W} ${TERNARY_VIEW_H}" role="img"
           aria-label="不可能三角图：质量、速度与省钱三元重心权衡">
        ${buildMarkerDefs(markerPrefix)}
        <polygon points="${triPointsAttr}" class="ternary-triangle" />
        ${buildTernaryGridSvg()}
        ${noPricedHint}
        ${railSvg}
        <text x="${TRI_Q.x.toFixed(1)}" y="31" text-anchor="middle" class="ternary-vertex-label">质量</text>
        <text x="${TRI_Q.x.toFixed(1)}" y="47" text-anchor="middle" class="ternary-vertex-sub">得分更高</text>
        <text x="${(TRI_S.x - 8).toFixed(1)}" y="${(TRI_S.y + 24).toFixed(1)}" text-anchor="middle" class="ternary-vertex-label">速度</text>
        <text x="${(TRI_S.x - 8).toFixed(1)}" y="${(TRI_S.y + 40).toFixed(1)}" text-anchor="middle" class="ternary-vertex-sub">耗时更短</text>
        <text x="${(TRI_C.x + 8).toFixed(1)}" y="${(TRI_C.y + 24).toFixed(1)}" text-anchor="middle" class="ternary-vertex-label">省钱</text>
        <text x="${(TRI_C.x + 8).toFixed(1)}" y="${(TRI_C.y + 40).toFixed(1)}" text-anchor="middle" class="ternary-vertex-sub">费用更低</text>
        ${trajLineSvgs.join('')}
        ${leaderSvgs.join('')}
        ${labelSvgs.join('')}
        ${dotsSvg}
        ${trajLabelSvgs.join('')}
      </svg>
      <div class="chart-tooltip" hidden role="status" aria-live="polite"></div>
    </div>
  `;

  const stage = container.querySelector<HTMLElement>('.chart-stage')!;
  const tooltip = container.querySelector<HTMLElement>('.chart-tooltip')!;
  const nodeMap = new Map(allPoints.map((p) => [p.datum.id, p]));

  wireChartInteractions(
    stage,
    stage,
    nodeMap,
    selectedFamilyKey,
    (pt) => {
      const d = pt.datum;
      const famMeta = MODEL_FAMILY_META[d.family];
      const effortPart = d.effort ? ` · ${escapeHtml(formatEffortLabel(d.effort))}` : '';
      const statusPart =
        pt.zone === 'rail'
          ? ' · 未报成本侧轨'
          : pt.isFrontier
            ? ' · 3D 帕累托最优'
            : '';
      const timeoutNote = d.timed_out ? ' (超时部分分)' : '';
      const costText = pt.isUnpriced ? '订阅制 / 未报成本' : formatCostSmart(d.estimated_total_usd);
      const balanceLine =
        pt.zone === 'priced'
          ? `<span>重心倾向: <strong>质 ${Math.round(pt.wQ * 100)}% / 速 ${Math.round(pt.wS * 100)}% / 省 ${Math.round(pt.wC * 100)}%</strong></span>`
          : `<span>侧轨位置: <strong>偏质 ${Math.round(pt.railT * 100)}%</strong></span>`;
      tooltip.innerHTML = `
        <div class="tt-title">${escapeHtml(d.label)}</div>
        <div class="tt-sub">${escapeHtml(famMeta.label)}${effortPart} · ${escapeHtml(formatTopology(d.topology))}${statusPart}</div>
        <div class="tt-models">${escapeHtml(d.harnesses.join(' + '))} · ${escapeHtml(formatReadableModelSummary(d.models))}</div>
        <div class="tt-metrics">
          <span>${escapeHtml(yLabel)}: <strong>${escapeHtml(d.y_display + timeoutNote)}</strong></span>
          <span>耗时: <strong>${escapeHtml(formatDurationHuman(d.wall_seconds))}</strong></span>
          <span>费用: <strong>${escapeHtml(costText)}</strong></span>
          ${balanceLine}
        </div>
        <div class="tt-hint">点击查看配方详情与赛道明细</div>
      `;
      tooltip.hidden = false;
      positionTooltip(stage, tooltip, pt.cx, pt.cy, TERNARY_VIEW_W, TERNARY_VIEW_H, pt.radius);
    },
    () => {
      tooltip.hidden = true;
    },
    onSelect,
  );

  return {
    frontierIds: hasPriced ? layout.frontier3D : new Set<string>(),
    frontierDimension: hasPriced ? '3d' : 'none',
    plottedCount: allPoints.length,
    pricedCount: pricedPoints.length,
    unpricedCount: railPoints.length,
    excludedNullCostCount: 0,
    excludedNullYCount,
    timedOutCount,
    effortFamilyCount: uniqueEffortFamilyKeys.size,
    usedLogScale: false,
  };
}

/**
 * Backward-compatible wrapper delegating to renderBubbleParetoChart.
 */
export function renderParetoChart(
  container: HTMLElement,
  entries: LeaderboardEntry[],
  xAxis: XAxisMetric,
  yAxis: YAxisMetric,
  selectedEntryId: string | null,
  showTrackPrefix: boolean,
  onSelect: (entry: LeaderboardEntry) => void,
): ParetoRenderResult {
  const entryById = new Map(entries.map((e) => [e.entry_id, e]));
  const data: ChartDatum[] = [];
  let excludedNullYCount = 0;

  for (const entry of entries) {
    const datum = entryToChartDatum(entry, yAxis);
    if (!datum) {
      excludedNullYCount += 1;
      continue;
    }
    data.push(datum);
  }

  const res = renderBubbleParetoChart(
    container,
    data,
    {
      xAxis,
      xScale: 'linear',
      yLabel:
        yAxis === 'review_composite'
          ? '审查综合分'
          : yAxis === 'review_f1'
            ? 'Review F1'
            : '通过率',
      selectedId: selectedEntryId,
      showEffortLadders: !showTrackPrefix,
    },
    (datum) => {
      const entry = entryById.get(datum.id);
      if (entry) onSelect(entry);
    },
  );

  return {
    frontierIds: res.frontierIds,
    plottedCount: res.plottedCount,
    excludedNullCostCount: res.excludedNullCostCount,
    excludedNullYCount: res.excludedNullYCount + excludedNullYCount,
    timedOutCount: res.timedOutCount,
    effortFamilyCount: res.effortFamilyCount,
  };
}
