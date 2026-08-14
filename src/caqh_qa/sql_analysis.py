"""Structural analysis of the SUT's SQL constants.

sqlglot gives a real parse tree where it can; a small number of checks fall back
to normalised-text inspection because the SUT emits T-SQL with a leading
`declare @LChangedOn ...` statement and f-string placeholders. Fallbacks are
explicitly marked.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import cached_property

import sqlglot
from sqlglot import exp

DECLARE_RE = re.compile(r"^\s*declare\s+@\w+\s+\w+\s*=\s*'[^']*'\s*;", re.IGNORECASE)
PLACEHOLDER_RE = re.compile(r"\{[a-zA-Z_][\w]*\}")
TODO_MARKER = "TODO_POPULATE_FROM_CONSTANTS"


@dataclass(frozen=True)
class JoinInfo:
    alias: str
    table: str
    kind: str            # "LEFT" | "INNER" | ""
    on_sql: str


class SqlAnalyzer:
    """Wraps one SQL string with structural queries used by the L0 guardrails."""

    def __init__(self, sql: str, *, name: str = "<sql>", dialect: str = "tsql") -> None:
        self.name = name
        self.raw = sql
        self.dialect = dialect

    # ---------------------------------------------------------------- text

    @cached_property
    def normalised(self) -> str:
        """Whitespace-collapsed, placeholders neutralised, DECLARE stripped."""
        text = PLACEHOLDER_RE.sub("0", self.raw)
        text = DECLARE_RE.sub("", text)
        return re.sub(r"\s+", " ", text).strip()

    @cached_property
    def lowered(self) -> str:
        return self.normalised.lower()

    @property
    def is_populated(self) -> bool:
        return bool(self.raw.strip()) and TODO_MARKER not in self.raw

    def contains(self, needle: str, *, case_sensitive: bool = False) -> bool:
        hay = self.normalised if case_sensitive else self.lowered
        return (needle if case_sensitive else needle.lower()) in hay

    # ---------------------------------------------------------------- parse

    @cached_property
    def parsed(self) -> exp.Expression | None:
        try:
            statements = sqlglot.parse(self.normalised, dialect=self.dialect)
        except Exception:  # noqa: BLE001 - parse failure is a reportable condition
            return None
        selects = [s for s in statements if s is not None and s.find(exp.Select)]
        return selects[-1] if selects else None

    @property
    def parse_ok(self) -> bool:
        return self.parsed is not None

    @cached_property
    def root_select(self) -> exp.Select | None:
        return self.parsed.find(exp.Select) if self.parsed else None

    # ------------------------------------------------------------ features

    @cached_property
    def has_distinct(self) -> bool:
        sel = self.root_select
        if sel is not None:
            return sel.args.get("distinct") is not None
        return bool(re.search(r"select\s+distinct", self.lowered))  # fallback

    @cached_property
    def has_select_star(self) -> bool:
        if self.parsed is not None:
            return any(
                isinstance(e, exp.Star) for s in self.parsed.find_all(exp.Select)
                for e in s.expressions
            )
        return bool(re.search(r"select\s+\*", self.lowered))  # fallback

    @cached_property
    def count_arguments(self) -> list[str]:
        """SQL text of every COUNT(...) argument, e.g. ['*'] or ['DISTINCT p.PractitionerID']."""
        if self.parsed is None:
            return re.findall(r"count\s*\(([^)]*)\)", self.lowered)  # fallback
        out: list[str] = []
        for node in self.parsed.find_all(exp.Count):
            arg = node.this
            text = arg.sql(dialect=self.dialect) if arg is not None else "*"
            if node.args.get("distinct"):
                text = f"DISTINCT {text}"
            out.append(text)
        return out

    @cached_property
    def joins(self) -> list[JoinInfo]:
        if self.parsed is None:
            return []
        out: list[JoinInfo] = []
        for select in self.parsed.find_all(exp.Select):
            for join in select.args.get("joins") or []:
                target = join.this
                table = ""
                alias = ""
                if isinstance(target, exp.Table):
                    table = target.name
                    alias = target.alias_or_name
                elif isinstance(target, exp.Subquery):
                    table = "<subquery>"
                    alias = target.alias_or_name
                on = join.args.get("on")
                out.append(
                    JoinInfo(
                        alias=alias,
                        table=table,
                        kind=(join.side or "").upper(),
                        on_sql=on.sql(dialect=self.dialect) if on is not None else "",
                    )
                )
        return out

    @cached_property
    def joined_aliases(self) -> set[str]:
        return {j.alias for j in self.joins if j.alias}

    def column_refs(self, *, exclude_on_of: str | None = None) -> list[tuple[str, str]]:
        """(table_alias, column_name) pairs. Optionally skip one alias's own ON clause."""
        if self.parsed is None:
            return []
        skip_nodes: set[int] = set()
        if exclude_on_of:
            for select in self.parsed.find_all(exp.Select):
                for join in select.args.get("joins") or []:
                    target = join.this
                    if getattr(target, "alias_or_name", None) == exclude_on_of:
                        on = join.args.get("on")
                        if on is not None:
                            skip_nodes = {id(n) for n in on.walk()}
        refs: list[tuple[str, str]] = []
        for col in self.parsed.find_all(exp.Column):
            if id(col) in skip_nodes:
                continue
            if col.table:
                refs.append((col.table, col.name))
        return refs

    @cached_property
    def functionally_dead_aliases(self) -> set[str]:
        """Joined aliases whose only surviving references are Archived guards.

        Iterated to a fixed point so an alias kept alive solely by another dead
        join's ON clause is also reported.
        """
        if self.parsed is None:
            return set()
        alive = set(self.joined_aliases)
        dead: set[str] = set()
        for _ in range(len(alive) + 1):
            newly: set[str] = set()
            for alias in sorted(alive):
                refs = [
                    (tbl, colname)
                    for tbl, colname in self.column_refs(exclude_on_of=alias)
                    if tbl == alias
                ]
                meaningful = [
                    c for _, c in refs
                    if c.lower() != "archived" and not c.lower().endswith("_archived")
                ]
                on_from_alive = any(
                    alias in j.on_sql.replace(" ", "")
                    for j in self.joins
                    if j.alias in (alive - {alias}) - dead
                )
                if not meaningful and not on_from_alive:
                    newly.add(alias)
            if not (newly - dead):
                break
            dead |= newly
            alive -= newly
        return dead

    # --------------------------------------------------- window / subquery

    @cached_property
    def window_selects(self) -> list[exp.Select]:
        """Every SELECT that contains a window function (ROW_NUMBER etc.)."""
        if self.parsed is None:
            return []
        out: list[exp.Select] = []
        for win in self.parsed.find_all(exp.Window):
            parent = win.parent_select
            if parent is not None and parent not in out:
                out.append(parent)
        return out

    def select_contains_predicate(self, select: exp.Select, needle: str) -> bool:
        """Does this SELECT's own joins/WHERE mention `needle` (case-insensitive)?"""
        chunks: list[str] = []
        for join in select.args.get("joins") or []:
            chunks.append(join.sql(dialect=self.dialect))
        where = select.args.get("where")
        if where is not None:
            chunks.append(where.sql(dialect=self.dialect))
        blob = re.sub(r"\s+", " ", " ".join(chunks)).lower()
        return needle.lower() in blob

    # --------------------------------------------------------- convenience

    @cached_property
    def archived_predicates(self) -> list[str]:
        """Every `X.Archived ...` predicate as normalised text."""
        pattern = re.compile(
            r"\(?\s*(?:\w+\.)?\w*archived\w*\s*(?:=|<>)\s*'[^']*'"
            r"(?:\s+or\s+(?:\w+\.)?\w*archived\w*\s+is\s+null)?\s*\)?",
            re.IGNORECASE,
        )
        return [re.sub(r"\s+", " ", m.group(0)).strip() for m in pattern.finditer(self.normalised)]

    @cached_property
    def in_clause_literals(self) -> list[str]:
        """Contents of every `IN ( ... )`."""
        return [
            re.sub(r"\s+", " ", m.group(1)).strip()
            for m in re.finditer(r"\bin\s*\(([^()]*)\)", self.normalised, re.IGNORECASE)
        ]

    def __repr__(self) -> str:  # pragma: no cover
        return f"SqlAnalyzer(name={self.name!r}, parse_ok={self.parse_ok})"