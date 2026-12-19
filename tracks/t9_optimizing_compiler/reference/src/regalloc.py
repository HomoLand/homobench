"""Edge-sensitive SSA liveness, conservative coalescing and optimistic coloring."""
from collections import Counter

from .ir import Node


def values(items):
    return {x for x in items if isinstance(x, Node)}


def allocate(graph, arity):
    blocks = graph.blocks
    incoming = {b: set() for b in blocks}
    outgoing = {b: set() for b in blocks}
    edge = {(b, t): values(n.data[b] for n in t.nodes if n.op == 'phi')
            for b in blocks for t in b.targets}
    definitions = {b: set(b.nodes) for b in blocks}
    uses = {b: (values(a for n in b.nodes for a in n.args) | values([b.value])) - definitions[b]
            for b in blocks}
    changed = True
    while changed:
        changed = False
        for b in reversed(blocks):
            out = set().union(*(incoming[t] | edge[b, t] for t in b.targets))
            entry = uses[b] | (out - definitions[b])
            changed |= entry != incoming[b]
            incoming[b], outgoing[b] = entry, out

    nodes = [n for b in blocks for n in b.nodes if n.op != 'store']
    adj = {n: set() for n in nodes}
    after, cost, moves = {}, Counter(), Counter()
    for b in blocks:
        weight = 10 ** b.depth
        live = outgoing[b] | values([b.value])
        if b.value in adj:
            # Restoring a borrowed register on both outgoing edges is expensive.
            cost[b.value] += weight * (5 if b.targets else 1)
        for n in reversed(b.nodes):
            after[n] = live.copy()
            live.discard(n)
            if n in adj:
                # Parameters already have a backing slot. Spilling a short ALU
                # temporary often needs an extra scratch save and restore.
                cost[n] += weight * (0 if n.op == 'arg' else 1 if n.op == 'phi' else 2)
                adj[n].update(live)
                for v in live:
                    adj[v].add(n)
            if n.op == 'phi':
                for p, a in n.data.items():
                    if a in adj:
                        moves[n, a] += 10 ** p.depth
                        cost[a] += 10 ** p.depth
            else:
                for a in n.args:
                    if a in adj:
                        cost[a] += weight
                live.update(values(n.args))

    # Merge noninterfering move partners when fewer than K neighbors are high degree.
    rep = {n: n for n in nodes}
    members = {n: [n] for n in nodes}
    for x, y in sorted(moves, key=moves.get, reverse=True):
        a, b = rep[x], rep[y]
        if a == b or b in adj[a]:
            continue
        neighbors = adj[a] | adj[b]
        if sum(len(adj[v]) >= 4 for v in neighbors) >= 4:
            continue
        for v in members.pop(b):
            rep[v] = a
            members[a].append(v)
        cost[a] += cost[b]
        adj[a] = neighbors
        for v in adj.pop(b):
            adj[v].remove(b)
            adj[v].add(a)

    remaining = {v: len(ns) for v, ns in adj.items()}
    stack = []
    while remaining:
        choice = next((v for v, d in remaining.items() if d < 4), None)
        if choice is None:
            choice = min(remaining, key=lambda v: cost[v] / remaining[v])
        stack.append(choice)
        del remaining[choice]
        for v in adj[choice]:
            if v in remaining:
                remaining[v] -= 1

    # Locations 0..3 are registers; 4+i denotes frame slot i.
    loc = {}
    slot = 4 + arity
    for a in reversed(stack):
        free = set(range(4)) - {loc[v] for v in adj[a] if v in loc}
        if free:
            affinity = Counter()
            for (x, y), weight in moves.items():
                if rep[x] == a and y in loc:
                    affinity[loc[y]] += weight
                if rep[y] == a and x in loc:
                    affinity[loc[x]] += weight
            color = max(sorted(free), key=lambda c: affinity[c])
        else:
            color = next((4 + n.data for n in members[a] if n.op == 'arg'), slot)
            slot += color == slot
        for v in members[a]:
            loc[v] = color
    return loc, after, outgoing, slot
