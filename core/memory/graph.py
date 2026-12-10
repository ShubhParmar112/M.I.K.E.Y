"""The knowledge graph: who and what appears together in memory (Gen 5).

A projection over the log with one table, `graph_mentions(event_id, entity, label)`.
There is no edge table: two entities are related when one memory mentions both, so
every edge is made of the memories that prove it and disappears when they do.

The extractor is deterministic. It reads capitalised names, acronyms and email
addresses:

    "Shubh Parmar met Dr Rao at NMIMS." -> Shubh Parmar, Dr Rao, NMIMS

shortcut: names typed in lower case, and names in Hindi, are not found; move to a
model-based extractor once one beats this on a labelled set.
"""

from __future__ import annotations

import re
import sqlite3
from typing import Any

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_WORD = r"[A-Z][\w'’&-]*(?:\.[A-Z]\w*)*"
_NAME = re.compile(rf"\b{_WORD}(?: {_WORD})*")
_SENTENCE_START = re.compile(r"(?:^|[.!?:;\n\-*#>|\"“(]\s*)$")
_IGNORE = frozenset(
    """i i'm i'll i've a an the this that these those it he she we you they my your our his her
    their and or but if when where what who why how yes no ok okay not is are was were do does did
    can could will would should please thanks hey hi hello so then there here
    monday tuesday wednesday thursday friday saturday sunday january february march april may june
    july august september october november december from to subject date""".split()
)


def extract(text: str) -> dict[str, str]:
    """Entities in `text`, as {key: label}. The key is the case-folded label."""
    found: dict[str, str] = {}

    def keep(label: str) -> None:
        label = re.sub(r"['’]s$", "", label).strip("'’&-")
        if len(label) > 1:
            found.setdefault(label.casefold(), label)

    for m in _EMAIL.finditer(text):
        keep(m.group())
    text = _EMAIL.sub(" ", text)
    for m in _NAME.finditer(text):
        words = m.group().split(" ")
        opens = bool(_SENTENCE_START.search(text[max(0, m.start() - 12) : m.start()]))
        while words and words[0].casefold() in _IGNORE:
            words.pop(0)
            opens = False  # what follows "The" is capitalised on purpose
        while words and words[-1].casefold() in _IGNORE:
            words.pop()
        # One capitalised word opening a sentence is usually just a word.
        if not words or (len(words) == 1 and opens and sum(c.isupper() for c in words[0]) < 2):
            continue
        keep(" ".join(words))
    return found


def project(conn: sqlite3.Connection, event_id: str, text: str) -> None:
    conn.executemany(
        "INSERT OR IGNORE INTO graph_mentions (event_id, entity, label) VALUES (?, ?, ?)",
        [(event_id, key, label) for key, label in extract(text).items()],
    )


def related(conn: sqlite3.Connection, name: str, limit: int = 20) -> dict[str, Any] | None:
    """What `name` appears with, strongest first, with the memories that show it."""
    key = name.strip().casefold()
    if not key:
        return None
    row = conn.execute(
        "SELECT entity, MIN(label) AS label, COUNT(*) AS n FROM graph_mentions "
        "WHERE entity = ? OR instr(entity, ?) > 0 GROUP BY entity "
        "ORDER BY entity = ? DESC, n DESC LIMIT 1",
        (key, key, key),
    ).fetchone()
    if row is None:
        return None
    rows = conn.execute(
        "SELECT b.entity, MIN(b.label) AS label, COUNT(*) AS n, "
        "MIN(m.trusted) AS trusted, GROUP_CONCAT(b.event_id) AS ids "
        "FROM graph_mentions a JOIN graph_mentions b "
        "ON a.event_id = b.event_id AND b.entity != a.entity "
        "JOIN memory_fts m ON m.event_id = b.event_id "
        "WHERE a.entity = ? GROUP BY b.entity ORDER BY n DESC, label LIMIT ?",
        (row["entity"], max(1, min(limit, 100))),
    ).fetchall()
    return {
        "entity": row["label"],
        "memories": row["n"],
        "related": [
            {
                "entity": r["label"],
                "weight": r["n"],
                "trusted": bool(int(r["trusted"])),
                "events": r["ids"].split(",")[:5],
            }
            for r in rows
        ],
    }


def top(conn: sqlite3.Connection, limit: int = 30) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT MIN(label) AS label, COUNT(*) AS n FROM graph_mentions "
        "GROUP BY entity ORDER BY n DESC, label LIMIT ?",
        (max(1, min(limit, 200)),),
    ).fetchall()
    return [{"entity": r["label"], "memories": r["n"]} for r in rows]
