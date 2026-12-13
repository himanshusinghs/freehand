"""Rank one MCP server's tools against a plain-text query, so a caller can load one schema instead of the catalog.

Pure functions only: the command line fetches or reads the catalog and prints the lines. Name terms weigh 3x
description terms. SQLite FTS5 `bm25` ranks when the Python build has FTS5, and a keyword count when it does not.
"""
from __future__ import annotations

import json
import re
import unicodedata
from typing import Any

try:
    import sqlite3
except ImportError:                  # a Python built without SQLite, like some bundled builds: the keyword fallback
    sqlite3 = None  # type: ignore[assignment]

LIMIT = 5
DESCRIPTION_CHARS = 120
NAME_WEIGHT = 3.0


class QueryError(ValueError):
    pass


class CatalogError(ValueError):
    pass


def terms(text: str) -> list[str]:
    """Distinct lower-case word terms. `_`, `-` and `.` split an identifier into its words; a camelCase word is kept
    whole and also split, so `PromQL` matches `promql` and `getUser` matches `user`."""
    found = []
    for word in re.findall(r"[^\W_]+", text):
        found.append(word.lower())
        found += re.sub(r"(?<=[^\W_])(?=[A-Z][a-z])|(?<=[a-z0-9])(?=[A-Z])", " ", word).lower().split()
    return list(dict.fromkeys(found))


def parse_catalog(text: str) -> list[dict[str, Any]]:
    """The JSON of `mcp tools NAME --json`. Malformed input is an error rather than an empty catalog; the messages
    never quote the file's content."""
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise CatalogError(f"not valid JSON ({type(exc).__name__} at line {getattr(exc, 'lineno', '?')})") from None
    if not isinstance(data, list):
        raise CatalogError("not a JSON array of tools (save one with `freehand mcp tools NAME --json`)")
    for n, tool in enumerate(data):
        if not isinstance(tool, dict):
            raise CatalogError(f"entry {n} is not a tool object")
        if not isinstance(tool.get("name"), str) or not tool["name"].strip():
            raise CatalogError(f"entry {n} has no name")
        if tool.get("description") is not None and not isinstance(tool["description"], str):
            raise CatalogError(f"entry {n} has a description that is not text")
    return data


def rank(tools: list[dict[str, Any]], query: str, limit: int = LIMIT) -> list[dict[str, Any]]:
    """At most `limit` tools, best first; ties go by name. An exact name match wins alone."""
    q = query.strip()
    if not q:
        raise QueryError("the query is empty")
    exact = [t for t in tools if t["name"] == q]
    if exact:
        return exact[:1]
    folded = sorted((t for t in tools if t["name"].casefold() == q.casefold()), key=lambda t: t["name"])
    if folded:
        return folded[:limit]
    wanted = terms(q)
    if not wanted:
        raise QueryError("the query has no words to search for")
    try:
        order = _bm25(tools, wanted)
    except _NoFts5:
        order = _keywords(tools, wanted)
    return [tools[i] for i in order[:limit]]


class _NoFts5(Exception):
    pass


def _bm25(tools: list[dict[str, Any]], wanted: list[str]) -> list[int]:
    if sqlite3 is None:
        raise _NoFts5()
    db = sqlite3.connect(":memory:")
    try:
        try:
            db.execute("CREATE VIRTUAL TABLE tool USING fts5(name, description)")
        except sqlite3.OperationalError as exc:
            if "fts5" in str(exc).lower():          # only a build without FTS5 falls back; other errors are real
                raise _NoFts5() from None
            raise
        db.executemany("INSERT INTO tool(rowid, name, description) VALUES (?, ?, ?)",
                       [(i, " ".join(terms(t["name"])), " ".join(terms(str(t.get("description") or ""))))
                        for i, t in enumerate(tools)])
        # each term quoted and the whole bound as a parameter: the query is text, never FTS or SQL syntax
        match = " OR ".join('"' + w.replace('"', '""') + '"' for w in wanted)
        rows = db.execute("SELECT rowid, bm25(tool, ?, 1.0) FROM tool WHERE tool MATCH ?",
                          (NAME_WEIGHT, match)).fetchall()
    finally:
        db.close()
    return [i for i, _ in sorted(rows, key=lambda r: (r[1], tools[r[0]]["name"], r[0]))]


def _keywords(tools: list[dict[str, Any]], wanted: list[str]) -> list[int]:
    scored = []
    for i, t in enumerate(tools):
        name, description = set(terms(t["name"])), set(terms(str(t.get("description") or "")))
        score = sum(NAME_WEIGHT * (w in name) + (w in description) for w in wanted)
        if score:
            scored.append((-score, t["name"], i))
    return [i for _, _, i in sorted(scored)]


_BIDI = set("\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")


def _clean(text: str, limit: int | None = None) -> str:
    """One line with no terminal control characters: whitespace runs (line breaks too) become one space and other
    control characters are shown escaped, so a tool's text cannot move the cursor or recolour the terminal. `limit`
    caps the shown characters without cutting an escape in half."""
    out, size = [], 0
    for c in " ".join(text.split()):
        if unicodedata.category(c) == "Cc" or c in _BIDI:
            c = f"\\x{ord(c):02x}" if ord(c) < 256 else f"\\u{ord(c):04x}"
        if limit is not None and size + len(c) > limit:
            break
        out.append(c)
        size += len(c)
    return "".join(out)


def line(tool: dict[str, Any]) -> str:
    """The exact name, then up to 120 characters of description."""
    return f"{_clean(tool['name'])}  {_clean(str(tool.get('description') or ''), DESCRIPTION_CHARS).rstrip()}".rstrip()
