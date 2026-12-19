"""Frozen SQL tokenizer."""

from __future__ import annotations

from dataclasses import dataclass


class ParseError(ValueError):
    """Raised when SQL input cannot be tokenized or parsed."""


@dataclass(frozen=True)
class Token:
    kind: str  # "IDENT", "KEYWORD", "NUMBER", "STRING", "SYMBOL", "EOF"
    value: str
    pos: int


KEYWORDS = frozenset(
    {
        "SELECT",
        "DISTINCT",
        "AS",
        "FROM",
        "INNER",
        "LEFT",
        "RIGHT",
        "OUTER",
        "JOIN",
        "ON",
        "WHERE",
        "AND",
        "OR",
        "NOT",
        "IS",
        "NULL",
        "TRUE",
        "FALSE",
        "BETWEEN",
        "IN",
        "EXISTS",
        "LIKE",
        "GROUP",
        "BY",
        "HAVING",
        "ORDER",
        "ASC",
        "DESC",
        "NULLS",
        "FIRST",
        "LAST",
        "LIMIT",
        "OFFSET",
        "CASE",
        "WHEN",
        "THEN",
        "ELSE",
        "END",
        "OVER",
        "PARTITION",
        "ROWS",
        "UNBOUNDED",
        "PRECEDING",
        "CURRENT",
        "ROW",
        "FOLLOWING",
    }
)

_TWO_CHAR_SYMBOLS = frozenset({"!=", "<>", "<=", ">="})
_ONE_CHAR_SYMBOLS = frozenset({"(", ")", ",", ".", ";", "*", "+", "-", "/", "=", "<", ">"})


def tokenize(sql: str) -> list[Token]:
    tokens: list[Token] = []
    n = len(sql)
    i = 0

    while i < n:
        ch = sql[i]

        if ch.isspace():
            i += 1
            continue

        # Line comment: -- ...
        if ch == "-" and i + 1 < n and sql[i + 1] == "-":
            i += 2
            while i < n and sql[i] != "\n":
                i += 1
            continue

        # Block comment: /* ... */
        if ch == "/" and i + 1 < n and sql[i + 1] == "*":
            end = sql.find("*/", i + 2)
            if end == -1:
                raise ParseError(f"Unterminated block comment at position {i}")
            i = end + 2
            continue

        # Single-quoted string literal with '' escape
        if ch == "'":
            start = i
            i += 1
            chars: list[str] = []
            closed = False
            while i < n:
                if sql[i] == "'":
                    if i + 1 < n and sql[i + 1] == "'":
                        chars.append("'")
                        i += 2
                    else:
                        i += 1
                        closed = True
                        break
                else:
                    chars.append(sql[i])
                    i += 1
            if not closed:
                raise ParseError(f"Unterminated string literal at position {start}")
            tokens.append(Token("STRING", "".join(chars), start))
            continue

        # Double-quoted identifier
        if ch == '"':
            start = i
            i += 1
            chars = []
            closed = False
            while i < n:
                if sql[i] == '"':
                    if i + 1 < n and sql[i + 1] == '"':
                        chars.append('"')
                        i += 2
                    else:
                        i += 1
                        closed = True
                        break
                else:
                    chars.append(sql[i])
                    i += 1
            if not closed:
                raise ParseError(f"Unterminated quoted identifier at position {start}")
            tokens.append(Token("IDENT", "".join(chars).lower(), start))
            continue

        # Number literal (integer or decimal)
        if ch.isdigit():
            start = i
            while i < n and sql[i].isdigit():
                i += 1
            if i < n and sql[i] == "." and i + 1 < n and sql[i + 1].isdigit():
                i += 1
                while i < n and sql[i].isdigit():
                    i += 1
            tokens.append(Token("NUMBER", sql[start:i], start))
            continue

        # Two-char symbols
        if i + 1 < n and sql[i : i + 2] in _TWO_CHAR_SYMBOLS:
            tokens.append(Token("SYMBOL", sql[i : i + 2], i))
            i += 2
            continue

        # One-char symbols
        if ch in _ONE_CHAR_SYMBOLS:
            tokens.append(Token("SYMBOL", ch, i))
            i += 1
            continue

        # Identifier or keyword
        if ch.isalpha() or ch == "_":
            start = i
            while i < n and (sql[i].isalnum() or sql[i] == "_"):
                i += 1
            raw = sql[start:i]
            upper = raw.upper()
            if upper in KEYWORDS:
                tokens.append(Token("KEYWORD", upper, start))
            else:
                tokens.append(Token("IDENT", raw.lower(), start))
            continue

        raise ParseError(f"Unexpected character {ch!r} at position {i}")

    tokens.append(Token("EOF", "", n))
    return tokens
