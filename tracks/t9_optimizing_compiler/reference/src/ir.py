"""Structured SSA construction. Values are signed immediates or identity-keyed nodes."""
from dataclasses import dataclass, field

from vm.isa import RAM


@dataclass(eq=False)
class Node:
    op: str
    args: tuple = ()
    data: object = None   # parameter index, callee, or predecessor -> phi operand


@dataclass(eq=False)
class Block:
    depth: int
    nodes: list = field(default_factory=list)
    targets: tuple = ()    # return, jump or branch (true, false)
    value: object = None   # return value or branch predicate

    def emit(self, op, *args, data=None):
        n = Node(op, args, data)
        self.nodes.append(n)
        return n


OPS = dict(zip('+ - * / % & | ^ << >> == != < <= > >= neg !'.split(),
               'ADD SUB MUL DIV MOD BAND BOR BXOR SHL SHR CMP_EQ CMP_NE CMP_LT CMP_LE CMP_GT CMP_GE NEG NOT'.split()))


def leaf(e):
    return e.op not in ('call', 'mem', '&&', '||') and not (
        e.op == 'var' and e.value.startswith('@')) and all(map(leaf, e.args))


def assigned(stmts):
    for s in stmts:
        if s.target and s.target.op == 'var':
            yield s.target.value
        yield from assigned(s.body)
        yield from assigned(s.otherwise)


class Graph:
    def __init__(self, program, fn):
        self.globals = {k: RAM + i for i, k in enumerate(program.globals)}
        self.inline = {f.name: (f.params, f.body[0].expr) for f in program.functions.values()
                       if len(f.body) == 1 and f.body[0].op == 'return' and leaf(f.body[0].expr)}
        self.blocks = []
        self.loops = []
        self.depth = 0
        self.cur = self.block()
        env = {k: self.cur.emit('arg', data=i) for i, k in enumerate(fn.params)}
        self.body(fn.body, env, None)
        if self.cur:
            self.cur.value = 0
        self.tail_recursion(fn.name)

    def tail_recursion(self, name):
        tails = [b for b in self.blocks if not b.targets and b.nodes and b.value is b.nodes[-1]
                 and b.value.op == 'call' and b.value.data == name]
        if not tails:
            return
        entry = Block(0)
        head = self.blocks[0]
        entry.targets = (head,)
        for n in head.nodes:
            if n.op == 'arg':
                index = n.data
                n.op = 'phi'
                n.data = {entry: entry.emit('arg', data=index)}
                n.data.update({b: b.value.args[index] for b in tails})
        for b in tails:
            b.nodes.pop()
            b.targets, b.value = (head,), None
        for b in self.blocks:
            b.depth += 1
        self.loops.append((entry, self.blocks.copy()))
        self.blocks.insert(0, entry)

    def block(self):
        b = Block(self.depth)
        self.blocks.append(b)
        return b

    def expr(self, e, env):
        if e.op == 'int':
            return e.value
        if e.op == 'var':
            if e.value in env:
                return env[e.value]
            return self.cur.emit('load', self.globals[e.value])
        if e.op in ('&&', '||'):
            a = self.expr(e.args[0], env)
            start = self.cur
            rhs, end = self.block(), self.block()
            disjunction = e.op == '||'
            start.targets = (end, rhs) if disjunction else (rhs, end)
            start.value = a
            self.cur = rhs
            b = self.expr(e.args[1], env)
            truth = self.cur.emit('CMP_NE', b, 0)
            self.cur.targets = (end,)
            result = end.emit('phi', data={start: int(disjunction), self.cur: truth})
            self.cur = end
            return result
        args = tuple(self.expr(a, env) for a in e.args)
        if e.op == 'call':
            if e.value in self.inline:
                params, expr = self.inline[e.value]
                return self.expr(expr, dict(zip(params, args)))
            return self.cur.emit('call', *args, data=e.value)
        return self.cur.emit('load' if e.op == 'mem' else OPS[e.op], *args)

    def merge(self, env, edges):
        if not edges:
            self.cur = None
            return
        self.cur = self.block()
        for pred in edges:
            pred.targets = (self.cur,)
        for k in env:
            inputs = {p: values[k] for p, values in edges.items()}
            env[k] = (next(iter(inputs.values())) if len(set(inputs.values())) == 1
                      else self.cur.emit('phi', data=inputs))

    def body(self, stmts, env, loop):
        for s in stmts:
            if not self.cur:
                break
            if s.op == 'set':
                t = s.target
                if t.op == 'var' and t.value not in self.globals:
                    env[t.value] = self.expr(s.expr, env)
                else:
                    addr = self.globals[t.value] if t.op == 'var' else self.expr(t.args[0], env)
                    value = self.expr(s.expr, env)
                    self.cur.emit('store', addr, value)
            elif s.op == 'expr':
                self.expr(s.expr, env)
            elif s.op == 'return':
                value = self.expr(s.expr, env)
                self.cur.value = value
                self.cur = None
            elif s.op in ('break', 'continue'):
                loop[s.op][self.cur] = env.copy()
                self.cur = None
            elif s.op == 'if':
                cond = self.expr(s.expr, env)
                arms = self.block(), self.block()
                self.cur.value, self.cur.targets = cond, arms
                edges = {}
                for arm, branch in zip(arms, (s.body, s.otherwise)):
                    self.cur = arm
                    values = env.copy()
                    self.body(branch, values, loop)
                    if self.cur:
                        edges[self.cur] = values
                self.merge(env, edges)
            elif s.op == 'while':
                pre = self.cur
                self.depth += 1
                first = len(self.blocks)
                head = self.cur = self.block()
                pre.targets = (head,)
                changed = set(assigned(s.body))
                phis = {k: head.emit('phi', data={pre: v}) for k, v in env.items() if k in changed}
                inside = {**env, **phis}
                cond = self.expr(s.expr, inside)
                test = self.cur
                self.cur = self.block()
                exits, backs = {}, {}
                values = inside.copy()
                body = self.cur
                self.body(s.body, values, {'break': exits, 'continue': backs})
                if self.cur:
                    backs[self.cur] = values
                for pred, state in backs.items():
                    pred.targets = (head,)
                    for k, phi in phis.items():
                        phi.data[pred] = state[k]
                self.depth -= 1
                self.loops.append((pre, self.blocks[first:]))
                out = self.block()
                test.value, test.targets = cond, (body, out)
                exits[out] = inside
                self.merge(env, exits)
