"""The attributes of a pgvector command.

This is deliberately not a SQL parser. The operation, the first table, the
pgvector operator and a literal LIMIT become attributes; query text and values
never leave this module.
"""

from __future__ import annotations

import logging
import re
from typing import Any

VECTOR_OPERATORS = {
    "<->": "l2_distance",
    "<=>": "cosine_distance",
    "<#>": "inner_product",
    "<+>": "l1_distance",
    "<~>": "hamming_distance",
    "<%>": "jaccard_distance",
}
VECTOR_OP_PATTERN = re.compile(r"<->|<=>|<#>|<\+>|<~>|<%>")
# Mask literals, quoted identifiers and comments before recognizing operators.
# Dollar-quoted strings and nested comments are handled by the scanner below.
_SQL_TOKEN = re.compile(
    r"--[^\n]*|/\*|\$[A-Za-z_][A-Za-z_0-9]*\$|\$\$|"
    r"'(?:''|\\.|[^'\\])*'|\"(?:\"\"|[^\"])*\"",
    re.DOTALL,
)
_OPERATION = re.compile(r"\b(?:INSERT|UPDATE|DELETE|SELECT)\b", re.IGNORECASE)
_OPERATION_NAMES = {"INSERT": "insert", "UPDATE": "update", "DELETE": "delete", "SELECT": "query"}
_TABLE = re.compile(r"\b(?:FROM|INTO|UPDATE)\s+(\w+)", re.IGNORECASE)
_LIMIT_TOKEN = re.compile(r"[();]|\bLIMIT\s+(\d+)\b", re.IGNORECASE)
_SUBQUERY = re.compile(r"\(\s*(?:SELECT|WITH)\b", re.IGNORECASE)


def _structure(query: str) -> str:
    """Remove SQL data before best-effort structural matching."""
    parts = []
    position = 0
    while match := _SQL_TOKEN.search(query, position):
        parts.append(query[position : match.start()])
        token = match.group()
        end = match.end()
        if token == "/*":
            depth = 1
            while depth and end < len(query):
                next_token = re.search(r"/\*|\*/", query[end:])
                if next_token is None:
                    end = len(query)
                    break
                depth += 1 if next_token.group() == "/*" else -1
                end += next_token.end()
        elif token.startswith("$"):
            closing = query.find(token, end)
            end = len(query) if closing < 0 else closing + len(token)
        # A quoted name keeps its place, so the word after it is not the table.
        parts.append(' "" ' if token.startswith('"') else " ")
        position = end
    parts.append(query[position:])
    return "".join(parts)


def _search_limit(structure: str, vector_start: int) -> int | None:
    """The literal LIMIT of the query or subquery that holds the vector operator."""
    opened = []
    for match in _LIMIT_TOKEN.finditer(structure):
        token = match.group()
        behind = match.start() > vector_start
        if token == "(":
            opened.append(match.start())
        elif token == ")":
            start = opened.pop() if opened else 0
            if behind and start < vector_start and _SUBQUERY.match(structure, start):
                return None
        elif token == ";":
            if behind:
                return None
        elif behind and (not opened or opened[-1] < vector_start):
            limit = int(match.group(1))
            return limit if limit <= 2**63 - 1 else None
    return None


def query_attributes(query: Any, cursor: Any = None) -> dict:
    """Read the metadata of a pgvector command; ``{}`` for any other command."""
    try:
        if isinstance(query, bytes):
            query = query.decode("utf-8", "replace")
        elif hasattr(query, "as_string"):
            query = query.as_string(cursor)
        if not isinstance(query, str) or not VECTOR_OP_PATTERN.search(query):
            return {}
        # Bound enrichment work; the driver still receives the complete query.
        structure = _structure(query[: 2**20])
        vector = VECTOR_OP_PATTERN.search(structure)
        if not vector:
            return {}
        found = {word.upper() for word in _OPERATION.findall(structure)}
        attributes = {
            "db.operation.name": next(
                (name for word, name in _OPERATION_NAMES.items() if word in found), "unknown"
            ),
            "db.vector.extension": "pgvector",
            "db.vector.operator": vector.group(),
            "db.vector.distance_type": VECTOR_OPERATORS[vector.group()],
            "db.vector.query.metric": VECTOR_OPERATORS[vector.group()],
        }
        if table := _TABLE.search(structure):
            attributes["db.vector.collection.name"] = table.group(1)
        if re.search(
            r"ORDER\s+BY\b[^;]*" + re.escape(vector.group()),
            structure,
            re.IGNORECASE,
        ):
            attributes["db.vector.query.type"] = "similarity_search"
        top_k = _search_limit(structure, vector.start())
        if top_k is not None:
            attributes["db.vector.query.top_k"] = top_k
        return attributes
    except Exception:  # noqa: BLE001 - metadata is best-effort; never block the driver
        # Fail open. Error strings/tracebacks can contain SQL and credentials,
        # so the diagnostic deliberately omits exception details.
        logging.getLogger(__name__).warning("Could not enrich pgvector query metadata")
        return {}


def detect_vector_operation(query: Any) -> tuple[str, dict] | None:
    """Compatibility helper; only structural vector metadata is returned."""
    attributes = query_attributes(query)
    distance = attributes.get("db.vector.distance_type")
    return (distance, attributes) if distance else None
