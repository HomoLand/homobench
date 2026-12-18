import {
  escapeHtml,
  formatPct,
  formatSeconds,
  formatUsd,
  getXValue,
  getYValue,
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
}

export interface ParetoRenderResult {
  frontierIds: Set<string>;
  plottedCount: number;
  excludedNullCostCount: number;
  excludedNullYCount: number;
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
  }));

  const frontierLinePts = points
    .filter((p) => p.isFrontier)
    .sort((a, b) => (a.cx !== b.cx ? a.cx - b.cx : a.cy - b.cy));

  // Deduplicate exact x coordinates for clean polyline path
  const linePathCoords: Array<{ cx: number; cy: number }> = [];
  for (const pt of frontierLinePts) {
    const prev = linePathCoords[linePathCoords.length - 1];
    if (!prev || Math.abs(prev.cx - pt.cx) > 0.5 || Math.abs(prev.cy - pt.cy) > 0.5) {
      linePathCoords.push({ cx: pt.cx, cy: pt.cy });
    }
  }

  let frontierPathD = '';
  if (linePathCoords.length > 0) {
    // Extend dashed step-frontier nicely across the chart top-right to emphasize dominance.
    const parts = [`M ${linePathCoords[0].cx.toFixed(1)} ${linePathCoords[0].cy.toFixed(1)}`];
    for (let i = 1; i < linePathCoords.length; i++) {
      parts.push(`L ${linePathCoords[i].cx.toFixed(1)} ${linePathCoords[i].cy.toFixed(1)}`);
    }
    frontierPathD = parts.join(' ');
  }

  // Subtle shaded dominance region above/left of frontier curve isn't meaningful in non-step,
  // instead draw clean horizontal reference line at 100%.
  const yTicks = [0, 0.25, 0.5, 0.75, 1.0];
  const xTickCount = 5;
  const xTicks = Array.from({ length: xTickCount + 1 }, (_, idx) => (xMax / xTickCount) * idx);

  const gridSvg = [
    ...yTicks.map((t) => {
      const y = scaleY(t).toFixed(1);
      const isCeiling = t === 1.0;
      return `
        <line x1="${PAD.left}" y1="${y}" x2="${VIEW_W - PAD.right}" y2="${y}"
              stroke="${isCeiling ? '#CBD5E1' : '#E8ECF0'}" stroke-width="1" />
        <text x="${PAD.left - 10}" y="${(scaleY(t) + 4).toFixed(1)}"
              text-anchor="end" class="chart-tick">${Math.round(t * 100)}%</text>`;
    }),
    ...xTicks.map((t) => {
      const x = scaleX(t).toFixed(1);
      return `
        <line x1="${x}" y1="${PAD.top}" x2="${x}" y2="${PAD.top + PLOT_H}"
              stroke="#F1F5F9" stroke-width="1" />
        <text x="${x}" y="${PAD.top + PLOT_H + 20}"
              text-anchor="middle" class="chart-tick">${escapeHtml(formatXTick(t, xAxis))}</text>`;
    }),
  ].join('');

  // Collision-aware label placement: score candidate boxes against ALL plotted dots AND placed labels.
  const labeledPoints = points
    .filter((p) => p.isFrontier || p.entry.entry_id === selectedEntryId)
    .sort((a, b) => {
      // Place selected point first so it always secures its cleanest slot.
      const aSel = a.entry.entry_id === selectedEntryId ? 1 : 0;
      const bSel = b.entry.entry_id === selectedEntryId ? 1 : 0;
      if (aSel !== bSel) return bSel - aSel;
      return a.cx - b.cx;
    });

  const placedLabels: Array<{ x: number; y: number; w: number; h: number }> = [];
  const labelSvgs: string[] = [];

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

  for (const pt of labeledPoints) {
    const rawName = showTrackPrefix
      ? `${shortTrackCode(pt.entry.track_id)} ${pt.entry.recipe_name}`
      : pt.entry.recipe_name;
    const text = truncateLabel(rawName, 24);
    const estWidth = text.length * 7.2 + 12;
    const h = 17;

    // Candidate offsets around the dot (prefer close, clean above/below/side positions)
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

    let best: { lx: number; ly: number; anchor: 'start' | 'middle' | 'end'; box: { x: number; y: number; w: number; h: number }; score: number } | null = null;

    for (const c of candidates) {
      const lx = pt.cx + c.dx;
      const ly = pt.cy + c.dy;
      const boxLeft =
        c.anchor === 'start' ? lx : c.anchor === 'end' ? lx - estWidth : lx - estWidth / 2;
      const boxRight = boxLeft + estWidth;
      const boxTop = ly - 13;
      const boxBottom = boxTop + h;

      let penalty = c.bias;
      // Strongly penalize leaving chart plot bounds
      if (boxLeft < PAD.left + 2) penalty += (PAD.left + 2 - boxLeft) * 120;
      if (boxRight > VIEW_W - PAD.right - 2) penalty += (boxRight - (VIEW_W - PAD.right - 2)) * 120;
      if (boxTop < 4) penalty += (4 - boxTop) * 140;
      if (boxBottom > PAD.top + PLOT_H - 2) penalty += (boxBottom - (PAD.top + PLOT_H - 2)) * 140;

      // Penalize overlapping ANY plotted dot (with 13px clearance for circle + halo)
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

      // Penalize overlapping previously placed labels
      for (const b of placedLabels) {
        const area = rectOverlapArea(boxLeft - 4, boxTop - 2, boxRight + 4, boxBottom + 2, b.x, b.y, b.x + b.w, b.y + b.h);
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

  // Draw non-frontier first so frontier/selected dots sit cleanly on top.
  const orderedDots = [...points].sort((a, b) => {
    const aScore = (a.entry.entry_id === selectedEntryId ? 4 : 0) + (a.isFrontier ? 2 : 0);
    const bScore = (b.entry.entry_id === selectedEntryId ? 4 : 0) + (b.isFrontier ? 2 : 0);
    return aScore - bScore;
  });

  const dotsSvg = orderedDots
    .map((pt) => {
      const isSelected = pt.entry.entry_id === selectedEntryId;
      const isFailed = pt.entry.failed_calls > 0;
      const fill = isSelected ? '#1D4ED8' : pt.isFrontier ? '#D9381E' : isFailed ? '#94A3B8' : '#334155';
      const stroke = isSelected ? '#FFFFFF' : '#FFFFFF';
      const radius = isSelected ? 7.5 : pt.isFrontier ? 6.5 : 5;
      const halo = isSelected
        ? `<circle cx="${pt.cx.toFixed(1)}" cy="${pt.cy.toFixed(1)}" r="12" fill="#1D4ED8" fill-opacity="0.16" />`
        : pt.isFrontier
          ? `<circle cx="${pt.cx.toFixed(1)}" cy="${pt.cy.toFixed(1)}" r="10.5" fill="#D9381E" fill-opacity="0.12" />`
          : '';
      const ariaLabel = `${pt.entry.recipe_name} on ${shortTrackCode(pt.entry.track_id)}: ${formatPct(pt.yVal)} at ${
        xAxis === 'wall_seconds' ? formatSeconds(pt.xVal) : formatUsd(pt.xVal)
      }`;
      return `
        <g class="chart-node" tabindex="0" role="button"
           data-entry-id="${escapeHtml(pt.entry.entry_id)}"
           aria-label="${escapeHtml(ariaLabel)}">
          ${halo}
          <circle cx="${pt.cx.toFixed(1)}" cy="${pt.cy.toFixed(1)}" r="14" fill="transparent" />
          <circle cx="${pt.cx.toFixed(1)}" cy="${pt.cy.toFixed(1)}" r="${radius}"
                  fill="${fill}" stroke="${stroke}" stroke-width="2" class="chart-dot" />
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
        <line x1="${PAD.left}" y1="${PAD.top}" x2="${PAD.left}" y2="${PAD.top + PLOT_H}" stroke="#94A3B8" stroke-width="1" />
        <line x1="${PAD.left}" y1="${PAD.top + PLOT_H}" x2="${VIEW_W - PAD.right}" y2="${PAD.top + PLOT_H}" stroke="#94A3B8" stroke-width="1" />
        ${
          frontierPathD
            ? `<path d="${frontierPathD}" fill="none" stroke="#D9381E" stroke-width="1.75"
                     stroke-dasharray="5 4" stroke-linejoin="round" stroke-linecap="round" opacity="0.88" />`
            : ''
        }
        ${labelSvgs.join('')}
        ${dotsSvg}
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
        : `Cleanliness ${formatPct(e.score.cleanliness)}`;
    const frontierNote = pt.isFrontier ? ' · Pareto optimal' : '';
    tooltip.innerHTML = `
      <div class="tt-title">${escapeHtml(e.recipe_name)}</div>
      <div class="tt-sub">${escapeHtml(shortTrackCode(e.track_id))} · ${escapeHtml(e.harnesses.join(' + '))} · ${escapeHtml(trustLabel(e.trust_tier))}${frontierNote}</div>
      <div class="tt-models">${escapeHtml(e.models.join(', '))}</div>
      <div class="tt-metrics">
        <span>${escapeHtml(yLabel)}: <strong>${formatPct(pt.yVal)}</strong></span>
        <span>Wall: <strong>${formatSeconds(e.score.wall_seconds)}</strong></span>
        <span>Total USD: <strong>${formatUsd(e.score.estimated_total_usd)}</strong></span>
        <span>${escapeHtml(secondaryMetric)}</span>
      </div>
    `;
    tooltip.hidden = false;

    const stageRect = stage.getBoundingClientRect();
    const xPx = (pt.cx / VIEW_W) * stageRect.width;
    const yPx = (pt.cy / VIEW_H) * stageRect.height;

    const tipWidth = tooltip.offsetWidth || 250;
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

  container.querySelectorAll<SVGGElement>('.chart-node').forEach((node) => {
    const id = node.dataset.entryId ?? '';
    const pt = entryMap.get(id);
    if (!pt) return;

    node.addEventListener('pointerenter', () => showTooltip(pt));
    node.addEventListener('pointerleave', hideTooltip);
    node.addEventListener('focus', () => showTooltip(pt));
    node.addEventListener('blur', hideTooltip);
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
  };
}
