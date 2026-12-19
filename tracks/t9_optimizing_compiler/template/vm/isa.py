"""Public bytecode types, arithmetic and whole-program validation."""
from dataclasses import dataclass
import operator
import re

RAM = 4096
REGS = ('R0', 'R1', 'R2', 'R3')
MIN = -(1 << 63)
MASK = (1 << 64) - 1


def word(n):
    return ((n - MIN) & MASK) + MIN


def div(a, b):
    q = abs(a) // abs(b)
    return -q if (a < 0) != (b < 0) else q


ALU = {
    'ADD': operator.add, 'SUB': operator.sub, 'MUL': operator.mul,
    'DIV': div, 'MOD': lambda a, b: a - b * div(a, b),
    'BAND': operator.and_, 'BOR': operator.or_, 'BXOR': operator.xor,
    'SHL': lambda a, b: a << (b & 63), 'SHR': lambda a, b: a >> (b & 63),
    'CMP_EQ': operator.eq, 'CMP_NE': operator.ne, 'CMP_LT': operator.lt,
    'CMP_LE': operator.le, 'CMP_GT': operator.gt, 'CMP_GE': operator.ge,
}
IMMEDIATE = ('ADD', 'SHL', 'SHR', 'BAND', 'BOR', 'BXOR', 'CMP_EQ', 'CMP_NE',
             'CMP_LT', 'CMP_LE', 'CMP_GT', 'CMP_GE')
FORMS = {
    **dict.fromkeys(ALU, 'rrr'), **{op + 'I': 'rri' for op in IMMEDIATE},
    'MOVI': 'ri', 'MOV': 'rr', 'NEG': 'rr', 'NOT': 'rr',
    'JMP': 't', 'JZ': 'rt', 'JNZ': 'rt', 'LOAD_MEM': 'rr', 'STORE_MEM': 'rr',
    'LOAD_LOCAL': 'rs', 'STORE_LOCAL': 'sr', 'PUSH': 'r', 'POP': 'r',
    'CALL': 'fn', 'RET': '', 'HALT': '',
}


@dataclass(frozen=True)
class FunctionCode:
    arity: int
    code: tuple[tuple, ...]


@dataclass(frozen=True)
class CompiledProgram:
    functions: dict[str, FunctionCode]
    globals: tuple[int, ...] = ()


def validate(program: CompiledProgram) -> None:
    def require(ok, message):
        if not ok:
            raise ValueError(message)

    def integer(x):
        return type(x) is int and MIN <= x <= ~MIN

    require(type(program) is CompiledProgram and type(program.functions) is dict
            and program.functions, 'invalid program')
    require(type(program.globals) is tuple and all(map(integer, program.globals)), 'invalid globals')
    for name, fn in program.functions.items():
        require(type(name) is str and re.fullmatch('[a-zA-Z_][a-zA-Z_0-9]*', name), 'invalid name')
        require(type(fn) is FunctionCode and integer(fn.arity) and 0 <= fn.arity <= 6
                and type(fn.code) is tuple and fn.code, 'invalid function')
    for name, fn in program.functions.items():
        for pc, inst in enumerate(fn.code):
            error = f'invalid instruction at {name}:{pc}'
            require(type(inst) is tuple and inst and type(inst[0]) is str and inst[0] in FORMS, error)
            form = FORMS[inst[0]]
            require(len(inst) == len(form) + 1, error)
            for kind, x in zip(form, inst[1:]):
                if kind == 'r':
                    require(type(x) is str and x in REGS, error)
                elif kind == 'f':
                    require(type(x) is str and x in program.functions, error)
                else:
                    require(integer(x), error)
                    if kind == 't':
                        require(0 <= x < len(fn.code), error)
                    elif kind == 's':
                        require(0 <= x <= 65535, error)
                    elif kind == 'n':
                        require(x == program.functions[inst[1]].arity, error)
        require(fn.code[-1][0] in ('RET', 'HALT', 'JMP'), f'fallthrough from {name}')
