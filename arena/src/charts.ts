import {
  EFFORT_ORDER,
  MODEL_FAMILY_META,
  computePareto2D,
  computeTernaryCoords,
  entryToChartDatum,
  escapeHtml,
  formatPct,
  formatUsd,
} from './data.ts';
import type {
  ChartDatum,
  ChartRenderResult,
  LeaderboardEntry,
  ModelFamily,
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

const PARETO_VIEW_W = 920;
const PARETO_VIEW_H = 380;
const PARETO_PAD = { top: 30, right: 36, bottom: 54, left: 68 };
const PARETO_PLOT_W = PARETO_VIEW_W - PARETO_PAD.left - PARETO_PAD.right;
const PARETO_PLOT_H = PARETO_VIEW_H - PARETO_PAD.top - PARETO_PAD.bottom;

const TERNARY_VIEW_W = 920;
const TERNARY_VIEW_H = 420;
// Equilateral triangle centered right of center to leave clean room for the left unpriced rail.
const TRI_SIDE = 340;
const TRI_H = (TRI_SIDE * Math.sqrt(3)) / 2;
const TRI_Q = { x: 520, y: 66 };
const TRI_S = { x: TRI_Q.x - TRI_SIDE / 2, y: TRI_Q.y + TRI_H };
const TRI_C = { x: TRI_Q.x + TRI_SIDE / 2, y: TRI_Q.y + TRI_H };
// Parallel rail strictly translated left of the Q-S edge (perpendicular distance ~83px).
const RAIL_SHIFT_X = -96;
const RAIL_Q = { x: TRI_Q.x + RAIL_SHIFT_X, y: TRI_Q.y };
const RAIL_S = { x: TRI_S.x + RAIL_SHIFT_X, y: TRI_S.y };

const WALL_LOG_TICKS = [1, 2, 5, 10, 30, 60, 120, 300, 600, 1200, 1800, 3600, 7200, 14400, 28800];
const USD_LOG_TICKS = [0.01, 0.02, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 25, 50, 100, 250, 500];

const MIN_BUBBLE_R = 6;
const MAX_BUBBLE_R = 16;
const UNPRICED_BUBBLE_R = 7.5;
const TERNARY_MIN_R = 6.5;
const TERNARY_MAX_R = 15;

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

function computeAdaptiveYDomain(minY: number, maxY: number): {
  yMin: number;
  yMax: number;
  ticks: number[];
  broken: boolean;
} {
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
): number[] {
  const candidates = xAxis === 'wall_seconds' ? WALL_LOG_TICKS : USD_LOG_TICKS;
  const minVal = Math.pow(10, logMin);
  const maxVal = Math.pow(10, logMax);
  const inRange = candidates.filter((v) => v >= minVal * 0.999 && v <= maxVal * 1.001);

  const pickWithSpacing = (pool: number[], minGapPx: number): number[] => {
    const chosen: number[] = [];
    let lastPx = -Infinity;
    for (const val of pool) {
      const px = scaleX(val);
      if (px < PARETO_PAD.left - 4 || px > PARETO_VIEW_W - PARETO_PAD.right + 4) continue;
      if (px - lastPx >= minGapPx) {
        chosen.push(val);
        lastPx = px;
      }
    }
    return chosen;
  };

  let chosen = pickWithSpacing(inRange, 56);
  if (chosen.length >= 2) return chosen;

  // Fallback for very narrow log spans.
  const span = logMax - logMin;
  const steps = Math.max(2, Math.min(4, Math.floor(PARETO_PLOT_W / 120)));
  const fallback: number[] = [];
  for (let i = 0; i <= steps; i++) {
    const v = Math.pow(10, logMin + (span * i) / steps);
    fallback.push(v);
  }
  chosen = pickWithSpacing(fallback, 56);
  return chosen.length > 0 ? chosen : [Math.pow(10, (logMin + logMax) / 2)];
}

function rectOverlapArea(a: RectBox, b: RectBox): number {
  const ox = Math.max(0, Math.min(a.x + a.w, b.x + b.w) - Math.max(a.x, b.x));
  const oy = Math.max(0, Math.min(a.y + a.h, b.y + b.h) - Math.max(a.y, b.y));
  return ox * oy;
}

function estimateTextWidth(text: string, charPx = 6.9): number {
  let width = 0;
  for (const ch of text) {
    width += ch.charCodeAt(0) > 127 ? charPx * 1.65 : charPx;
  }
  return width + 10;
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
        const estW = estimateTextWidth(tag, 6.2);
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
                      text-anchor="${best!.anchor}" class="chart-effort-tag">${escapeHtml(tag)}</text>`;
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
): { placedBoxes: RectBox[]; labelSvgs: string[] } {
  const placedBoxes: RectBox[] = [];
  const labelSvgs: string[] = [];

  for (const pt of candidatesToLabel) {
    const text = pt.datum.short_label || pt.datum.label;
    const estW = estimateTextWidth(text, 6.7);
    const h = 16;
    const gap = pt.radius + 6;
    const preferLeft = preferLeftIds?.has(pt.datum.id) ?? false;

    const leftGap = gap + 4;
    const offsets = preferLeft
      ? [
          { dx: -leftGap, dy: 4, anchor: 'end' as const, bias: 0 },
          { dx: -leftGap, dy: -leftGap * 0.45, anchor: 'end' as const, bias: 1 },
          { dx: -leftGap, dy: leftGap * 0.75, anchor: 'end' as const, bias: 2 },
          { dx: leftGap, dy: 4, anchor: 'start' as const, bias: 5 },
          { dx: 0, dy: -(leftGap + 5), anchor: 'middle' as const, bias: 6 },
          { dx: 0, dy: leftGap + 12, anchor: 'middle' as const, bias: 7 },
        ]
      : [
          { dx: gap, dy: 4, anchor: 'start' as const, bias: 0 },
          { dx: 0, dy: -(gap + 5), anchor: 'middle' as const, bias: 1 },
          { dx: 0, dy: gap + 12, anchor: 'middle' as const, bias: 2 },
          { dx: -gap, dy: 4, anchor: 'end' as const, bias: 3 },
          { dx: gap, dy: -(gap * 0.55), anchor: 'start' as const, bias: 4 },
          { dx: gap, dy: gap * 0.85, anchor: 'start' as const, bias: 5 },
          { dx: -gap, dy: -(gap * 0.55), anchor: 'end' as const, bias: 6 },
          { dx: -gap, dy: gap * 0.85, anchor: 'end' as const, bias: 7 },
          { dx: 0, dy: gap + 26, anchor: 'middle' as const, bias: 11 },
          { dx: 0, dy: -(gap + 19), anchor: 'middle' as const, bias: 12 },
          { dx: -gap, dy: gap + 22, anchor: 'end' as const, bias: 13 },
          { dx: gap, dy: gap + 22, anchor: 'start' as const, bias: 14 },
        ];

    let best: { lx: number; ly: number; anchor: 'start' | 'middle' | 'end'; box: RectBox; score: number } | null = null;
    for (const c of offsets) {
      const lx = pt.cx + c.dx;
      const ly = pt.cy + c.dy;
      const box: RectBox = {
        x: c.anchor === 'start' ? lx : c.anchor === 'end' ? lx - estW : lx - estW / 2,
        y: ly - 12,
        w: estW,
        h,
      };

      let penalty = c.bias;
      if (box.x < bounds.left) penalty += (bounds.left - box.x) * 120;
      if (box.x + box.w > bounds.right) penalty += (box.x + box.w - bounds.right) * 120;
      if (box.y < bounds.top) penalty += (bounds.top - box.y) * 140;
      if (box.y + box.h > bounds.bottom) penalty += (box.y + box.h - bounds.bottom) * 140;

      const paddedBox: RectBox = {
        x: box.x - 2,
        y: box.y - 2,
        w: box.w + 4,
        h: box.h + 4,
      };

      for (const other of allPoints) {
        const extraHalo =
          other.datum.id === selectedId ? 6 : other.isFrontier ? 4.5 : 2;
        const r = other.radius + extraHalo;
        const dotBox: RectBox = { x: other.cx - r, y: other.cy - r, w: r * 2, h: r * 2 };
        const area = rectOverlapArea(paddedBox, dotBox);
        if (area > 0) penalty += 2400 + area * 8;
      }

      for (const z of forbiddenZones) {
        const area = rectOverlapArea(paddedBox, z);
        if (area > 0) penalty += 3200 + area * 12;
      }

      for (const placed of placedBoxes) {
        const area = rectOverlapArea(
          { x: box.x - 4, y: box.y - 2, w: box.w + 8, h: box.h + 4 },
          placed,
        );
        if (area > 0) penalty += 4200 + area * 14;
      }

      if (!best || penalty < best.score) {
        best = { lx, ly, anchor: c.anchor, box, score: penalty };
      }
    }

    const threshold = pt.datum.id === selectedId ? 9000 : 3800;
    if (best && best.score < threshold) {
      placedBoxes.push(best.box);
      labelSvgs.push(
        `<text x="${best.lx.toFixed(1)}" y="${best.ly.toFixed(1)}"
               text-anchor="${best.anchor}"
               class="chart-point-label${pt.isFrontier ? ' is-frontier' : ''}">${escapeHtml(text)}</text>`,
      );
    }
  }

  return { placedBoxes, labelSvgs };
}

function collectLabeledCandidates<T extends PositionedNode>(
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

  return points
    .filter(
      (pt) =>
        pt.datum.id === selectedId || pt.isFrontier || endpointIds.has(pt.datum.id),
    )
    .sort((a, b) => {
      const aPri = (a.datum.id === selectedId ? 4 : 0) + (a.isFrontier ? 2 : 0);
      const bPri = (b.datum.id === selectedId ? 4 : 0) + (b.isFrontier ? 2 : 0);
      if (aPri !== bPri) return bPri - aPri;
      return a.cx - b.cx;
    });
}

function renderDotNode(
  pt: PositionedNode,
  isSelected: boolean,
  is3DFrontier: boolean,
  ariaLabel: string,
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
  const hitR = Math.max(14, pt.radius + 5);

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
        `<circle cx="${pt.cx.toFixed(1)}" cy="${pt.cy.toFixed(1)}" r="${(pt.radius + 4.5).toFixed(1)}" class="chart-halo is-frontier" />`,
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
               r="3.4" class="chart-timeout-pip" aria-hidden="true" />`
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
  const xPx = (svgX / viewW) * stageRect.width;
  const yPx = (svgY / viewH) * stageRect.height;

  const tipW = tooltip.offsetWidth || 270;
  const tipH = tooltip.offsetHeight || 120;
  const gap = Math.max(14, (radius / viewW) * stageRect.width + 10);

  let left = xPx + gap;
  if (left + tipW > stageRect.width - 8) {
    left = Math.max(8, xPx - tipW - gap);
  }
  let top = yPx - tipH - 12;
  if (top < 6) {
    top = Math.min(stageRect.height - tipH - 6, yPx + gap);
  }
  tooltip.style.transform = `translate3d(${Math.round(left)}px, ${Math.round(top)}px, 0)`;
}

function wireChartInteractions<T extends PositionedNode>(
  container: HTMLElement,
  nodeMap: Map<string, T>,
  selectedFamilyKey: string | null,
  onShowTooltip: (pt: T) => void,
  onHideTooltip: () => void,
  onSelect: (datum: ChartDatum) => void,
): void {
  const setActiveTrajectory = (familyKey: string | null): void => {
    container
      .querySelectorAll<SVGGElement>('.chart-trajectory, .chart-effort-labels')
      .forEach((g) => {
        g.classList.toggle('is-active', familyKey !== null && g.dataset.family === familyKey);
      });
  };

  container.querySelectorAll<SVGGElement>('.chart-node').forEach((node) => {
    const id = node.dataset.datumId ?? '';
    const pt = nodeMap.get(id);
    if (!pt) return;

    const onEnter = (): void => {
      onShowTooltip(pt);
      if (pt.familyKey) {
        setActiveTrajectory(pt.familyKey);
      }
    };
    const onLeave = (): void => {
      onHideTooltip();
      setActiveTrajectory(selectedFamilyKey);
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

export function renderBubbleParetoChart(
  container: HTMLElement,
  data: readonly ChartDatum[],
  options: BubbleParetoOptions,
  onSelect: (datum: ChartDatum) => void,
): ChartRenderResult {
  const valid: Array<{ datum: ChartDatum; xVal: number; yVal: number }> = [];
  let excludedNullCostCount = 0;
  let excludedNullYCount = 0;
  let timedOutCount = 0;
  let pricedCount = 0;
  let unpricedCount = 0;

  for (const datum of data) {
    if (!Number.isFinite(datum.y_val)) {
      excludedNullYCount += 1;
      continue;
    }

    let xVal: number;
    if (options.xAxis === 'estimated_total_usd') {
      if (!isValidUsd(datum.estimated_total_usd)) {
        excludedNullCostCount += 1;
        continue;
      }
      xVal = datum.estimated_total_usd;
    } else {
      if (!Number.isFinite(datum.wall_seconds) || datum.wall_seconds < 0) {
        continue;
      }
      xVal = datum.wall_seconds;
    }

    if (datum.timed_out) timedOutCount += 1;
    if (isValidUsd(datum.estimated_total_usd)) pricedCount += 1;
    else unpricedCount += 1;

    valid.push({ datum, xVal, yVal: datum.y_val });
  }

  if (valid.length === 0) {
    const fallbackMsg =
      options.xAxis === 'estimated_total_usd' && excludedNullCostCount > 0
        ? '当前筛选下没有上报完整成本 (USD) 的配方，无法绘制成本轴。'
        : '当前筛选条件下没有可绘制的数据点。';
    renderEmptyChart(container, options.emptyMessage || fallbackMsg);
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

  const frontierIds = computePareto2D(
    valid.map((p) => ({ id: p.datum.id, x: p.xVal, y: p.yVal })),
  );

  // Adaptive Y-axis domain.
  let minY = Infinity;
  let maxY = -Infinity;
  for (const p of valid) {
    if (p.yVal < minY) minY = p.yVal;
    if (p.yVal > maxY) maxY = p.yVal;
  }
  const yDomain = computeAdaptiveYDomain(minY, maxY);
  const scaleY = (val: number): number =>
    PARETO_PAD.top +
    PARETO_PLOT_H -
    ((val - yDomain.yMin) / (yDomain.yMax - yDomain.yMin)) * PARETO_PLOT_H;

  // Log or linear X-axis domain.
  const positiveXs = valid.filter((p) => p.xVal > 0).map((p) => p.xVal);
  const usedLogScale = options.xScale === 'log' && positiveXs.length > 0;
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
    const logMin = rawSpan < 0.15 ? logMinRaw - 0.3 : logMinRaw - rawSpan * 0.08;
    const logMax = rawSpan < 0.15 ? logMaxRaw + 0.3 : logMaxRaw + rawSpan * 0.08;

    scaleX = (val: number): number =>
      PARETO_PAD.left + ((Math.log10(safeX(val)) - logMin) / (logMax - logMin)) * PARETO_PLOT_W;
    xTicks = selectLogTicks(options.xAxis, logMin, logMax, scaleX);
  } else {
    const rawMaxX = Math.max(...valid.map((p) => p.xVal));
    const xMax = niceDomainMax(rawMaxX, options.xAxis === 'estimated_total_usd');
    scaleX = (val: number): number => PARETO_PAD.left + (val / xMax) * PARETO_PLOT_W;
    xTicks = Array.from({ length: 6 }, (_, i) => (xMax / 5) * i);
  }

  // 3rd dimension bubble radius encoding via sqrt area mapping.
  const radii: number[] = new Array(valid.length).fill(UNPRICED_BUBBLE_R);
  if (options.xAxis === 'wall_seconds') {
    const pricedIndices: number[] = [];
    const pricedUsdVals: number[] = [];
    for (let i = 0; i < valid.length; i++) {
      const usd = valid[i].datum.estimated_total_usd;
      if (isValidUsd(usd)) {
        pricedIndices.push(i);
        pricedUsdVals.push(usd);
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
    xVal: p.xVal,
    yVal: p.yVal,
    cx: scaleX(p.xVal),
    cy: scaleY(p.yVal),
    radius: radii[i],
    isFrontier: frontierIds.has(p.datum.id),
    isUnpriced: !isValidUsd(p.datum.estimated_total_usd),
    familyKey: null,
  }));

  const effortFamilies = options.showEffortLadders
    ? groupEffortFamilies(points, 'pareto')
    : [];
  const selectedFamilyKey =
    (options.selectedId
      ? points.find((p) => p.datum.id === options.selectedId)?.familyKey
      : null) ?? null;

  // Build 2D Pareto frontier curve.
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
        <line x1="${PARETO_PAD.left}" y1="${y}" x2="${PARETO_VIEW_W - PARETO_PAD.right}" y2="${y}"
              class="${isCeiling ? 'chart-grid-ceiling' : 'chart-grid-line'}" />
        <text x="${PARETO_PAD.left - 10}" y="${(scaleY(t) + 4).toFixed(1)}"
              text-anchor="end" class="chart-tick">${(t * 100).toFixed(pctDigits)}%</text>`;
    }),
    ...xTicks.map((t) => {
      const x = scaleX(t).toFixed(1);
      return `
        <line x1="${x}" y1="${PARETO_PAD.top}" x2="${x}" y2="${PARETO_PAD.top + PARETO_PLOT_H}"
              class="chart-grid-vert" />
        <text x="${x}" y="${PARETO_PAD.top + PARETO_PLOT_H + 20}"
              text-anchor="middle" class="chart-tick">${escapeHtml(formatXTick(t, options.xAxis))}</text>`;
    }),
  ].join('');

  const axisBreakSvg = yDomain.broken
    ? `<g class="chart-axis-break-group" aria-label="Y axis scaled from ${Math.round(yDomain.yMin * 100)}%">
         <rect x="${PARETO_PAD.left - 7}" y="${PARETO_PAD.top + PARETO_PLOT_H - 19}" width="14" height="11"
               fill="var(--surface, #fbf7ee)" />
         <text x="${PARETO_PAD.left}" y="${PARETO_PAD.top + PARETO_PLOT_H - 9}"
               text-anchor="middle" class="chart-axis-break">≈</text>
       </g>`
    : '';

  const bounds = {
    left: PARETO_PAD.left + 2,
    right: PARETO_VIEW_W - PARETO_PAD.right - 2,
    top: 6,
    bottom: PARETO_PAD.top + PARETO_PLOT_H - 2,
  };

  const labeledCandidates = collectLabeledCandidates(points, effortFamilies, options.selectedId);
  const { placedBoxes, labelSvgs } = placeSmartLabels(
    points,
    labeledCandidates,
    options.selectedId,
    bounds,
  );

  const markerPrefix = `hb-arr-${++chartInstanceSeq}`;
  const { lineSvgs: trajLineSvgs, labelSvgs: trajLabelSvgs } = buildTrajectorySvgs(
    effortFamilies,
    markerPrefix,
    selectedFamilyKey,
    placedBoxes,
    {
      left: PARETO_PAD.left + 2,
      right: PARETO_VIEW_W - PARETO_PAD.right - 2,
      top: PARETO_PAD.top + 4,
      bottom: PARETO_PAD.top + PARETO_PLOT_H - 4,
    },
  );

  const orderedDots = [...points].sort((a, b) => {
    const aOrder = (a.datum.id === options.selectedId ? 8 : 0) + (a.isFrontier ? 4 : 0) - a.radius * 0.1;
    const bOrder = (b.datum.id === options.selectedId ? 8 : 0) + (b.isFrontier ? 4 : 0) - b.radius * 0.1;
    return aOrder - bOrder;
  });

  const yLabel = options.yLabel || '得分';
  const dotsSvg = orderedDots
    .map((pt) => {
      const isSelected = pt.datum.id === options.selectedId;
      const effortNote = pt.datum.effort ? ` (${pt.datum.effort})` : '';
      const timeoutNote = pt.datum.timed_out ? ' 超时部分分' : '';
      const costNote = pt.isUnpriced ? ' 未报成本' : '';
      const xText =
        options.xAxis === 'wall_seconds'
          ? formatDurationHuman(pt.xVal)
          : formatUsd(pt.xVal);
      const ariaLabel = `${pt.datum.label}${effortNote}: ${pt.datum.y_display}${timeoutNote}${costNote}, ${xText}`;
      return renderDotNode(pt, isSelected, false, ariaLabel);
    })
    .join('');

  const scaleNote = usedLogScale ? '对数轴' : '线性轴';
  const xLabel =
    options.xAxis === 'wall_seconds'
      ? `总耗时 (${scaleNote}，越左越快，气泡面积 = 成本)`
      : `总成本 USD (${scaleNote}，越左越省钱，气泡面积 = 耗时)`;

  container.innerHTML = `
    <div class="chart-stage">
      <svg class="pareto-svg" viewBox="0 0 ${PARETO_VIEW_W} ${PARETO_VIEW_H}" role="img"
           aria-label="帕累托气泡图: ${escapeHtml(yLabel)} vs ${escapeHtml(xLabel)}">
        ${buildMarkerDefs(markerPrefix)}
        ${gridSvg}
        <line x1="${PARETO_PAD.left}" y1="${PARETO_PAD.top}" x2="${PARETO_PAD.left}" y2="${PARETO_PAD.top + PARETO_PLOT_H}" class="chart-axis-line" />
        <line x1="${PARETO_PAD.left}" y1="${PARETO_PAD.top + PARETO_PLOT_H}" x2="${PARETO_VIEW_W - PARETO_PAD.right}" y2="${PARETO_PAD.top + PARETO_PLOT_H}" class="chart-axis-line" />
        ${axisBreakSvg}
        ${trajLineSvgs.join('')}
        ${frontierPathD ? `<path d="${frontierPathD}" fill="none" class="chart-frontier-line" />` : ''}
        ${labelSvgs.join('')}
        ${dotsSvg}
        ${trajLabelSvgs.join('')}
        <text x="${PARETO_PAD.left + PARETO_PLOT_W / 2}" y="${PARETO_VIEW_H - 12}" text-anchor="middle" class="chart-axis-title">
          ${escapeHtml(xLabel)}
        </text>
        <text x="18" y="${PARETO_PAD.top + PARETO_PLOT_H / 2}" text-anchor="middle"
              transform="rotate(-90 18 ${PARETO_PAD.top + PARETO_PLOT_H / 2})" class="chart-axis-title">
          ${escapeHtml(yLabel)}
        </text>
      </svg>
      <div class="chart-tooltip" hidden role="status" aria-live="polite"></div>
    </div>
  `;

  const stage = container.querySelector<HTMLElement>('.chart-stage')!;
  const tooltip = container.querySelector<HTMLElement>('.chart-tooltip')!;
  const nodeMap = new Map(points.map((p) => [p.datum.id, p]));

  wireChartInteractions(
    container,
    nodeMap,
    selectedFamilyKey,
    (pt) => {
      const d = pt.datum;
      const famMeta = MODEL_FAMILY_META[d.family];
      const effortPart = d.effort ? ` · ${escapeHtml(d.effort)}` : '';
      const frontierPart = pt.isFrontier ? ' · 2D 帕累托最优' : '';
      const timeoutNote = d.timed_out ? ' (超时部分分)' : '';
      const costText = pt.isUnpriced ? '未报成本 (订阅制)' : formatUsd(d.estimated_total_usd);
      tooltip.innerHTML = `
        <div class="tt-title">${escapeHtml(d.label)}</div>
        <div class="tt-sub">${escapeHtml(d.subtitle)} · ${escapeHtml(famMeta.label)}${effortPart}${frontierPart}</div>
        <div class="tt-models">${escapeHtml(d.models.join(', '))}</div>
        <div class="tt-metrics">
          <span>${escapeHtml(yLabel)}: <strong>${escapeHtml(d.y_display + timeoutNote)}</strong></span>
          <span>耗时: <strong>${escapeHtml(formatDurationHuman(d.wall_seconds))}</strong></span>
          <span>成本: <strong>${escapeHtml(costText)}</strong></span>
          <span>${escapeHtml(d.secondary_metric)}</span>
        </div>
      `;
      tooltip.hidden = false;
      positionTooltip(stage, tooltip, pt.cx, pt.cy, PARETO_VIEW_W, PARETO_VIEW_H, pt.radius);
    },
    () => {
      tooltip.hidden = true;
    },
    onSelect,
  );

  return {
    frontierIds,
    frontierDimension: '2d',
    plottedCount: points.length,
    pricedCount,
    unpricedCount,
    excludedNullCostCount,
    excludedNullYCount,
    timedOutCount,
    effortFamilyCount: effortFamilies.length,
    usedLogScale,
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
    // Constant Quality line.
    const q1 = baryToXY(l, rem, 0);
    const q2 = baryToXY(l, 0, rem);
    lines.push(
      `<line x1="${q1.x.toFixed(1)}" y1="${q1.y.toFixed(1)}" x2="${q2.x.toFixed(1)}" y2="${q2.y.toFixed(1)}" class="ternary-grid" />`,
    );
    // Constant Speed line.
    const s1 = baryToXY(rem, l, 0);
    const s2 = baryToXY(0, l, rem);
    lines.push(
      `<line x1="${s1.x.toFixed(1)}" y1="${s1.y.toFixed(1)}" x2="${s2.x.toFixed(1)}" y2="${s2.y.toFixed(1)}" class="ternary-grid" />`,
    );
    // Constant Cheap line.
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
    if (!Number.isFinite(datum.wall_seconds) || datum.wall_seconds < 0) {
      continue;
    }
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

  // Strictly separate effort ladders inside the triangle vs along the unpriced rail.
  const pricedFamilies = options.showEffortLadders
    ? groupEffortFamilies(pricedPoints, 'priced')
    : [];
  const railFamilies = options.showEffortLadders
    ? groupEffortFamilies(railPoints, 'rail')
    : [];
  const allFamilies = [...pricedFamilies, ...railFamilies];
  const uniqueEffortFamilyKeys = new Set(allFamilies.map((f) => f.key));

  const selectedFamilyKey =
    (options.selectedId
      ? allPoints.find((p) => p.datum.id === options.selectedId)?.familyKey
      : null) ?? null;

  const railIdSet = new Set(railPoints.map((p) => p.datum.id));
  const forbiddenZones: RectBox[] = [
    // Keep labels clear of the three vertex titles and rail header.
    { x: TRI_Q.x - 74, y: 14, w: 148, h: 42 },
    { x: TRI_S.x - 68, y: TRI_S.y + 8, w: 120, h: 42 },
    { x: TRI_C.x - 52, y: TRI_C.y + 8, w: 120, h: 42 },
    { x: RAIL_Q.x - 122, y: 14, w: 132, h: 42 },
  ];

  const labeledCandidates = collectLabeledCandidates(allPoints, allFamilies, options.selectedId);
  const { placedBoxes, labelSvgs } = placeSmartLabels(
    allPoints,
    labeledCandidates,
    options.selectedId,
    { left: 10, right: TERNARY_VIEW_W - 10, top: 8, bottom: TERNARY_VIEW_H - 8 },
    railIdSet,
    forbiddenZones,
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
      const effortNote = pt.datum.effort ? ` (${pt.datum.effort})` : '';
      const zoneNote = pt.zone === 'rail' ? ' 未报成本侧轨' : pt.isFrontier ? ' 3D 帕累托最优' : '';
      const timeoutNote = pt.datum.timed_out ? ' 超时部分分' : '';
      const ariaLabel = `${pt.datum.label}${effortNote}${zoneNote}: ${pt.datum.y_display}${timeoutNote}`;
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
           aria-label="不可能三角图: 质量、速度与省钱三元重心权衡">
        ${buildMarkerDefs(markerPrefix)}
        <polygon points="${triPointsAttr}" class="ternary-triangle" />
        ${buildTernaryGridSvg()}
        ${noPricedHint}
        ${railSvg}
        <text x="${TRI_Q.x.toFixed(1)}" y="31" text-anchor="middle" class="ternary-vertex-label">质量 Quality</text>
        <text x="${TRI_Q.x.toFixed(1)}" y="47" text-anchor="middle" class="ternary-vertex-sub">高通过率</text>
        <text x="${(TRI_S.x - 8).toFixed(1)}" y="${(TRI_S.y + 24).toFixed(1)}" text-anchor="middle" class="ternary-vertex-label">速度 Speed</text>
        <text x="${(TRI_S.x - 8).toFixed(1)}" y="${(TRI_S.y + 40).toFixed(1)}" text-anchor="middle" class="ternary-vertex-sub">耗时更短</text>
        <text x="${(TRI_C.x + 8).toFixed(1)}" y="${(TRI_C.y + 24).toFixed(1)}" text-anchor="middle" class="ternary-vertex-label">省钱 Cheap</text>
        <text x="${(TRI_C.x + 8).toFixed(1)}" y="${(TRI_C.y + 40).toFixed(1)}" text-anchor="middle" class="ternary-vertex-sub">成本更低</text>
        ${trajLineSvgs.join('')}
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
    container,
    nodeMap,
    selectedFamilyKey,
    (pt) => {
      const d = pt.datum;
      const famMeta = MODEL_FAMILY_META[d.family];
      const effortPart = d.effort ? ` · ${escapeHtml(d.effort)}` : '';
      const statusPart =
        pt.zone === 'rail'
          ? ' · 未报成本侧轨'
          : pt.isFrontier
            ? ' · 3D 帕累托最优'
            : '';
      const timeoutNote = d.timed_out ? ' (超时部分分)' : '';
      const costText = pt.isUnpriced ? '未报成本 (订阅制)' : formatUsd(d.estimated_total_usd);
      const balanceLine =
        pt.zone === 'priced'
          ? `<span>权重: <strong>质 ${Math.round(pt.wQ * 100)}% / 速 ${Math.round(pt.wS * 100)}% / 省 ${Math.round(pt.wC * 100)}%</strong></span>`
          : `<span>侧轨位置: <strong>偏质 ${Math.round(pt.railT * 100)}%</strong></span>`;
      const strengthLine = `<span>综合均衡分: <strong>${formatPct(pt.strength, 0)}</strong></span>`;
      tooltip.innerHTML = `
        <div class="tt-title">${escapeHtml(d.label)}</div>
        <div class="tt-sub">${escapeHtml(d.subtitle)} · ${escapeHtml(famMeta.label)}${effortPart}${statusPart}</div>
        <div class="tt-models">${escapeHtml(d.models.join(', '))}</div>
        <div class="tt-metrics">
          <span>${escapeHtml(yLabel)}: <strong>${escapeHtml(d.y_display + timeoutNote)}</strong></span>
          <span>耗时: <strong>${escapeHtml(formatDurationHuman(d.wall_seconds))}</strong></span>
          <span>成本: <strong>${escapeHtml(costText)}</strong></span>
          ${balanceLine}
          ${strengthLine}
          <span>${escapeHtml(d.secondary_metric)}</span>
        </div>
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
          ? 'Review 综合 (F1+Recall)'
          : yAxis === 'review_f1'
            ? 'Review F1'
            : 'Pass / accuracy',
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
