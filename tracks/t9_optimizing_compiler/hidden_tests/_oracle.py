"""Independent MiniC evaluator. No VM operations or compiler imports."""
import operator


_BINARY = {'+': operator.add, '-': operator.sub, '*': operator.mul, '&': operator.and_,
           '|': operator.or_, '^': operator.xor, '==': operator.eq, '!=': operator.ne,
           '<': operator.lt, '<=': operator.le, '>': operator.gt, '>=': operator.ge,
           '<<': lambda a, b: a << (b % 64), '>>': lambda a, b: a >> (b % 64)}


def signed(n):
    n %= 2**64
    return n - 2**64 if n >= 2**63 else n


def evaluate(program, args, initial, entry='main'):
    ram = [0] * 4096
    for i, x in initial.items():
        ram[i] = x
    globals_ = program.globals.copy()

    def call(name, values):
        fn = program.functions[name]
        env = dict(zip(fn.params, values, strict=True))

        def expr(e):
            op = e.op
            if op == 'int':
                return e.value
            if op == 'var':
                return globals_[e.value] if e.value.startswith('@') else env[e.value]
            if op == 'call':
                return call(e.value, [expr(a) for a in e.args])
            a = expr(e.args[0])
            if op == 'mem':
                assert 0 <= a < len(ram)
                return ram[a]
            if op == 'neg':
                return signed(-a)
            if op == '!':
                return int(not a)
            if op == '&&':
                return int(bool(a and expr(e.args[1])))
            if op == '||':
                return int(bool(a or expr(e.args[1])))
            b = expr(e.args[1])
            if op in ('/', '%'):
                q = abs(a) // abs(b)
                if (a < 0) != (b < 0):
                    q = -q
                return signed(q if op == '/' else a - q*b)
            return signed(_BINARY[op](a, b))

        def block(stmts):
            for s in stmts:
                if s.op == 'set':
                    t = s.target
                    if t.op == 'mem':
                        i = expr(t.args[0])
                        assert 0 <= i < len(ram)
                        ram[i] = expr(s.expr)
                    else:
                        scope = globals_ if t.value.startswith('@') else env
                        scope[t.value] = expr(s.expr)
                elif s.op == 'expr':
                    expr(s.expr)
                elif s.op == 'return':
                    return 'return', expr(s.expr)
                elif s.op == 'if':
                    result = block(s.body if expr(s.expr) else s.otherwise)
                    if result:
                        return result
                elif s.op == 'while':
                    while expr(s.expr):
                        result = block(s.body)
                        if result == 'break':
                            break
                        if result and result != 'continue':
                            return result
                else:
                    return s.op

        result = block(fn.body)
        return result[1] if result else 0

    value = call(entry, args)
    return value, tuple(ram) + tuple(globals_.values())
