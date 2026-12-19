"""RegVM4. All dynamic state, including instrumentation, belongs to a single run."""
from dataclasses import dataclass

from .isa import ALU, FORMS, IMMEDIATE, MASK, MIN, RAM, REGS, validate


class StepLimitExceeded(RuntimeError):
    pass


@dataclass(frozen=True)
class Result:
    value: int
    mem: tuple[int, ...]
    instructions: int
    spill_ops: int
    mem_loads: int
    mem_stores: int
    code_size: int

    @property
    def memory_ops(self):
        return self.spill_ops + self.mem_loads + self.mem_stores


def _decode(inst):
    op = inst[0]
    operands = [REGS.index(x) if k == 'r' else x for k, x in zip(FORMS[op], inst[1:])]
    operands.extend([0] * (3 - len(operands)))
    if op in ALU:
        return 'binary', *operands, ALU[op]
    if op.endswith('I') and op[:-1] in IMMEDIATE:
        return 'immediate', *operands, ALU[op[:-1]]
    return op, *operands, None


class RegVM4:
    @staticmethod
    def run(program, entry='main', args=(), init_mem=None, max_steps=150_000) -> Result:
        validate(program)
        if entry not in program.functions or len(args) != program.functions[entry].arity:
            raise ValueError('invalid entry or arity')
        ram = [0] * RAM + list(program.globals)
        for i, x in (init_mem or {}).items():
            if type(i) is not int or not 0 <= i < RAM:
                raise ValueError('bad initial address')
            ram[i] = x
        if any(type(x) is not int or not MIN <= x <= ~MIN for x in (*args, *ram)):
            raise ValueError('not a word')
        functions = {k: tuple(map(_decode, f.code)) for k, f in program.functions.items()}
        size = sum(map(len, functions.values()))
        code = functions[entry]
        slots = dict(enumerate(args)) if args else None
        r = [0] * 4
        # One operand stack with frame boundaries. Empty calls allocate no slot map.
        stack, frames = [], []
        base = pc = spills = loads = stores = 0
        for steps in range(1, max_steps + 1):
            op, a, b, c, fn = code[pc]
            pc += 1
            if op == 'binary':
                r[a] = ((fn(r[b], r[c]) - MIN) & MASK) + MIN
            elif op == 'immediate':
                r[a] = ((fn(r[b], c) - MIN) & MASK) + MIN
            elif op == 'JMP':
                pc = a
            elif op == 'JNZ':
                if r[a]:
                    pc = b
            elif op == 'JZ':
                if not r[a]:
                    pc = b
            elif op == 'MOVI':
                r[a] = b
            elif op == 'MOV':
                r[a] = r[b]
            elif op == 'LOAD_LOCAL':
                spills += 1
                r[a] = slots.get(b, 0) if slots else 0
            elif op == 'STORE_LOCAL':
                spills += 1
                if slots is None:
                    slots = {}
                slots[a] = r[b]
            elif op == 'LOAD_MEM':
                loads += 1
                if not 0 <= r[b] < len(ram):
                    raise IndexError('read outside RAM')
                r[a] = ram[r[b]]
            elif op == 'STORE_MEM':
                stores += 1
                if not 0 <= r[a] < len(ram):
                    raise IndexError('write outside RAM')
                ram[r[a]] = r[b]
            elif op == 'NEG':
                r[a] = ((-r[b] - MIN) & MASK) + MIN
            elif op == 'NOT':
                r[a] = int(not r[b])
            elif op == 'PUSH':
                spills += 1
                stack.append(r[a])
            elif op == 'POP':
                if len(stack) == base:
                    raise RuntimeError('empty operand stack')
                spills += 1
                r[a] = stack.pop()
            elif op == 'CALL':
                if len(stack) - base < b:
                    raise RuntimeError('missing arguments')
                frames.append((code, pc, slots, base))
                base = len(stack) - b
                slots = None
                if b == 1:
                    slots = {0: stack.pop()}
                elif b:
                    slots = dict(enumerate(stack[base:]))
                    del stack[base:]
                code, pc = functions[a], 0
                r[0] = r[1] = r[2] = r[3] = 0
            elif op == 'RET' or op == 'HALT':
                if len(stack) != base or (frames and op == 'HALT'):
                    raise RuntimeError('unbalanced return')
                if not frames:
                    return Result(r[0], tuple(ram), steps, spills, loads, stores, size)
                code, pc, slots, base = frames.pop()
                r[1] = r[2] = r[3] = 0
        raise StepLimitExceeded(max_steps)
