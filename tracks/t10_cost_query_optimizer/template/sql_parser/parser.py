"""Frozen recursive-descent SQL parser."""

from __future__ import annotations

from .ast import (
    Between,
    BinaryOp,
    CaseExpr,
    ColumnRef,
    Exists,
    Expr,
    FrameBound,
    FuncCall,
    InList,
    InSubquery,
    IsNull,
    JoinClause,
    Literal,
    OrderItem,
    QualifiedStar,
    ScalarSubquery,
    SelectItem,
    SelectStmt,
    Star,
    TableRef,
    UnaryOp,
    WindowExpr,
    WindowFrame,
)
from .lexer import ParseError, Token, tokenize


class _Parser:
    def __init__(self, tokens: list[Token]) -> None:
        self._tokens = tokens
        self._pos = 0

    def _peek(self, offset: int = 0) -> Token:
        idx = self._pos + offset
        if idx >= len(self._tokens):
            return self._tokens[-1]
        return self._tokens[idx]

    def _advance(self) -> Token:
        tok = self._peek()
        if self._pos < len(self._tokens) - 1:
            self._pos += 1
        return tok

    def _match_kw(self, kw: str) -> bool:
        tok = self._peek()
        if tok.kind == "KEYWORD" and tok.value == kw:
            self._advance()
            return True
        return False

    def _expect_kw(self, kw: str) -> Token:
        tok = self._peek()
        if tok.kind == "KEYWORD" and tok.value == kw:
            return self._advance()
        raise ParseError(f"Expected keyword {kw}, got {tok.kind}({tok.value!r}) at position {tok.pos}")

    def _match_sym(self, sym: str) -> bool:
        tok = self._peek()
        if tok.kind == "SYMBOL" and tok.value == sym:
            self._advance()
            return True
        return False

    def _expect_sym(self, sym: str) -> Token:
        tok = self._peek()
        if tok.kind == "SYMBOL" and tok.value == sym:
            return self._advance()
        raise ParseError(f"Expected symbol {sym!r}, got {tok.kind}({tok.value!r}) at position {tok.pos}")

    def _expect_ident(self) -> str:
        tok = self._peek()
        if tok.kind == "IDENT":
            return self._advance().value
        raise ParseError(f"Expected identifier, got {tok.kind}({tok.value!r}) at position {tok.pos}")

    def _is_kw(self, *kws: str) -> bool:
        tok = self._peek()
        return tok.kind == "KEYWORD" and tok.value in kws

    def _is_sym(self, *syms: str) -> bool:
        tok = self._peek()
        return tok.kind == "SYMBOL" and tok.value in syms

    def parse_top(self) -> SelectStmt:
        stmt = self.parse_select()
        while self._match_sym(";"):
            pass
        if self._peek().kind != "EOF":
            tok = self._peek()
            raise ParseError(f"Unexpected trailing token {tok.kind}({tok.value!r}) at position {tok.pos}")
        return stmt

    def parse_select(self) -> SelectStmt:
        self._expect_kw("SELECT")
        distinct = self._match_kw("DISTINCT")

        items: list[SelectItem] = []
        items.append(self._parse_select_item())
        while self._match_sym(","):
            items.append(self._parse_select_item())

        from_table: TableRef | None = None
        joins: list[JoinClause] = []
        if self._match_kw("FROM"):
            from_table = self._parse_table_ref()
            while True:
                join_type: str | None = None
                if self._match_kw("INNER"):
                    self._expect_kw("JOIN")
                    join_type = "INNER"
                elif self._match_kw("LEFT"):
                    self._match_kw("OUTER")
                    self._expect_kw("JOIN")
                    join_type = "LEFT"
                elif self._match_kw("RIGHT"):
                    self._match_kw("OUTER")
                    self._expect_kw("JOIN")
                    join_type = "RIGHT"
                elif self._match_kw("JOIN"):
                    join_type = "INNER"
                if join_type is None:
                    break
                jtable = self._parse_table_ref()
                self._expect_kw("ON")
                on_expr = self._parse_or()
                joins.append(JoinClause(join_type=join_type, table=jtable, on=on_expr))

        where: Expr | None = None
        if self._match_kw("WHERE"):
            where = self._parse_or()

        group_by: list[Expr] = []
        if self._match_kw("GROUP"):
            self._expect_kw("BY")
            group_by.append(self._parse_or())
            while self._match_sym(","):
                group_by.append(self._parse_or())

        having: Expr | None = None
        if self._match_kw("HAVING"):
            having = self._parse_or()

        order_by: list[OrderItem] = []
        if self._match_kw("ORDER"):
            self._expect_kw("BY")
            order_by = self._parse_order_list()

        limit: int | None = None
        offset = 0
        if self._match_kw("LIMIT"):
            limit = self._parse_nonneg_int("LIMIT")
            if self._match_kw("OFFSET"):
                offset = self._parse_nonneg_int("OFFSET")
        elif self._match_kw("OFFSET"):
            offset = self._parse_nonneg_int("OFFSET")

        return SelectStmt(
            distinct=distinct,
            items=tuple(items),
            from_table=from_table,
            joins=tuple(joins),
            where=where,
            group_by=tuple(group_by),
            having=having,
            order_by=tuple(order_by),
            limit=limit,
            offset=offset,
        )

    def _parse_nonneg_int(self, label: str) -> int:
        tok = self._peek()
        if tok.kind == "NUMBER" and "." not in tok.value:
            self._advance()
            return int(tok.value)
        raise ParseError(f"Expected non-negative integer for {label}, got {tok.value!r} at position {tok.pos}")

    def _parse_select_item(self) -> SelectItem:
        if self._match_sym("*"):
            return SelectItem(expr=Star(), alias=None)
        if self._peek().kind == "IDENT" and self._peek(1).kind == "SYMBOL" and self._peek(1).value == "." and self._peek(2).kind == "SYMBOL" and self._peek(2).value == "*":
            table = self._advance().value
            self._advance()  # .
            self._advance()  # *
            return SelectItem(expr=QualifiedStar(table=table), alias=None)

        expr = self._parse_or()
        alias: str | None = None
        if self._match_kw("AS"):
            alias = self._expect_ident()
        elif self._peek().kind == "IDENT":
            alias = self._advance().value
        return SelectItem(expr=expr, alias=alias)

    def _parse_table_ref(self) -> TableRef:
        name = self._expect_ident()
        alias: str | None = None
        if self._match_kw("AS"):
            alias = self._expect_ident()
        elif self._peek().kind == "IDENT":
            alias = self._advance().value
        return TableRef(name=name, alias=alias)

    def _parse_order_list(self) -> list[OrderItem]:
        items: list[OrderItem] = []
        items.append(self._parse_order_item())
        while self._match_sym(","):
            items.append(self._parse_order_item())
        return items

    def _parse_order_item(self) -> OrderItem:
        expr = self._parse_or()
        direction = "ASC"
        if self._match_kw("ASC"):
            direction = "ASC"
        elif self._match_kw("DESC"):
            direction = "DESC"
        nulls: str | None = None
        if self._match_kw("NULLS"):
            if self._match_kw("FIRST"):
                nulls = "FIRST"
            elif self._match_kw("LAST"):
                nulls = "LAST"
            else:
                tok = self._peek()
                raise ParseError(f"Expected FIRST or LAST after NULLS at position {tok.pos}")
        return OrderItem(expr=expr, direction=direction, nulls=nulls)

    def _parse_or(self) -> Expr:
        left = self._parse_and()
        while self._match_kw("OR"):
            right = self._parse_and()
            left = BinaryOp("OR", left, right)
        return left

    def _parse_and(self) -> Expr:
        left = self._parse_not()
        while self._match_kw("AND"):
            right = self._parse_not()
            left = BinaryOp("AND", left, right)
        return left

    def _parse_not(self) -> Expr:
        if self._match_kw("NOT"):
            return UnaryOp("NOT", self._parse_not())
        return self._parse_comparison()

    def _parse_comparison(self) -> Expr:
        left = self._parse_add()

        # IS [NOT] NULL
        if self._match_kw("IS"):
            neg = self._match_kw("NOT")
            self._expect_kw("NULL")
            return IsNull(expr=left, negated=neg)

        # [NOT] BETWEEN / IN / LIKE
        neg = False
        if self._is_kw("NOT") and self._peek(1).kind == "KEYWORD" and self._peek(1).value in ("BETWEEN", "IN", "LIKE"):
            self._advance()
            neg = True

        if self._match_kw("BETWEEN"):
            low = self._parse_add()
            self._expect_kw("AND")
            high = self._parse_add()
            return Between(expr=left, low=low, high=high, negated=neg)

        if self._match_kw("IN"):
            self._expect_sym("(")
            if self._is_kw("SELECT"):
                sub = self.parse_select()
                self._expect_sym(")")
                return InSubquery(expr=left, subquery=sub, negated=neg)
            values: list[Expr] = []
            if not self._is_sym(")"):
                values.append(self._parse_or())
                while self._match_sym(","):
                    values.append(self._parse_or())
            self._expect_sym(")")
            return InList(expr=left, values=tuple(values), negated=neg)

        if self._match_kw("LIKE"):
            pattern = self._parse_add()
            return BinaryOp("NOT LIKE" if neg else "LIKE", left, pattern)

        if neg:
            raise ParseError(f"Unexpected NOT at position {self._peek().pos}")

        tok = self._peek()
        if tok.kind == "SYMBOL" and tok.value in ("=", "!=", "<>", "<", "<=", ">", ">="):
            op = self._advance().value
            if op == "<>":
                op = "!="
            right = self._parse_add()
            return BinaryOp(op, left, right)

        return left

    def _parse_add(self) -> Expr:
        left = self._parse_mul()
        while self._is_sym("+", "-"):
            op = self._advance().value
            right = self._parse_mul()
            left = BinaryOp(op, left, right)
        return left

    def _parse_mul(self) -> Expr:
        left = self._parse_unary()
        while self._is_sym("*", "/"):
            op = self._advance().value
            right = self._parse_unary()
            left = BinaryOp(op, left, right)
        return left

    def _parse_unary(self) -> Expr:
        if self._is_sym("+", "-"):
            op = self._advance().value
            return UnaryOp(op, self._parse_unary())
        return self._parse_primary()

    def _parse_primary(self) -> Expr:
        tok = self._peek()

        # Literals
        if tok.kind == "NUMBER":
            self._advance()
            return Literal(float(tok.value) if "." in tok.value else int(tok.value))
        if tok.kind == "STRING":
            self._advance()
            return Literal(tok.value)
        if tok.kind == "KEYWORD":
            if tok.value == "NULL":
                self._advance()
                return Literal(None)
            if tok.value == "TRUE":
                self._advance()
                return Literal(True)
            if tok.value == "FALSE":
                self._advance()
                return Literal(False)
            if tok.value == "CASE":
                return self._parse_case()
            if tok.value == "EXISTS":
                self._advance()
                self._expect_sym("(")
                sub = self.parse_select()
                self._expect_sym(")")
                return Exists(subquery=sub, negated=False)

        # Parenthesized expression or scalar subquery
        if self._match_sym("("):
            if self._is_kw("SELECT"):
                sub = self.parse_select()
                self._expect_sym(")")
                return ScalarSubquery(subquery=sub)
            expr = self._parse_or()
            self._expect_sym(")")
            return expr

        # Identifier: function call (with optional OVER), table.col, or col
        if tok.kind == "IDENT":
            name = self._advance().value
            if self._match_sym("("):
                func = self._parse_func_call(name.upper())
                if self._match_kw("OVER"):
                    return self._parse_window_expr(func)
                return func
            if self._match_sym("."):
                col = self._expect_ident()
                return ColumnRef(name=col, table=name)
            return ColumnRef(name=name, table=None)

        raise ParseError(f"Unexpected token {tok.kind}({tok.value!r}) at position {tok.pos}")

    def _parse_func_call(self, name: str) -> FuncCall:
        distinct = False
        star = False
        args: list[Expr] = []
        if self._match_sym(")"):
            return FuncCall(name=name, args=(), distinct=False, star=False)
        if self._match_sym("*"):
            star = True
            self._expect_sym(")")
            return FuncCall(name=name, args=(), distinct=False, star=True)
        if self._match_kw("DISTINCT"):
            distinct = True
        args.append(self._parse_or())
        while self._match_sym(","):
            args.append(self._parse_or())
        self._expect_sym(")")
        return FuncCall(name=name, args=tuple(args), distinct=distinct, star=star)

    def _parse_window_expr(self, func: FuncCall) -> WindowExpr:
        self._expect_sym("(")
        partition_by: list[Expr] = []
        order_by: list[OrderItem] = []
        frame: WindowFrame | None = None

        if self._match_kw("PARTITION"):
            self._expect_kw("BY")
            partition_by.append(self._parse_or())
            while self._match_sym(","):
                partition_by.append(self._parse_or())

        if self._match_kw("ORDER"):
            self._expect_kw("BY")
            order_by = self._parse_order_list()

        if self._match_kw("ROWS"):
            if self._match_kw("BETWEEN"):
                start = self._parse_frame_bound()
                self._expect_kw("AND")
                end = self._parse_frame_bound()
            else:
                start = self._parse_frame_bound()
                end = FrameBound(kind="CURRENT_ROW", offset=None)
            frame = WindowFrame(kind="ROWS", start=start, end=end)

        self._expect_sym(")")
        return WindowExpr(
            func=func,
            partition_by=tuple(partition_by),
            order_by=tuple(order_by),
            frame=frame,
        )

    def _parse_frame_bound(self) -> FrameBound:
        if self._match_kw("UNBOUNDED"):
            if self._match_kw("PRECEDING"):
                return FrameBound(kind="UNBOUNDED_PRECEDING", offset=None)
            if self._match_kw("FOLLOWING"):
                return FrameBound(kind="UNBOUNDED_FOLLOWING", offset=None)
            raise ParseError(f"Expected PRECEDING or FOLLOWING after UNBOUNDED at position {self._peek().pos}")
        if self._match_kw("CURRENT"):
            self._expect_kw("ROW")
            return FrameBound(kind="CURRENT_ROW", offset=None)
        offset = self._parse_nonneg_int("ROWS frame offset")
        if self._match_kw("PRECEDING"):
            return FrameBound(kind="PRECEDING", offset=offset)
        if self._match_kw("FOLLOWING"):
            return FrameBound(kind="FOLLOWING", offset=offset)
        raise ParseError(f"Expected PRECEDING or FOLLOWING after offset at position {self._peek().pos}")

    def _parse_case(self) -> CaseExpr:
        self._expect_kw("CASE")
        whens: list[tuple[Expr, Expr]] = []
        while self._match_kw("WHEN"):
            cond = self._parse_or()
            self._expect_kw("THEN")
            then_expr = self._parse_or()
            whens.append((cond, then_expr))
        if not whens:
            raise ParseError(f"CASE expression requires at least one WHEN clause at position {self._peek().pos}")
        else_expr: Expr | None = None
        if self._match_kw("ELSE"):
            else_expr = self._parse_or()
        self._expect_kw("END")
        return CaseExpr(whens=tuple(whens), else_expr=else_expr)


def parse_sql(sql: str) -> SelectStmt:
    """Parse a SQL SELECT statement into an immutable AST."""
    if not isinstance(sql, str) or not sql.strip():
        raise ParseError("SQL query must be a non-empty string")
    tokens = tokenize(sql)
    return _Parser(tokens).parse_top()
