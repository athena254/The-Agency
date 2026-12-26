"""Small, dependency-free lexical query helper for the Agency Memory Service.

Query text is always treated as text: tokens are quoted before being passed to
FTS5 so external input cannot inject match syntax.
"""

from __future__ import annotations

import re

_TERM_PATTERN = re.compile(r"[A-Za-z0-9_]+")
_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "has",
        "in",
        "is",
        "it",
        "of",
        "on",
        "or",
        "that",
        "the",
        "to",
        "was",
        "were",
        "will",
        "with",
    }
)


def tokenize(text: str) -> list[str]:
    """Split text into meaningful lowercase tokens."""

    out: list[str] = []
    for raw in _TERM_PATTERN.findall(text):
        parts = re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?=[A-Z]|$)|\d+", raw) or [raw]
        for part in parts:
            low = part.lower()
            # Digit chunks of an alphanumeric run (the "31" in an ID-like
            # token) prefix-match unrelated records; exact-ID search is
            # handled before the lexical supplement.
            if low and low not in _STOPWORDS and len(low) >= 2 and not low.isdigit():
                out.append(low)
    seen: set[str] = set()
    unique: list[str] = []
    for token in out:
        if token not in seen:
            seen.add(token)
            unique.append(token)
    return unique


def build_fts_match(query: str) -> str:
    """Build a safe FTS5 MATCH expression from untrusted query text."""

    tokens = tokenize(query) or [token.lower() for token in _TERM_PATTERN.findall(query) if token]
    return " OR ".join(f'"{token}"*' for token in tokens)


__all__ = ["build_fts_match", "tokenize"]
