"""Recursive descent, precedence climbing and lexical name resolution for MiniC."""
import re

from .ast_nodes import Expr, Function, Program, Stmt

_TOKEN = re.compile(r'\s+|//[^\n]*|[a-zA-Z_]\w*|[0-9]+|==|!=|<=|>=|<<|>>|&&|\|\||.', re.ASCII)
_RESERVED = set('int if else while break continue return mem'.split())
_PRECEDENCE = {op: i for i, group in enumerate((
    '||', '&&', '|', '^', '&', '== !=', '< <= > >=', '<< >>', '+ -', '* / %'
)) for op in group.split()}


class _Parser:
    def __init__(self, source):
        if not source.isascii():
            raise SyntaxError('expected ASCII source')
        self.tokens = [t for t in _TOKEN.findall(source) if not re.fullmatch(r'\s+', t, re.ASCII)
                       and not t.startswith('//')]
        self.tokens.append('')
        self.pos = 0
        self.globals = {}
        self.functions = {}
        self.calls = []
        self.scopes = []
        self.depth = 0

    @property
    def token(self):
        return self.tokens[self.pos]

    def eat(self, token):
        if self.token == token:
            self.pos += 1
            return True
        return False

    def need(self, token):
        if not self.eat(token):
            raise SyntaxError(f'expected {token}, got {self.token!r} at token {self.pos}')

    def name(self):
        name = self.token
        if name in _RESERVED or not re.fullmatch('[A-Za-z_][A-Za-z_0-9]*', name):
            raise SyntaxError(f'expected identifier, got {name!r}')
        self.pos += 1
        return name

    def number(self):
        if not self.token.isdecimal() or len(self.token) > 20 or int(self.token) >= 1 << 64:
            raise SyntaxError('expected unsigned 64-bit decimal literal')
        n = int(self.token)
        self.pos += 1
        return n if n < 1 << 63 else n - (1 << 64)

    def declare(self, name):
        if name in self.scopes[-1]:
            raise SyntaxError(f'duplicate local {name}')
        self.serial += 1
        unique = f'{name}.{self.serial}'
        self.scopes[-1][name] = unique
        return unique

    def expr(self, minimum=0):
        if self.eat('('):
            left = self.expr()
            self.need(')')
        elif self.eat('-'):
            left = Expr('neg', (self.expr(10),))
        elif self.eat('!'):
            left = Expr('!', (self.expr(10),))
        elif self.token.isdecimal():
            left = Expr('int', value=self.number())
        elif self.eat('mem'):
            self.need('[')
            left = Expr('mem', (self.expr(),))
            self.need(']')
        else:
            name = self.name()
            if self.eat('('):
                args = []
                if not self.eat(')'):
                    args.append(self.expr())
                    while self.eat(','):
                        args.append(self.expr())
                    self.need(')')
                self.calls.append((name, len(args)))
                left = Expr('call', tuple(args), name)
            else:
                key = next((s[name] for s in reversed(self.scopes) if name in s), '@' + name)
                if key.startswith('@') and key not in self.globals:
                    raise SyntaxError(f'unknown variable {name}')
                left = Expr('var', value=key)
        while (prec := _PRECEDENCE.get(self.token, -1)) >= minimum:
            op = self.token
            self.pos += 1
            left = Expr(op, (left, self.expr(prec + 1)))
        return left

    def block(self, nested=True):
        self.need('{')
        if nested:
            self.scopes.append({})
        body = []
        while not self.eat('}'):
            op = self.token
            if self.eat('if') or self.eat('while'):
                self.need('(')
                cond = self.expr()
                self.need(')')
                self.depth += op == 'while'
                yes = self.block()
                self.depth -= op == 'while'
                no = self.block() if op == 'if' and self.eat('else') else ()
                body.append(Stmt(op, cond, body=yes, otherwise=no))
                continue
            if self.eat('int'):
                name = self.name()
                value = self.expr() if self.eat('=') else Expr('int', value=0)
                body.append(Stmt('set', value, Expr('var', value=self.declare(name))))
            elif self.eat('return'):
                body.append(Stmt('return', self.expr()))
            elif self.eat('break') or self.eat('continue'):
                if not self.depth:
                    raise SyntaxError(f'{op} outside loop')
                body.append(Stmt(op))
            else:
                expr = self.expr()
                if self.eat('='):
                    if expr.op not in ('var', 'mem'):
                        raise SyntaxError('invalid assignment')
                    body.append(Stmt('set', self.expr(), expr))
                else:
                    body.append(Stmt('expr', expr))
            self.need(';')
        if nested:
            self.scopes.pop()
        return tuple(body)

    def program(self):
        while self.token:
            self.need('int')
            name = self.name()
            if not self.eat('('):
                key = '@' + name
                if self.functions or key in self.globals:
                    raise SyntaxError('globals must be unique and precede functions')
                n = 0
                if self.eat('='):
                    negative = self.eat('-')
                    n = self.number()
                    if negative and n != -(1 << 63):
                        n = -n
                self.globals[key] = n
                self.need(';')
                continue
            self.serial = 0
            self.scopes = [{}]
            params = []
            if not self.eat(')'):
                while True:
                    self.need('int')
                    params.append(self.declare(self.name()))
                    if not self.eat(','):
                        break
                self.need(')')
            if len(params) > 6 or name in self.functions:
                raise SyntaxError(f'invalid signature {name}')
            self.functions[name] = Function(name, tuple(params), self.block(False))
        if not self.functions:
            raise SyntaxError('expected function')
        for name, arity in self.calls:
            if name not in self.functions or len(self.functions[name].params) != arity:
                raise SyntaxError(f'invalid call to {name}')
        return Program(self.globals, self.functions)


def parse_program(source: str) -> Program:
    return _Parser(source).program()
