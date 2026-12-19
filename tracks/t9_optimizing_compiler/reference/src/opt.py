"""Value numbering, sparse simplification, memory reasoning and loop motion."""
from vm.isa import ALU, RAM, word

from .ir import Node


COMMUTE = {'ADD', 'MUL', 'BAND', 'BOR', 'BXOR', 'CMP_EQ', 'CMP_NE'}
REVERSE = {'CMP_LT': 'CMP_GT', 'CMP_LE': 'CMP_GE', 'CMP_GT': 'CMP_LT', 'CMP_GE': 'CMP_LE'}


def simplify(n):
    op = n.op
    if op == 'phi':
        other = set(n.data.values()) - {n}
        return next(iter(other)) if len(other) == 1 else n
    if op in ('NEG', 'NOT'):
        a, = n.args
        if type(a) is int:
            return word(-a) if op == 'NEG' else int(not a)
        if a.op == op == 'NEG':
            return a.args[0]
    if op not in ALU:
        return n
    a, b = n.args
    if type(a) is int and type(b) is int:
        if b == 0 and op in ('DIV', 'MOD'):
            return n
        return word(ALU[op](a, b))
    if type(a) is int and (op in COMMUTE or op in REVERSE):
        a, b = n.args = (b, a)
        op = n.op = REVERSE.get(op, op)
    if a == b:
        if op in ('SUB', 'BXOR', 'CMP_NE', 'CMP_LT', 'CMP_GT'):
            return 0
        if op in ('CMP_EQ', 'CMP_LE', 'CMP_GE'):
            return 1
        if op in ('BAND', 'BOR'):
            return a
    if b == 0:
        if op in ('ADD', 'SUB', 'BOR', 'BXOR', 'SHL', 'SHR'):
            return a
        if op in ('MUL', 'BAND'):
            return 0
        if op == 'CMP_NE' and (a.op.startswith('CMP_') or a.op == 'NOT'):
            return a
    if b == 1 and op in ('MUL', 'DIV') or b == -1 and op == 'BAND':
        return a
    if type(b) is int:
        if op == 'MUL' and b > 0 and not b & (b - 1):
            n.op, n.args = 'SHL', (a, b.bit_length() - 1)
        elif op == 'SUB':
            n.op, n.args = 'ADD', (a, word(-b))
        elif op == 'ADD' and a.op == 'ADD' and type(a.args[1]) is int:
            n.args = a.args[0], word(a.args[1] + b)
    return n


def parity(a):
    if type(a) is int:
        return a & 1
    if a.op == 'SHL' and type(a.args[1]) is int and a.args[1] & 63:
        return 0
    if a.op in ('ADD', 'SUB', 'BXOR', 'BAND', 'MUL', 'BOR'):
        x, y = map(parity, a.args)
        if a.op in ('BAND', 'MUL'):
            return 0 if 0 in (x, y) else (1 if x == y == 1 else None)
        if a.op == 'BOR':
            return 1 if 1 in (x, y) else (0 if x == y == 0 else None)
        if x is not None and y is not None:
            return x ^ y
    return None


def aliases(a, b):
    if type(a) is type(b) is int:
        return a == b
    # Distinct constant offsets from a common base stay distinct modulo 2**64.
    def split(v):
        if isinstance(v, Node) and v.op == 'ADD' and type(v.args[1]) is int:
            return v.args
        return v, 0
    x, i = split(a)
    y, j = split(b)
    if x == y:
        return i == j
    return {parity(a), parity(b)} != {0, 1}


def bounded(a):
    # Sufficient proof for speculative reads on zero-trip paths.
    if type(a) is int:
        return 0 <= a < RAM
    return a.op == 'BAND' and type(a.args[1]) is int and 0 <= a.args[1] < RAM


def motion(graph):
    reachable = set(graph.blocks)
    for pre, loop in graph.loops:  # inner to outer
        if pre not in reachable:
            continue
        blocks = [b for b in loop if b in reachable]
        inside = {n for b in blocks for n in b.nodes}
        stores = [n.args[0] for n in inside if n.op == 'store']
        calls = any(n.op == 'call' for n in inside)
        for b in blocks:
            keep = []
            for n in b.nodes:
                safe = n.op not in ('phi', 'store', 'call', 'arg', 'DIV', 'MOD')
                if n.op == 'load':
                    a, = n.args
                    safe = (not calls and (bounded(a) or a in graph.globals.values())
                            and not any(aliases(a, addr) for addr in stores))
                if safe and inside.isdisjoint(n.args):
                    pre.nodes.append(n)
                    inside.remove(n)
                else:
                    keep.append(n)
            b.nodes = keep


def control(graph):
    start = graph.blocks[0]
    pred = {start: set()}
    todo = [start]
    while todo:
        b = todo.pop()
        if len(b.targets) == 2 and type(b.value) is int:
            b.targets, b.value = (b.targets[not b.value],), None
        for t in b.targets:
            if t not in pred:
                pred[t] = set()
                todo.append(t)
            pred[t].add(b)
    graph.blocks = [b for b in graph.blocks if b in pred]
    dom = {b: set(pred) for b in pred}
    dom[start] = {start}
    changed = True
    while changed:
        changed = False
        for b in graph.blocks[1:]:
            d = {b} | set.intersection(*(dom[p] for p in pred[b]))
            if d != dom[b]:
                dom[b] = d
                changed = True
    return pred, dom


def number(graph):
    pred, dom = control(graph)
    tables, memories, subs = {}, {}, {}

    def resolve(x):
        while x in subs:
            x = subs[x]
        return x

    def rewrite(n, b):
        if n.op == 'phi':
            n.data = {p: resolve(x) for p, x in n.data.items() if p in pred[b]}
        n.args = tuple(map(resolve, n.args))

    for b in sorted(graph.blocks, key=lambda b: len(dom[b])):
        parent = max(dom[b] - {b}, key=lambda p: len(dom[p]), default=None)
        table = tables.get(parent, {}).copy()
        memory = memories.get(parent, {}).copy() if len(pred[b]) == 1 else {}
        pending = {}
        dead = set()
        for n in b.nodes:
            rewrite(n, b)
            val = simplify(n)
            if val != n:
                subs[n] = val
            elif n.op == 'call':
                memory.clear()
                pending.clear()
            elif n.op == 'store':
                a, v = n.args
                if memory.get(a) == v:
                    dead.add(n)
                    continue
                if a in pending:
                    dead.add(pending[a])
                pending[a] = n
                memory = {k: x for k, x in memory.items() if not aliases(k, a)}
                memory[a] = v
            elif n.op == 'load':
                a, = n.args
                if a in memory:
                    subs[n] = memory[a]
                else:
                    pending = {k: x for k, x in pending.items() if not aliases(k, a)}
                    memory[a] = n
            elif n.op not in ('arg', 'phi'):
                key = n.op, frozenset(n.args) if n.op in COMMUTE else n.args
                if key in table:
                    subs[n] = table[key]
                else:
                    table[key] = n
        tables[b], memories[b] = table, memory
        b.nodes = [n for n in b.nodes if n not in dead and n not in subs]
    for b in graph.blocks:
        for n in b.nodes:
            rewrite(n, b)
        b.value = resolve(b.value)
    return bool(subs)


def eliminate(graph):
    work = [b.value for b in graph.blocks]
    work.extend(n for b in graph.blocks for n in b.nodes if n.op in ('store', 'call'))
    live = set()
    while work:
        n = work.pop()
        if isinstance(n, Node) and n not in live:
            live.add(n)
            work.extend(n.data.values() if n.op == 'phi' else n.args)
    for b in graph.blocks:
        b.nodes = [n for n in b.nodes if n in live]


def join_chains(graph):
    pred, _ = control(graph)
    for b in graph.blocks.copy():
        if b not in pred:
            continue
        while len(b.targets) == 1:
            t, = b.targets
            if t is b or len(pred[t]) != 1 or any(n.op == 'phi' for n in t.nodes):
                break
            b.nodes.extend(t.nodes)
            b.value, b.targets = t.value, t.targets
            for dest in b.targets:
                pred[dest].remove(t)
                pred[dest].add(b)
                for n in dest.nodes:
                    if n.op == 'phi':
                        n.data[b] = n.data.pop(t)
            del pred[t]
    graph.blocks = [b for b in graph.blocks if b in pred]


def optimize(graph):
    for phase in range(2):
        while number(graph):
            eliminate(graph)
        eliminate(graph)
        if phase == 0:
            motion(graph)
            join_chains(graph)
