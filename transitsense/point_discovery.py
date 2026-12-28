"""Opt-in, conservative public-point spelling suggestions (offline only).

This separate discovery operation does not change ordinary point_catalog
search, route selection, identifiers or coordinates. Suggested spellings are
not aliases and require explicit selection by the caller; no fuzzy address
search, private-home lookup, network requests or query storage.
"""
from __future__ import annotations

import sqlite3
import unicodedata

from . import places, point_catalog
from .map_geometry import inside_bbox

SUGGESTION_NOTE = (
    "Possible spellings from locally indexed public names only. "
    "Suggestions are not confirmed matches, aliases, street addresses or entrances. "
    "Choose a named result explicitly; its original coordinates remain unchanged."
)
MAX_VERIFY = 20
MAX_COMPACT_NAME = 100


def _distance(a: str, b: str, limit: int) -> int | None:
    """Bounded adjacent-transposition distance (optimal string alignment)."""
    if abs(len(a) - len(b)) > limit:
        return None
    previous2 = None
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        current = [i] + [limit + 1] * len(b)
        for j in range(max(1, i-limit), min(len(b), i+limit)+1):
            current[j] = min(previous[j]+1, current[j-1]+1,
                             previous[j-1]+(ca != b[j-1]))
            if i > 1 and j > 1 and ca == b[j-2] and a[i-2] == b[j-1]:
                current[j] = min(current[j], previous2[j-2]+1)
        previous2, previous = previous, current
    return previous[-1] if previous[-1] <= limit else None


def _compact_letters(value: str) -> str | None:
    # Fuzzy matching is only meaningful on a sufficiently specific public
    # name, not a short ID, address-like numeric input or punctuation syntax.
    # Preserve letters and diacritics; never transliterate or strip accents.
    compact = value.replace(" ", "")
    if (not 5 <= len(compact) <= MAX_COMPACT_NAME
            or any(unicodedata.category(c)[0] not in "LM" for c in compact)):
        return None
    return compact


def _score(query, name, cap):
    candidate = _compact_letters(places._key(name))
    if candidate is None:
        return None
    edits = _distance(query, candidate, cap)
    return edits if edits is not None and edits > 0 else None


def _indexed_candidates(conn, query, cap, *, prepared=None):
    """Bounded static scan; retain exact-ID gate for every emitted bus stop."""
    snapshot = point_catalog._prepared_for(conn, prepared)
    if snapshot is None:
        return []
    ranked = []
    for row in snapshot.rows:
        if row.compact is None:
            continue
        edits = _distance(query, row.compact, cap)
        if edits is not None and edits > 0:
            ranked.append((edits, row.key, row.sid))
    return sorted(ranked)[:MAX_VERIFY]


def search(query: str, limit: int = 10, *, bus_conn=None, prepared=None) -> dict:
    """Return existing literal results or opt-in, separately labelled suggestions.

    Never mix or silently replace literal results. Exact static IDs still use
    the original catalog. All fuzzy suggestions preserve source result shape.
    """
    normalized = places._validated_query(query, limit)
    # Reuse the immutable snapshot for literal and all exact fuzzy verification.
    # A raw connection without a supplied snapshot remains per-request only.
    if bus_conn is not None and len(normalized) >= 2 and prepared is None:
        prepared = point_catalog._prepare_stops(bus_conn)
        if prepared is None:
            bus_conn = None
    result = point_catalog.search(query, limit, bus_conn=bus_conn, prepared=prepared)
    result = {**result, "suggestions": [], "suggestion_note": SUGGESTION_NOTE}
    if result["candidates"] or result["status"] != "ok":
        return result
    # Restrict fallback to plain name-like input. NFKC supports ordinary
    # Unicode width variants while punctuation other than common name marks
    # is not accepted for fuzzy interpretation.
    if any(unicodedata.category(c)[0] not in "LMZ" and c not in "-'’."
           for c in unicodedata.normalize("NFKC", query)):
        return result
    compact = _compact_letters(normalized)
    if compact is None:
        return result
    cap = 1 if len(compact) <= 8 else 2
    ranked = []
    if result["availability"]["gazetteer"]:
        try:
            for p in places._catalog():
                edits = _score(compact, p.name, cap)
                if edits is not None:
                    ranked.append((edits, 0, places._priority(p), {"entry_type":"public_place", **p.result()}))
        except places.PlaceDataUnavailable:
            pass
    if result["availability"]["bus_stops"]:
        for edits, key, sid in _indexed_candidates(bus_conn, compact, cap, prepared=prepared):
            available, exact = point_catalog._indexed_bus_matches(
                bus_conn, sid, places._key(sid), 1, prepared=prepared)
            if available and exact and exact[0][0] == -1 and exact[0][1]["stop_id"] == sid:
                ranked.append((edits, 1, (key, sid), exact[0][1]))
    ranked.sort(key=lambda x: x[:3])
    result["suggestions"] = [
        {**row, "match_basis": "possible_spelling", "edit_distance": edits,
         "requires_explicit_selection": True}
        for edits, _, _, row in ranked[:limit]
    ]
    return result
