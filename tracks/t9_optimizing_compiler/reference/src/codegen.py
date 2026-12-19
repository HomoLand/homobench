"""RegVM4 selection, edge shuffles, caller saves and label resolution."""
from vm.isa import FunctionCode, IMMEDIATE, REGS

from .ir import Node
from .regalloc import allocate


def assemble(items):
    # Labels are objects, never instruction indices until layout is stable.
    while True:
        labels = {}
        code = []
        for item in items:
            if type(item) is tuple:
                code.append(item)
            else:
                labels[item] = len(code)

        def follow(label):
            seen = set()
            while label not in seen and code[labels[label]][0] == 'JMP':
                seen.add(label)
                label = code[labels[label]][1]
            return label

        targets = set(labels.values())
        updated = []
        pc = 0
        for item in items:
            if type(item) is not tuple:
                updated.append(item)
                continue
            op = item[0]
            if op in ('JMP', 'JNZ', 'JZ'):
                item = (*item[:-1], follow(item[-1]))
            skip = (op == 'MOV' and item[1] == item[2] or
                    op == 'JMP' and labels[item[1]] == pc + 1 or
                    op == 'LOAD_LOCAL' and pc not in targets and pc and
                    code[pc-1] == ('STORE_LOCAL', item[2], item[1]))
            if not skip:
                updated.append(item)
            pc += 1
        if items == updated:
            return tuple((*i[:-1], labels[i[-1]]) if i[0] in ('JMP', 'JNZ', 'JZ') else i
                         for i in code)
        items = updated


class Emitter:
    def __init__(self, graph, arity):
        self.loc, self.after, self.out, self.temp = allocate(graph, arity)
        self.items = []

    def emit(self, op, *args):
        self.items.append((op, *args))

    def source(self, value):
        return self.loc[value] if isinstance(value, Node) else ('imm', value)

    def regs(self, values):
        return {self.loc[v] for v in values if v in self.loc and self.loc[v] < 4}

    def read(self, d, s):
        if type(s) is tuple:
            self.emit('MOVI', REGS[d], s[1])
        elif s >= 4:
            self.emit('LOAD_LOCAL', REGS[d], s - 4)
        elif d != s:
            self.emit('MOV', REGS[d], REGS[s])

    def move(self, d, s, busy):
        if d == s:
            return
        if d < 4:
            self.read(d, s)
        elif type(s) is int and s < 4:
            self.emit('STORE_LOCAL', d - 4, REGS[s])
        else:
            scratch = next((i for i in range(4) if i not in busy), 0)
            if scratch in busy:
                self.emit('PUSH', REGS[scratch])
            self.read(scratch, s)
            self.emit('STORE_LOCAL', d - 4, REGS[scratch])
            if scratch in busy:
                self.emit('POP', REGS[scratch])

    def copies(self, b, target):
        pairs = {self.loc[n]: self.source(n.data[b]) for n in target.nodes if n.op == 'phi'}
        return {d: s for d, s in pairs.items() if d != s}

    def shuffle(self, b, pairs):
        busy = self.regs(self.out[b]) | set(pairs)
        while pairs:
            for d in pairs:
                if d not in pairs.values():
                    self.move(d, pairs.pop(d), busy)
                    break
            else:
                # Save the old destination and redirect *all* remaining readers.
                d = next(iter(pairs))
                tmp = next((i for i in range(4) if i not in busy), self.temp)
                busy.add(tmp)
                self.move(tmp, d, busy)
                pairs = {k: tmp if v == d else v for k, v in pairs.items()}

    def call(self, n):
        saved = sorted(self.regs(self.after[n] - {n}))
        for r in saved:
            self.emit('PUSH', REGS[r])
        args = list(map(self.source, n.args))
        for i, src in enumerate(args):
            if type(src) is int and src < 4:
                self.emit('PUSH', REGS[src])
            else:
                # A scratch can overwrite a saved register, but not a pending argument.
                r = next((r for r in range(4) if r not in args[i+1:]), 0)
                if r in args[i+1:]:
                    self.move(self.temp, r, set())
                    args[i+1:] = [self.temp if v == r else v for v in args[i+1:]]
                self.read(r, src)
                self.emit('PUSH', REGS[r])
        self.emit('CALL', n.data, len(args))
        if n in self.after[n]:
            self.move(self.loc[n], 0, set())
        for r in reversed(saved):
            self.emit('POP', REGS[r])

    def instruction(self, n):
        if n.op == 'phi':
            return
        if n.op == 'call':
            return self.call(n)
        live = self.regs(self.after[n] - {n})
        if n.op == 'arg':
            return self.move(self.loc[n], 4 + n.data, live)
        op, args = n.op, n.args
        imm = ()
        if op in IMMEDIATE and type(args[1]) is int:
            op, args, imm = op + 'I', args[:1], args[1:]
        protected = self.regs(args)
        borrowed = []

        def scratch():
            choices = [i for i in range(4) if i not in protected]
            r = min(choices, key=lambda i: i in live)
            if r in live:
                self.emit('PUSH', REGS[r])
                borrowed.append(r)
            return r

        inputs = []
        for a in args:
            src = self.source(a)
            if src not in range(4):
                r = scratch()
                self.read(r, src)
                protected.add(r)
            else:
                r = src
            inputs.append(REGS[r])
        if op == 'store':
            self.emit('STORE_MEM', *inputs)
        else:
            d = self.loc[n]
            if d >= 4:
                protected.clear()  # sources read before destination is overwritten
                r = borrowed[0] if borrowed else scratch()
            else:
                r = d
            self.emit('LOAD_MEM' if op == 'load' else op, REGS[r], *inputs, *imm)
            if d >= 4:
                self.emit('STORE_LOCAL', d - 4, REGS[r])
        for r in reversed(borrowed):
            self.emit('POP', REGS[r])

    def terminate(self, b):
        if not b.targets:
            self.read(0, self.source(b.value))
            self.emit('RET')
        elif len(b.targets) == 1:
            t, = b.targets
            self.shuffle(b, self.copies(b, t))
            self.emit('JMP', t)
        else:
            yes, no = b.targets
            cond = self.loc[b.value]
            restore = False
            if cond >= 4:
                busy = self.regs(self.out[b])
                cond = next((r for r in range(4) if r not in busy), 0)
                restore = cond in busy
                if restore:
                    self.emit('PUSH', REGS[cond])
                self.read(cond, self.loc[b.value])
            on_true, on_false = self.copies(b, yes), self.copies(b, no)
            if restore or on_false:
                label = object()
                self.emit('JNZ', REGS[cond], label)
                if restore:
                    self.emit('POP', REGS[cond])
                self.shuffle(b, on_false)
                self.emit('JMP', no)
                self.items.append(label)
                if restore:
                    self.emit('POP', REGS[cond])
            else:
                self.emit('JZ', REGS[cond], no)
            self.shuffle(b, on_true)
            self.emit('JMP', yes)


def generate(graph, arity):
    emitter = Emitter(graph, arity)
    seen = set()
    todo = [graph.blocks[0]]
    while todo:
        b = todo.pop()
        if b in seen:
            continue
        seen.add(b)
        emitter.items.append(b)
        for n in b.nodes:
            emitter.instruction(n)
        emitter.terminate(b)
        todo.extend(reversed(b.targets))
    return FunctionCode(arity, assemble(emitter.items))
