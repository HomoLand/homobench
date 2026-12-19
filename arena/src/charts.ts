import {
  EFFORT_ORDER,
  escapeHtml,
  formatPassDisplay,
  formatPct,
  formatSeconds,
  formatUsd,
  getEntryBaseModel,
  getEntryEffort,
  getXValue,
  getYValue,
  isTimedOut,
  shortTrackCode,
  trustLabel,
} from './data.ts';
import type { LeaderboardEntry, XAxisMetric, YAxisMetric } from './types.ts';

interface PlotPoint {
  entry: LeaderboardEntry;
  xVal: number;
  yVal: number;
  cx: number;
  cy: number;
  isFrontier: boolean;
  timedOut: boolean;
  effort: string | null;
  familyKey: string | null;
}

export interface ParetoRenderResult {
  frontierIds: Set<string>;
  plottedCount: number;
  excludedNullCostCount: number;
  excludedNullYCount: number;
  timedOutCount: number;
  effortFamilyCount: number;
}

const VIEW_W = 920;
const VIEW_H = 330;
const PAD = { top: 28, right: 32, bottom: 52, left: 66 };
const PLOT_W = VIEW_W - PAD.left - PAD.right;
const PLOT_H = VIEW_H - PAD.top - PAD.bottom;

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

function computeFrontier(points: Array<{ entry: LeaderboardEntry; xVal: number; yVal: number }>): Set<string> {
  // Minimize X, maximize Y.
  const sorted = [...points].sort((a, b) => {
    if (Math.abs(a.xVal - b.xVal) > 1e-9) return a.xVal - b.xVal;
    return b.yVal - a.yVal;
  });

  const frontier = new Set<string>();
  let bestY = -Infinity;
  let i = 0;
  while (i < sorted.length) {
    const xGroup = sorted[i].xVal;
    let groupBestY = -Infinity;
    let j = i;
    while (j < sorted.length && Math.abs(sorted[j].xVal - xGroup) <= 1e-9) {
      if (sorted[j].yVal > groupBestY) groupBestY = sorted[j].yVal;
      j++;
    }
    if (groupBestY >= bestY - 1e-9 && groupBestY > bestY) {
      for (let k = i; k < j; k++) {
        if (Math.abs(sorted[k].yVal - groupBestY) <= 1e-9) {
          frontier.add(sorted[k].entry.entry_id);
        }
      }
      bestY = groupBestY;
    }
    i = j;
  }
  return frontier;
}

function truncateLabel(text: string, maxLen = 22): string {
  if (text.length <= maxLen) return text;
  return `${text.slice(0, maxLen - 1)}...`;
}

function shortEffortTag(effort: string): string {
  if (effort === 'medium') return 'med';
  return effort;
}

function effortRank(effort: string): number {
  return (EFFORT_ORDER as readonly string[]).indexOf(effort);
}

function formatXTick(value: number, xAxis: XAxisMetric): string {
  if (xAxis === 'estimated_total_usd') {
    if (value === 0) return '$0';
    return value < 1 ? `$${value.toFixed(2)}` : `$${value.toFixed(1)}`;
  }
  return `${Math.round(value)}s`;
}

export function renderParetoChart(
  container: HTMLElement,
  entries: LeaderboardEntry[],
  xAxis: XAxisMetric,
  yAxis: YAxisMetric,
  selectedEntryId: string | null,
  showTrackPrefix: boolean,
  onSelect: (entry: LeaderboardEntry) => void,
): ParetoRenderResult {
  const valid: Array<{ entry: LeaderboardEntry; xVal: number; yVal: number }> = [];
  let excludedNullCostCount = 0;
  let excludedNullYCount = 0;
  let timedOutCount = 0;

  for (const entry of entries) {
    const xVal = getXValue(entry, xAxis);
    const yVal = getYValue(entry, yAxis);
    if (xVal === null || xVal === undefined || Number.isNaN(xVal)) {
      if (xAxis === 'estimated_total_usd') excludedNullCostCount++;
      continue;
    }
    if (yVal === null || yVal === undefined || Number.isNaN(yVal)) {
      excludedNullYCount++;
      continue;
    }
    if (isTimedOut(entry)) timedOutCount++;
    valid.push({ entry, xVal, yVal });
  }

  if (valid.length === 0) {
    const reason =
      xAxis === 'estimated_total_usd' && excludedNullCostCount > 0
        ? 'No matching runs report complete token counts for every call, so estimated total USD cannot be plotted.'
        : 'No runs match the current filters for this axis.';
    container.innerHTML = `<div class="chart-empty"><p>${escapeHtml(reason)}</p></div>`;
    return {
      frontierIds: new Set(),
      plottedCount: 0,
      excludedNullCostCount,
      excludedNullYCount,
      timedOutCount,
      effortFamilyCount: 0,
    };
  }

  const frontierIds = computeFrontier(valid);
  const rawMaxX = Math.max(...valid.map((p) => p.xVal));
  const xMin = 0;
  const xMax = niceDomainMax(rawMaxX, xAxis === 'estimated_total_usd');
  const yMin = 0;
  const yMax = 1.05;

  const scaleX = (val: number): number => PAD.left + ((val - xMin) / (xMax - xMin)) * PLOT_W;
  const scaleY = (val: number): number => PAD.top + PLOT_H - ((val - yMin) / (yMax - yMin)) * PLOT_H;

  const points: PlotPoint[] = valid.map((p) => ({
    ...p,
    cx: scaleX(p.xVal),
    cy: scaleY(p.yVal),
    isFrontier: frontierIds.has(p.entry.entry_id),
    timedOut: isTimedOut(p.entry),
    effort: getEntryEffort(p.entry),
    familyKey: null,
  }));

  // Group solo effort-sweep ladders on single-track view only.
  const effortFamilies: Array<{ key: string; points: PlotPoint[] }> = [];
  if (!showTrackPrefix) {
    const grouped = new Map<string, PlotPoint[]>();
    for (const pt of points) {
      if (pt.entry.topology !== 'solo') continue;
      if (!pt.effort || effortRank(pt.effort) < 0) continue;
      const baseModel = getEntryBaseModel(pt.entry);
      if (!baseModel) continue;
      const key = `${pt.entry.harnesses.join('+')}::${baseModel}`;
      const list = grouped.get(key) ?? [];
      list.push(pt);
      grouped.set(key, list);
    }
    for (const [key, list] of grouped.entries()) {
      const distinctEfforts = new Set(list.map((p) => p.effort!));
      if (distinctEfforts.size < 2) continue;
      list.sort((a, b) => {
        const diff = effortRank(a.effort!) - effortRank(b.effort!);
        if (diff !== 0) return diff;
        if (Math.abs(a.xVal - b.xVal) > 1e-9) return a.xVal - b.xVal;
        return a.yVal - b.yVal;
      });
      for (const pt of list) {
        pt.familyKey = key;
      }
      effortFamilies.push({ key, points: list });
    }
  }

  const selectedFamilyKey =
    (selectedEntryId ? points.find((p) => p.entry.entry_id === selectedEntryId)?.familyKey : null) ??
    null;

  const rectOverlapArea = (
    ax1: number,
    ay1: number,
    ax2: number,
    ay2: number,
    bx1: number,
    by1: number,
    bx2: number,
    by2: number,
  ): number => {
    const ox = Math.max(0, Math.min(ax2, bx2) - Math.max(ax1, bx1));
    const oy = Math.max(0, Math.min(ay2, by2) - Math.max(ay1, by1));
    return ox * oy;
  };

  const frontierLinePts = points
    .filter((p) => p.isFrontier)
    .sort((a, b) => (a.cx !== b.cx ? a.cx - b.cx : a.cy - b.cy));

  const linePathCoords: Array<{ cx: number; cy: number }> = [];
  for (const pt of frontierLinePts) {
    const prev = linePathCoords[linePathCoords.length - 1];
    if (!prev || Math.abs(prev.cx - pt.cx) > 0.5 || Math.abs(prev.cy - pt.cy) > 0.5) {
      linePathCoords.push({ cx: pt.cx, cy: pt.cy });
    }
  }

  let frontierPathD = '';
  if (linePathCoords.length > 0) {
    const parts = [`M ${linePathCoords[0].cx.toFixed(1)} ${linePathCoords[0].cy.toFixed(1)}`];
    for (let i = 1; i < linePathCoords.length; i++) {
      parts.push(`L ${linePathCoords[i].cx.toFixed(1)} ${linePathCoords[i].cy.toFixed(1)}`);
    }
    frontierPathD = parts.join(' ');
  }

  const yTicks = [0, 0.25, 0.5, 0.75, 1.0];
  const xTickCount = 5;
  const xTicks = Array.from({ length: xTickCount + 1 }, (_, idx) => (xMax / xTickCount) * idx);

  const gridSvg = [
    ...yTicks.map((t) => {
      const y = scaleY(t).toFixed(1);
      const isCeiling = t === 1.0;
      return `
        <line x1="${PAD.left}" y1="${y}" x2="${VIEW_W - PAD.right}" y2="${y}"
              class="${isCeiling ? 'chart-grid-ceiling' : 'chart-grid-line'}" />
        <text x="${PAD.left - 10}" y="${(scaleY(t) + 4).toFixed(1)}"
              text-anchor="end" class="chart-tick">${Math.round(t * 100)}%</text>`;
    }),
    ...xTicks.map((t) => {
      const x = scaleX(t).toFixed(1);
      return `
        <line x1="${x}" y1="${PAD.top}" x2="${x}" y2="${PAD.top + PLOT_H}"
              class="chart-grid-vert" />
        <text x="${x}" y="${PAD.top + PLOT_H + 20}"
              text-anchor="middle" class="chart-tick">${escapeHtml(formatXTick(t, xAxis))}</text>`;
    }),
  ].join('');

  const labeledPoints = points
    .filter((p) => p.isFrontier || p.entry.entry_id === selectedEntryId)
    .sort((a, b) => {
      const aSel = a.entry.entry_id === selectedEntryId ? 1 : 0;
      const bSel = b.entry.entry_id === selectedEntryId ? 1 : 0;
      if (aSel !== bSel) return bSel - aSel;
      return a.cx - b.cx;
    });

  const placedLabels: Array<{ x: number; y: number; w: number; h: number }> = [];
  const labelSvgs: string[] = [];

  for (const pt of labeledPoints) {
    const rawName = showTrackPrefix
      ? `${shortTrackCode(pt.entry.track_id)} ${pt.entry.recipe_name}`
      : pt.entry.recipe_name;
    const text = truncateLabel(rawName, 24);
    const estWidth = text.length * 7.2 + 12;
    const h = 17;

    const candidates = [
      { dx: 12, dy: 4, anchor: 'start' as const, bias: 0 },
      { dx: 0, dy: -16, anchor: 'middle' as const, bias: 1 },
      { dx: 0, dy: 25, anchor: 'middle' as const, bias: 2 },
      { dx: 12, dy: -12, anchor: 'start' as const, bias: 3 },
      { dx: 12, dy: 21, anchor: 'start' as const, bias: 4 },
      { dx: -12, dy: 4, anchor: 'end' as const, bias: 5 },
      { dx: -12, dy: 21, anchor: 'end' as const, bias: 6 },
      { dx: -12, dy: -12, anchor: 'end' as const, bias: 7 },
      { dx: 0, dy: 40, anchor: 'middle' as const, bias: 10 },
      { dx: -12, dy: 38, anchor: 'end' as const, bias: 11 },
      { dx: 12, dy: 38, anchor: 'start' as const, bias: 12 },
      { dx: 0, dy: -28, anchor: 'middle' as const, bias: 13 },
    ];

    let best: {
      lx: number;
      ly: number;
      anchor: 'start' | 'middle' | 'end';
      box: { x: number; y: number; w: number; h: number };
      score: number;
    } | null = null;

    for (const c of candidates) {
      const lx = pt.cx + c.dx;
      const ly = pt.cy + c.dy;
      const boxLeft =
        c.anchor === 'start' ? lx : c.anchor === 'end' ? lx - estWidth : lx - estWidth / 2;
      const boxRight = boxLeft + estWidth;
      const boxTop = ly - 13;
      const boxBottom = boxTop + h;

      let penalty = c.bias;
      if (boxLeft < PAD.left + 2) penalty += (PAD.left + 2 - boxLeft) * 120;
      if (boxRight > VIEW_W - PAD.right - 2) penalty += (boxRight - (VIEW_W - PAD.right - 2)) * 120;
      if (boxTop < 4) penalty += (4 - boxTop) * 140;
      if (boxBottom > PAD.top + PLOT_H - 2) penalty += (boxBottom - (PAD.top + PLOT_H - 2)) * 140;

      for (const other of points) {
        const dotR = other.entry.entry_id === selectedEntryId ? 15 : other.isFrontier ? 13 : 11;
        const area = rectOverlapArea(
          boxLeft - 2,
          boxTop - 2,
          boxRight + 2,
          boxBottom + 2,
          other.cx - dotR,
          other.cy - dotR,
          other.cx + dotR,
          other.cy + dotR,
        );
        if (area > 0) penalty += 2500 + area * 8;
      }

      for (const b of placedLabels) {
        const area = rectOverlapArea(
          boxLeft - 4,
          boxTop - 2,
          boxRight + 4,
          boxBottom + 2,
          b.x,
          b.y,
          b.x + b.w,
          b.y + b.h,
        );
        if (area > 0) penalty += 4000 + area * 12;
      }

      if (!best || penalty < best.score) {
        best = {
          lx,
          ly,
          anchor: c.anchor,
          box: { x: boxLeft, y: boxTop, w: estWidth, h },
          score: penalty,
        };
      }
    }

    if (best && best.score < 3500) {
      placedLabels.push(best.box);
      labelSvgs.push(
        `<text x="${best.lx.toFixed(1)}" y="${best.ly.toFixed(1)}"
               text-anchor="${best.anchor}"
               class="chart-point-label${pt.isFrontier ? ' is-frontier' : ''}">${escapeHtml(text)}</text>`,
      );
    }
  }

  const trajectorySvgs: string[] = [];
  const trajectoryLabelSvgs: string[] = [];
  for (const fam of effortFamilies) {
    const parts = [`M ${fam.points[0].cx.toFixed(1)} ${fam.points[0].cy.toFixed(1)}`];
    for (let i = 1; i < fam.points.length; i++) {
      parts.push(`L ${fam.points[i].cx.toFixed(1)} ${fam.points[i].cy.toFixed(1)}`);
    }
    const isActive = fam.key === selectedFamilyKey;
    const placedTags: Array<{ x: number; y: number; w: number; h: number }> = [];
    const tags = fam.points
      .map((pt) => {
        const label = shortEffortTag(pt.effort!);
        const estWidth = label.length * 6.8 + 4;
        const tagH = 12;
        const nearRight = pt.cx > VIEW_W - PAD.right - 40;
        const nearTop = pt.cy < PAD.top + 16;
        const baseDx = nearRight ? -10 : 9;
        const baseAnchor: 'start' | 'end' = nearRight ? 'end' : 'start';
        const baseDy = nearTop ? 16 : -8;
        const altDx = nearRight ? 9 : -10;
        const altAnchor: 'start' | 'end' = nearRight ? 'start' : 'end';

        const candidates: Array<{ dx: number; dy: number; anchor: 'start' | 'end'; bias: number }> = [
          { dx: baseDx, dy: baseDy, anchor: baseAnchor, bias: 0 },
          { dx: baseDx, dy: baseDy + 13, anchor: baseAnchor, bias: 1 },
          { dx: baseDx, dy: baseDy - 13, anchor: baseAnchor, bias: 2 },
          { dx: altDx, dy: baseDy, anchor: altAnchor, bias: 3 },
          { dx: altDx, dy: baseDy + 13, anchor: altAnchor, bias: 4 },
          { dx: altDx, dy: baseDy - 13, anchor: altAnchor, bias: 5 },
        ];

        let best: {
          tx: number;
          ty: number;
          anchor: 'start' | 'end';
          box: { x: number; y: number; w: number; h: number };
          score: number;
        } | null = null;

        for (const c of candidates) {
          const tx = pt.cx + c.dx;
          const ty = pt.cy + c.dy;
          const boxLeft = c.anchor === 'start' ? tx : tx - estWidth;
          const boxRight = boxLeft + estWidth;
          const boxTop = ty - 10;
          const boxBottom = boxTop + tagH;

          let overlap = 0;
          for (const b of placedTags) {
            overlap += rectOverlapArea(
              boxLeft - 2,
              boxTop - 1,
              boxRight + 2,
              boxBottom + 1,
              b.x,
              b.y,
              b.x + b.w,
              b.y + b.h,
            );
          }
          for (const b of placedLabels) {
            overlap +=
              rectOverlapArea(
                boxLeft - 2,
                boxTop - 1,
                boxRight + 2,
                boxBottom + 1,
                b.x,
                b.y,
                b.x + b.w,
                b.y + b.h,
              ) * 0.6;
          }

          let oob = 0;
          if (boxLeft < PAD.left + 2) oob += PAD.left + 2 - boxLeft;
          if (boxRight > VIEW_W - PAD.right - 2) oob += boxRight - (VIEW_W - PAD.right - 2);
          if (boxTop < PAD.top + 8) oob += PAD.top + 8 - boxTop;
          if (boxBottom > PAD.top + PLOT_H - 4) oob += boxBottom - (PAD.top + PLOT_H - 4);

          const score = overlap * 100 + oob * 120 + c.bias;
          if (!best || score < best.score) {
            best = {
              tx,
              ty,
              anchor: c.anchor,
              box: { x: boxLeft, y: boxTop, w: estWidth, h: tagH },
              score,
            };
          }
        }

        placedTags.push(best!.box);
        return `<text x="${best!.tx.toFixed(1)}" y="${best!.ty.toFixed(1)}" text-anchor="${best!.anchor}" class="chart-effort-tag">${escapeHtml(label)}</text>`;
      })
      .join('');
    trajectorySvgs.push(
      `<g class="chart-trajectory${isActive ? ' is-active' : ''}" data-family="${escapeHtml(fam.key)}" aria-hidden="true">
        <path d="${parts.join(' ')}" fill="none" class="chart-trajectory-line" />
      </g>`,
    );
    trajectoryLabelSvgs.push(
      `<g class="chart-effort-labels${isActive ? ' is-active' : ''}" data-family="${escapeHtml(fam.key)}" aria-hidden="true">
        ${tags}
      </g>`,
    );
  }

  const orderedDots = [...points].sort((a, b) => {
    const aScore = (a.entry.entry_id === selectedEntryId ? 4 : 0) + (a.isFrontier ? 2 : 0);
    const bScore = (b.entry.entry_id === selectedEntryId ? 4 : 0) + (b.isFrontier ? 2 : 0);
    return aScore - bScore;
  });

  const dotsSvg = orderedDots
    .map((pt) => {
      const isSelected = pt.entry.entry_id === selectedEntryId;
      const isFailed = pt.entry.failed_calls > 0;
      const radius = isSelected ? 7.5 : pt.isFrontier ? 6.5 : pt.timedOut ? 6 : 5;
      const stateClass = isSelected
        ? 'is-selected'
        : pt.isFrontier
          ? 'is-frontier'
          : isFailed
            ? 'is-failed'
            : 'is-other';
      const timeoutClass = pt.timedOut ? ' is-timeout' : '';
      const halo = isSelected
        ? `<circle cx="${pt.cx.toFixed(1)}" cy="${pt.cy.toFixed(1)}" r="12.5" class="chart-halo is-selected" />`
        : pt.isFrontier
          ? `<circle cx="${pt.cx.toFixed(1)}" cy="${pt.cy.toFixed(1)}" r="10.5" class="chart-halo is-frontier" />`
          : '';
      const timeoutNote = pt.timedOut ? ' (timeout partial)' : '';
      const effortNote = pt.effort ? ` (${pt.effort} effort)` : '';
      const ariaLabel = `${pt.entry.recipe_name}${effortNote} on ${shortTrackCode(pt.entry.track_id)}: ${formatPassDisplay(pt.entry)}${timeoutNote} at ${
        xAxis === 'wall_seconds' ? formatSeconds(pt.xVal) : formatUsd(pt.xVal)
      }`;
      const familyAttr = pt.familyKey ? ` data-family="${escapeHtml(pt.familyKey)}"` : '';
      return `
        <g class="chart-node" tabindex="0" role="button"
           data-entry-id="${escapeHtml(pt.entry.entry_id)}"${familyAttr}
           aria-label="${escapeHtml(ariaLabel)}">
          ${halo}
          <circle cx="${pt.cx.toFixed(1)}" cy="${pt.cy.toFixed(1)}" r="14" fill="transparent" />
          <circle cx="${pt.cx.toFixed(1)}" cy="${pt.cy.toFixed(1)}" r="${radius}"
                  class="chart-dot ${stateClass}${timeoutClass}" />
        </g>`;
    })
    .join('');

  const xLabel =
    xAxis === 'wall_seconds'
      ? 'Wall clock seconds (lower is faster)'
      : 'Estimated total USD (lower is cheaper)';
  const yLabel = yAxis === 'review_f1' ? 'Review F1' : 'Pass / accuracy';

  container.innerHTML = `
    <div class="chart-stage">
      <svg class="pareto-svg" viewBox="0 0 ${VIEW_W} ${VIEW_H}" role="img"
           aria-label="Pareto frontier scatter plot comparing ${escapeHtml(yLabel)} against ${escapeHtml(xLabel)}">
        ${gridSvg}
        <line x1="${PAD.left}" y1="${PAD.top}" x2="${PAD.left}" y2="${PAD.top + PLOT_H}" class="chart-axis-line" />
        <line x1="${PAD.left}" y1="${PAD.top + PLOT_H}" x2="${VIEW_W - PAD.right}" y2="${PAD.top + PLOT_H}" class="chart-axis-line" />
        ${trajectorySvgs.join('')}
        ${
          frontierPathD
            ? `<path d="${frontierPathD}" fill="none" class="chart-frontier-line" />`
            : ''
        }
        ${labelSvgs.join('')}
        ${dotsSvg}
        ${trajectoryLabelSvgs.join('')}
        <text x="${PAD.left + PLOT_W / 2}" y="${VIEW_H - 12}" text-anchor="middle" class="chart-axis-title">
          ${escapeHtml(xLabel)}
        </text>
        <text x="18" y="${PAD.top + PLOT_H / 2}" text-anchor="middle"
              transform="rotate(-90 18 ${PAD.top + PLOT_H / 2})" class="chart-axis-title">
          ${escapeHtml(yLabel)}
        </text>
      </svg>
      <div class="chart-tooltip" hidden role="status" aria-live="polite"></div>
    </div>
  `;

  const stage = container.querySelector<HTMLElement>('.chart-stage')!;
  const tooltip = container.querySelector<HTMLElement>('.chart-tooltip')!;
  const entryMap = new Map(points.map((p) => [p.entry.entry_id, p]));

  const showTooltip = (pt: PlotPoint): void => {
    const e = pt.entry;
    const secondaryMetric =
      e.track_kind === 'review'
        ? `F1 ${formatPct(e.score.review_f1)} / Recall ${formatPct(e.score.finding_recall)}`
        : e.track_kind === 'turing'
          ? `Anti-slop ${formatPct(e.score.turing_anti_slop)}`
          : `Cleanliness ${formatPct(e.score.cleanliness)}`;
    const frontierNote = pt.isFrontier ? ' · Pareto optimal' : '';
    const effortPart = pt.effort ? ` · ${escapeHtml(pt.effort)}` : '';
    const timeoutNote = pt.timedOut ? ' (timeout)' : '';
    const primaryScoreText =
      yAxis === 'review_f1' ? formatPct(pt.yVal) : `${formatPassDisplay(e)}${timeoutNote}`;
    tooltip.innerHTML = `
      <div class="tt-title">${escapeHtml(e.recipe_name)}</div>
      <div class="tt-sub">${escapeHtml(shortTrackCode(e.track_id))} · ${escapeHtml(e.harnesses.join(' + '))}${effortPart} · ${escapeHtml(trustLabel(e.trust_tier))}${frontierNote}</div>
      <div class="tt-models">${escapeHtml(e.models.join(', '))}</div>
      <div class="tt-metrics">
        <span>${escapeHtml(yLabel)}: <strong>${escapeHtml(primaryScoreText)}</strong></span>
        <span>Wall: <strong>${formatSeconds(e.score.wall_seconds)}</strong></span>
        <span>Total USD: <strong>${formatUsd(e.score.estimated_total_usd)}</strong></span>
        <span>${escapeHtml(secondaryMetric)}</span>
      </div>
    `;
    tooltip.hidden = false;

    const stageRect = stage.getBoundingClientRect();
    const xPx = (pt.cx / VIEW_W) * stageRect.width;
    const yPx = (pt.cy / VIEW_H) * stageRect.height;

    const tipWidth = tooltip.offsetWidth || 260;
    const tipHeight = tooltip.offsetHeight || 110;
    let left = xPx + 14;
    if (left + tipWidth > stageRect.width - 8) {
      left = Math.max(8, xPx - tipWidth - 14);
    }
    let top = yPx - tipHeight - 12;
    if (top < 6) {
      top = Math.min(stageRect.height - tipHeight - 6, yPx + 16);
    }

    tooltip.style.transform = `translate3d(${Math.round(left)}px, ${Math.round(top)}px, 0)`;
  };

  const hideTooltip = (): void => {
    tooltip.hidden = true;
  };

  const setActiveTrajectory = (familyKey: string | null): void => {
    container
      .querySelectorAll<SVGGElement>('.chart-trajectory, .chart-effort-labels')
      .forEach((g) => {
        g.classList.toggle('is-active', familyKey !== null && g.dataset.family === familyKey);
      });
  };

  container.querySelectorAll<SVGGElement>('.chart-node').forEach((node) => {
    const id = node.dataset.entryId ?? '';
    const pt = entryMap.get(id);
    if (!pt) return;

    const onEnter = (): void => {
      showTooltip(pt);
      if (pt.familyKey) {
        setActiveTrajectory(pt.familyKey);
      }
    };
    const onLeave = (): void => {
      hideTooltip();
      setActiveTrajectory(selectedFamilyKey);
    };

    node.addEventListener('pointerenter', onEnter);
    node.addEventListener('pointerleave', onLeave);
    node.addEventListener('focus', onEnter);
    node.addEventListener('blur', onLeave);
    node.addEventListener('click', () => onSelect(pt.entry));
    node.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter' || ev.key === ' ') {
        ev.preventDefault();
        onSelect(pt.entry);
      }
    });
  });

  return {
    frontierIds,
    plottedCount: points.length,
    excludedNullCostCount,
    excludedNullYCount,
    timedOutCount,
    effortFamilyCount: effortFamilies.length,
  };
}
