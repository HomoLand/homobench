import { escapeHtml, formatNumber, formatSeconds } from './data.ts';
import type { CallTrace, LeaderboardEntry, NodeSpec } from './types.ts';

interface DagNodeData {
  id: string;
  label: string;
  harness: string;
  model: string;
  effort: string | null;
  durationSeconds: number;
  inputTokens: number | null;
  outputTokens: number | null;
  thinkingTokens: number | null;
  ok: boolean;
  externalQuota: boolean;
  isMerge?: boolean;
  calls: CallTrace[];
}

interface DagColumn {
  nodes: DagNodeData[];
}

function truncateTo(text: string, maxChars: number): string {
  if (text.length <= maxChars) return text;
  return `${text.slice(0, Math.max(1, maxChars - 2))}..`;
}

function nodeFromSpec(id: string, label: string, spec: NodeSpec | undefined, matchedCalls: CallTrace[]): DagNodeData {
  const firstCall = matchedCalls[0];
  const duration = matchedCalls.reduce((acc, c) => acc + c.duration_seconds, 0);
  const allOk = matchedCalls.length === 0 ? true : matchedCalls.every((c) => c.ok);
  const sumTokens = (key: 'input_tokens' | 'output_tokens' | 'thinking_tokens'): number | null => {
    if (matchedCalls.length === 0) return null;
    if (matchedCalls.some((c) => c[key] === null)) return null;
    return matchedCalls.reduce((acc, c) => acc + (c[key] ?? 0), 0);
  };
  return {
    id,
    label,
    harness: spec?.harness ?? firstCall?.harness ?? 'unknown',
    model: spec?.model ?? firstCall?.model ?? 'unknown',
    effort: spec?.effort ?? firstCall?.effort ?? null,
    durationSeconds: duration,
    inputTokens: sumTokens('input_tokens'),
    outputTokens: sumTokens('output_tokens'),
    thinkingTokens: sumTokens('thinking_tokens'),
    ok: allOk,
    externalQuota: matchedCalls.some((c) => c.external_quota) || (spec ? spec.harness !== 'agy' : false),
    calls: matchedCalls,
  };
}

function buildColumns(entry: LeaderboardEntry): DagColumn[] {
  const calls = entry.calls;
  const nodes = entry.recipe.nodes ?? {};
  const reviewers = entry.recipe.reviewers ?? [];
  const topology = entry.topology;

  const findPhase = (prefix: string): CallTrace[] =>
    calls.filter((c) => c.phase === prefix || c.phase.startsWith(`${prefix}:`));

  // Turing track DAG layout
  if (entry.track_kind === 'turing') {
    const sceneCalls = calls.filter((c) => c.phase.startsWith('scene:') || c.phase.startsWith('turing:'));
    const soloSpec = nodes.code ?? nodes.review ?? reviewers[0];
    const scorerNode: DagNodeData = {
      id: 'score_turing',
      label: 'Turing scorer',
      harness: 'homobench',
      model: 'zero-llm rubric',
      effort: null,
      durationSeconds: 0.01,
      inputTokens: null,
      outputTokens: null,
      thinkingTokens: null,
      ok: true,
      externalQuota: false,
      isMerge: true,
      calls: [],
    };
    if (sceneCalls.length > 0) {
      const sceneNodes = sceneCalls.map((c, idx) => {
        const cleanLabel = c.phase.replace(/^(scene|turing):/, '').replaceAll('_', ' ');
        return nodeFromSpec(`scene-${idx}`, cleanLabel, soloSpec, [c]);
      });
      return [{ nodes: sceneNodes }, { nodes: [scorerNode] }];
    }
    return [{ nodes: [nodeFromSpec('turing', 'Draft responses', soloSpec, calls)] }, { nodes: [scorerNode] }];
  }

  // Review track DAG layout
  if (entry.track_kind === 'review') {
    const reviewCalls = calls.filter((c) => c.phase.startsWith('review:'));
    if (topology === 'dual_review' || topology === 'pipeline_review' || reviewers.length > 1) {
      const specs = reviewers.length > 0 ? reviewers : [nodes.review ?? nodes.code].filter((s): s is NodeSpec => Boolean(s));
      const branchNodes = specs.map((spec, idx) => {
        const matched = reviewCalls.filter((c) => c.harness === spec.harness && c.model === spec.model);
        return nodeFromSpec(`reviewer-${idx}`, `Reviewer ${idx + 1}`, spec, matched);
      });
      const mergeNode: DagNodeData = {
        id: 'merge',
        label: 'Deterministic merge',
        harness: 'homobench',
        model: 'rubric-union',
        effort: null,
        durationSeconds: 0.01,
        inputTokens: null,
        outputTokens: null,
        thinkingTokens: null,
        ok: true,
        externalQuota: false,
        isMerge: true,
        calls: [],
      };
      return [{ nodes: branchNodes }, { nodes: [mergeNode] }];
    }

    const soloSpec = nodes.review ?? nodes.code ?? reviewers[0];
    if (reviewCalls.length > 0) {
      const caseNodes = reviewCalls.map((c, idx) => {
        const caseLabel = c.phase.replace(/^review:/, '').replaceAll('_', ' ');
        return nodeFromSpec(`case-${idx}`, caseLabel, soloSpec, [c]);
      });
      const mergeNode: DagNodeData = {
        id: 'score',
        label: 'Rubric scorer',
        harness: 'homobench',
        model: 'deterministic',
        effort: null,
        durationSeconds: 0.01,
        inputTokens: null,
        outputTokens: null,
        thinkingTokens: null,
        ok: true,
        externalQuota: false,
        isMerge: true,
        calls: [],
      };
      return [{ nodes: caseNodes }, { nodes: [mergeNode] }];
    }
    return [{ nodes: [nodeFromSpec('review', 'Review', soloSpec, calls)] }];
  }

  // Coding track DAG layouts
  const cols: DagColumn[] = [];
  const scoutCalls = findPhase('scout');
  const planCalls = findPhase('plan');
  const sliceCalls = calls.filter((c) => c.phase.startsWith('slice:'));
  const codeCalls = findPhase('implement').length > 0 ? findPhase('implement') : findPhase('code');
  const reviewCalls = findPhase('review');
  const reworkCalls = findPhase('rework');

  if (nodes.scout || scoutCalls.length > 0) {
    cols.push({ nodes: [nodeFromSpec('scout', 'Scout', nodes.scout, scoutCalls)] });
  }
  if (nodes.plan || planCalls.length > 0) {
    cols.push({ nodes: [nodeFromSpec('plan', 'Plan', nodes.plan, planCalls)] });
  }

  if (topology === 'plan_zerg' && sliceCalls.length > 0) {
    cols.push({
      nodes: sliceCalls.map((c, idx) => {
        const rawSlice = c.phase.replace(/^slice:/, '');
        const label = rawSlice.replace(/^slice_/, 'Slice: ');
        return nodeFromSpec(`slice-${idx}`, label, nodes.code, [c]);
      }),
    });
    cols.push({
      nodes: [
        {
          id: 'merge',
          label: 'Merge & test',
          harness: 'homobench',
          model: 'deterministic',
          effort: null,
          durationSeconds: 0.05,
          inputTokens: null,
          outputTokens: null,
          thinkingTokens: null,
          ok: true,
          externalQuota: false,
          isMerge: true,
          calls: [],
        },
      ],
    });
    return cols;
  }

  if (nodes.code || codeCalls.length > 0 || topology === 'solo') {
    cols.push({ nodes: [nodeFromSpec('code', 'Implement', nodes.code, codeCalls.length > 0 ? codeCalls : calls)] });
  }

  if (topology === 'pipeline_review' || nodes.review || reviewCalls.length > 0) {
    cols.push({ nodes: [nodeFromSpec('review', 'Review diff', nodes.review, reviewCalls)] });
  }
  if (nodes.rework || reworkCalls.length > 0) {
    cols.push({ nodes: [nodeFromSpec('rework', 'Rework', nodes.rework, reworkCalls)] });
  }

  return cols;
}

function renderNodeReadout(node: DagNodeData): string {
  const tokenParts: string[] = [];
  if (node.inputTokens !== null) tokenParts.push(`In ${formatNumber(node.inputTokens)}`);
  if (node.outputTokens !== null) tokenParts.push(`Out ${formatNumber(node.outputTokens)}`);
  if (node.thinkingTokens !== null && node.thinkingTokens > 0) {
    tokenParts.push(`Think ${formatNumber(node.thinkingTokens)}`);
  }
  const tokenLine =
    node.isMerge
      ? 'Zero-LLM deterministic step'
      : tokenParts.length > 0
        ? tokenParts.join(' · ')
        : 'Tokens unreported';

  const statusText = node.ok ? 'OK' : 'Failed';
  const effortText = node.effort ? ` · effort: ${node.effort}` : '';
  const quotaText = node.externalQuota ? ' · external quota' : '';

  return `
    <div class="dag-readout-row">
      <div class="dag-readout-title">
        <strong>${escapeHtml(node.label)}</strong>
        <span class="dag-readout-meta">${escapeHtml(node.harness)} / ${escapeHtml(node.model)}${escapeHtml(effortText)}${escapeHtml(quotaText)}</span>
      </div>
      <div class="dag-readout-stats">
        <span>${node.isMerge ? 'Local' : formatSeconds(node.durationSeconds)}</span>
        <span>${escapeHtml(tokenLine)}</span>
        <span class="${node.ok ? 'status-text-ok' : 'status-text-err'}">${statusText}</span>
      </div>
    </div>
  `;
}

export function renderWorkflowDag(container: HTMLElement, entry: LeaderboardEntry): void {
  const cols = buildColumns(entry);
  const allNodes = cols.flatMap((c) => c.nodes);
  const maxDuration = Math.max(
    1,
    ...allNodes.filter((n) => !n.isMerge).map((n) => n.durationSeconds),
  );

  const colCount = cols.length;
  const maxRows = Math.max(1, ...cols.map((c) => c.nodes.length));

  const nodeW = colCount >= 4 ? 178 : 210;
  const nodeH = 76;
  const colGap = colCount >= 4 ? 28 : 40;
  const rowGap = 14;
  const padX = 16;
  const padY = 16;

  const maxStageChars = colCount >= 4 ? 20 : 25;
  const maxSpecChars = colCount >= 4 ? 22 : 27;

  const totalW = Math.max(480, padX * 2 + colCount * nodeW + Math.max(0, colCount - 1) * colGap);
  const totalH = padY * 2 + maxRows * nodeH + Math.max(0, maxRows - 1) * rowGap;

  interface Positioned {
    node: DagNodeData;
    colIdx: number;
    x: number;
    y: number;
  }

  const positionedByCol: Positioned[][] = [];
  cols.forEach((col, cIdx) => {
    const x = padX + cIdx * (nodeW + colGap);
    const colHeight = col.nodes.length * nodeH + Math.max(0, col.nodes.length - 1) * rowGap;
    const startY = (totalH - colHeight) / 2;
    positionedByCol.push(
      col.nodes.map((node, rIdx) => ({
        node,
        colIdx: cIdx,
        x,
        y: startY + rIdx * (nodeH + rowGap),
      })),
    );
  });

  const edgeSvgs: string[] = [];
  for (let c = 0; c < positionedByCol.length - 1; c++) {
    const fromCol = positionedByCol[c];
    const toCol = positionedByCol[c + 1];
    for (const src of fromCol) {
      for (const dst of toCol) {
        const x1 = src.x + nodeW;
        const y1 = src.y + nodeH / 2;
        const x2 = dst.x;
        const y2 = dst.y + nodeH / 2;
        const midX = (x1 + x2) / 2;
        edgeSvgs.push(
          `<path d="M ${x1} ${y1} C ${midX} ${y1}, ${midX} ${y2}, ${x2} ${y2}"
                 fill="none" class="dag-edge" marker-end="url(#dag-arrow)" />`,
        );
      }
    }
  }

  const defaultSelected = allNodes.find((n) => !n.isMerge) ?? allNodes[0];

  const clipDefs: string[] = [];
  const nodeSvgs = positionedByCol
    .flat()
    .map(({ node, x, y }, idx) => {
      const clipId = `dag-clip-${idx}`;
      clipDefs.push(
        `<clipPath id="${clipId}"><rect x="${x + 10}" y="${y + 4}" width="${nodeW - 20}" height="${nodeH - 8}" /></clipPath>`,
      );
      const barMaxW = nodeW - 24;
      const barRatio = node.isMerge ? 0 : Math.min(1, Math.max(0.06, node.durationSeconds / maxDuration));
      const barW = Math.round(barMaxW * barRatio);
      const isSelected = defaultSelected?.id === node.id;
      const nodeClasses = [
        'dag-node',
        isSelected ? 'is-selected' : '',
        !node.ok ? 'is-failed' : '',
        node.isMerge ? 'is-merge' : '',
      ]
        .filter(Boolean)
        .join(' ');
      const barClass = !node.ok ? 'is-failed' : node.externalQuota ? 'is-external' : 'is-local';
      const stageText = truncateTo(node.label, maxStageChars);
      const specRaw = `${node.harness} · ${node.model}`;
      const specText = truncateTo(specRaw, maxSpecChars);
      const titleTip = `${node.label} (${node.harness}, ${node.model}${node.effort ? `, ${node.effort}` : ''}) - ${formatSeconds(node.durationSeconds)}`;

      return `
        <g class="${nodeClasses}" tabindex="0" role="button"
           data-node-id="${escapeHtml(node.id)}" aria-label="${escapeHtml(titleTip)}">
          <title>${escapeHtml(titleTip)}</title>
          <rect x="${x}" y="${y}" width="${nodeW}" height="${nodeH}" rx="4"
                ${node.isMerge ? 'stroke-dasharray="4 3"' : ''} class="dag-rect" />
          <g clip-path="url(#${clipId})">
            <text x="${x + 12}" y="${y + 21}" class="dag-stage-label">${escapeHtml(stageText)}</text>
            <text x="${x + 12}" y="${y + 39}" class="dag-spec-label">${escapeHtml(specText)}</text>
            ${
              node.isMerge
                ? `<text x="${x + 12}" y="${y + 60}" class="dag-meta-label">Zero-LLM check</text>`
                : `
                  <rect x="${x + 12}" y="${y + 50}" width="${barMaxW}" height="5" rx="2.5" class="dag-bar-track" />
                  <rect x="${x + 12}" y="${y + 50}" width="${barW}" height="5" rx="2.5" class="dag-bar-fill ${barClass}" />
                  <text x="${x + nodeW - 12}" y="${y + 69}" text-anchor="end" class="dag-meta-label">${escapeHtml(formatSeconds(node.durationSeconds))}</text>
                  <text x="${x + 12}" y="${y + 69}" class="dag-meta-label">${node.ok ? (node.effort ? escapeHtml(node.effort) : 'ok') : 'failed'}</text>
                `
            }
          </g>
        </g>`;
    })
    .join('');

  container.innerHTML = `
    <div class="dag-scroll">
      <svg class="dag-svg" viewBox="0 0 ${totalW} ${totalH}" width="${totalW}" height="${totalH}"
           role="img" aria-label="Workflow topology diagram for ${escapeHtml(entry.recipe_name)}">
        <defs>
          <marker id="dag-arrow" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
            <path d="M 0 1 L 7 4 L 0 7 z" class="dag-arrow-head" />
          </marker>
          ${clipDefs.join('')}
        </defs>
        ${edgeSvgs.join('')}
        ${nodeSvgs}
      </svg>
    </div>
    <div class="dag-readout">${defaultSelected ? renderNodeReadout(defaultSelected) : ''}</div>
  `;

  const readout = container.querySelector<HTMLElement>('.dag-readout')!;
  const nodeMap = new Map(allNodes.map((n) => [n.id, n]));

  const selectNode = (nodeId: string): void => {
    const node = nodeMap.get(nodeId);
    if (!node) return;
    container.querySelectorAll<SVGGElement>('.dag-node').forEach((el) => {
      el.classList.toggle('is-selected', el.dataset.nodeId === nodeId);
    });
    readout.innerHTML = renderNodeReadout(node);
  };

  container.querySelectorAll<SVGGElement>('.dag-node').forEach((el) => {
    const id = el.dataset.nodeId ?? '';
    el.addEventListener('click', () => selectNode(id));
    el.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter' || ev.key === ' ') {
        ev.preventDefault();
        selectNode(id);
      }
    });
  });
}
