"""The second net: before a query reaches Athena, check that it is one
read-only statement and touches only the databases the user's role is meant
for. IAM on the user's role is the real guard (a general session cannot read
curated_pii whatever the SQL says); this check catches the model's mistakes
early and gives it a reason it can act on.

A small tokenizer, not a full SQL parser (no new dependency): strings,
quoted identifiers and comments are recognised so that nothing inside them
counts, and every table reference after FROM, JOIN or a comma in a FROM
list must be <database>.<table> (or awsdatacatalog.<database>.<table>) with
an allowed database, or the name of a CTE defined in the same query. When
in doubt it refuses: the model gets the reason and writes simpler SQL.
"""

import re


class SqlRejected(Exception):
    """The query is not allowed; the message says why, in Bulgarian, and goes
    back to the model."""


_TOKEN = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<line_comment>--[^\n]*)
  | (?P<block_comment>/\*.*?\*/)
  | (?P<string>'(?:[^']|'')*')
  | (?P<qident>"(?:[^"]|"")*"|`(?:[^`]|``)*`)
  | (?P<number>\d+(?:\.\d*)?(?:[eE][+-]?\d+)?|\.\d+)
  | (?P<word>[A-Za-z_][A-Za-z0-9_$]*)
  | (?P<punct>[(),;.])
  | (?P<op>[^\sA-Za-z0-9_(),;.'"`]+)
    """,
    re.VERBOSE | re.DOTALL,
)

# Anywhere in the query, these mean it is not a plain read.
_FORBIDDEN = {
    "INSERT", "UPDATE", "DELETE", "MERGE", "CREATE", "DROP", "ALTER", "UNLOAD",
    "GRANT", "REVOKE", "CALL", "EXECUTE", "PREPARE", "DEALLOCATE", "MSCK",
    "VACUUM", "OPTIMIZE", "TRUNCATE",
}

# A "(" after one of these opens a subquery or a group, not a function call.
_NOT_FUNCTIONS = {
    "FROM", "JOIN", "IN", "EXISTS", "AS", "ON", "AND", "OR", "NOT", "SELECT",
    "WHERE", "UNION", "ALL", "ANY", "SOME", "WITH", "LATERAL", "VALUES",
    "HAVING", "BY", "THEN", "ELSE", "WHEN", "CASE", "INTERSECT", "EXCEPT",
    "DISTINCT", "IS", "LIKE", "BETWEEN", "USING", "RECURSIVE",
}

# Clauses that end a FROM list at the same level.
_END_OF_FROM = {
    "WHERE", "GROUP", "ORDER", "HAVING", "LIMIT", "UNION", "INTERSECT",
    "EXCEPT", "WINDOW", "OFFSET", "FETCH", "SELECT",
}

CATALOG = "awsdatacatalog"


def _tokens(sql: str) -> list[tuple[str, str]]:
    out = []
    pos = 0
    while pos < len(sql):
        m = _TOKEN.match(sql, pos)
        if not m or (m.lastgroup == "op" and "/*" in m.group()):
            # an unterminated string, identifier or comment
            raise SqlRejected("Заявката не може да бъде разчетена (незатворени кавички или коментар).")
        kind = m.lastgroup
        pos = m.end()
        if kind in ("ws", "line_comment", "block_comment"):
            continue
        out.append((kind, m.group()))
    return out


def _name(tok: tuple[str, str]) -> str | None:
    kind, value = tok
    if kind == "word":
        return value.lower()
    if kind == "qident":
        q = value[0]
        return value[1:-1].replace(q + q, q).lower()
    return None


def _is(tok, kind, value=None) -> bool:
    return tok[0] == kind and (value is None or tok[1].upper() == value)


def _cte_names(toks) -> set[str]:
    """Names defined as `name AS (` or `name (cols) AS (`."""
    names = set()
    for i, tok in enumerate(toks):
        name = _name(tok)
        if name is None:
            continue
        j = i + 1
        if j < len(toks) and _is(toks[j], "punct", "("):
            depth = 0
            while j < len(toks):
                if _is(toks[j], "punct", "("):
                    depth += 1
                elif _is(toks[j], "punct", ")"):
                    depth -= 1
                    if depth == 0:
                        break
                j += 1
            j += 1
        if (
            j + 1 < len(toks)
            and _is(toks[j], "word", "AS")
            and _is(toks[j + 1], "punct", "(")
        ):
            names.add(name)
    return names


def _check_table(toks, j, allowed: set[str], ctes: set[str]) -> None:
    if j >= len(toks):
        raise SqlRejected("Заявката свършва след FROM/JOIN.")
    tok = toks[j]
    if _is(tok, "punct", "("):
        # A subquery's own FROM is checked as the walk goes on. But SQL also
        # allows a table in parentheses, "JOIN (raw.x) ON ...": look inside.
        k = j
        while k < len(toks) and _is(toks[k], "punct", "("):
            k += 1
        if k < len(toks) and toks[k][0] == "word" and toks[k][1].upper() in ("SELECT", "WITH", "VALUES"):
            return
        _check_table(toks, k, allowed, ctes)
        return
    if _is(tok, "word", "UNNEST") or _is(tok, "word", "LATERAL"):
        return
    if _is(tok, "word", "TABLE"):
        raise SqlRejected("Табличните функции (TABLE(...)) не са разрешени.")

    parts = []
    while True:
        name = _name(toks[j]) if j < len(toks) else None
        if name is None:
            raise SqlRejected("След FROM/JOIN се очаква име на таблица.")
        parts.append(name)
        if j + 2 < len(toks) and _is(toks[j + 1], "punct", "."):
            j += 2
            continue
        break

    shown = ".".join(parts)
    if len(parts) == 1:
        if parts[0] in ctes:
            return
        raise SqlRejected(
            f"Таблицата „{shown}“ е без база данни. Пишете <база>.<таблица>, "
            f"например marts.{parts[0]}. Разрешени бази: {', '.join(sorted(allowed))}."
        )
    if len(parts) == 2:
        database = parts[0]
    elif len(parts) == 3:
        if parts[0] != CATALOG:
            raise SqlRejected(f"Каталогът „{parts[0]}“ не е разрешен.")
        database = parts[1]
    else:
        raise SqlRejected(f"Името „{shown}“ не е разпознато като таблица.")
    if database not in allowed:
        raise SqlRejected(
            f"Базата данни „{database}“ не е разрешена. Разрешени: {', '.join(sorted(allowed))}."
        )


def check_sql(sql: str, allowed_databases) -> None:
    """Raises SqlRejected unless `sql` is a single SELECT/WITH query that reads
    only from `allowed_databases`."""
    allowed = {d.lower() for d in allowed_databases}
    toks = _tokens(sql or "")
    if not toks:
        raise SqlRejected("Празна заявка.")

    # One statement: a single trailing semicolon at most.
    if _is(toks[-1], "punct", ";"):
        toks = toks[:-1]
    if any(_is(t, "punct", ";") for t in toks):
        raise SqlRejected("Разрешена е само една заявка наведнъж.")
    if not toks:
        raise SqlRejected("Празна заявка.")

    first = next((t for t in toks if not _is(t, "punct", "(")), None)
    if first is None or not (_is(first, "word", "SELECT") or _is(first, "word", "WITH")):
        raise SqlRejected("Разрешени са само заявки за четене (SELECT или WITH).")

    for kind, value in toks:
        if kind == "word" and value.upper() in _FORBIDDEN:
            raise SqlRejected(f"„{value.upper()}“ не е разрешено: само четене на данни.")

    ctes = _cte_names(toks)
    stack: list[str] = []  # "func" or "group" per open parenthesis
    in_from: set[int] = set()  # depths at which a FROM list is open

    for i, tok in enumerate(toks):
        kind, value = tok
        upper = value.upper() if kind == "word" else None

        if _is(tok, "punct", "("):
            prev = toks[i - 1] if i else None
            is_func = prev is not None and (
                prev[0] == "qident" or (prev[0] == "word" and prev[1].upper() not in _NOT_FUNCTIONS)
            )
            stack.append("func" if is_func else "group")
            continue
        if _is(tok, "punct", ")"):
            in_from.discard(len(stack))
            if stack:
                stack.pop()
            continue

        depth = len(stack)
        if upper == "SELECT" and stack and stack[-1] == "func":
            stack[-1] = "group"  # a subquery written straight inside a call
        if upper in _END_OF_FROM:
            in_from.discard(depth)
        if upper == "FROM" and not (stack and stack[-1] == "func"):
            # FROM inside extract(...), trim(...), substring(...) is not a table
            _check_table(toks, i + 1, allowed, ctes)
            in_from.add(depth)
        elif upper == "JOIN":
            _check_table(toks, i + 1, allowed, ctes)
        elif _is(tok, "punct", ",") and depth in in_from:
            _check_table(toks, i + 1, allowed, ctes)
