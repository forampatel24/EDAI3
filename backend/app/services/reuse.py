"""Reusable saved content — semantic matching helpers.

The reuse feature lets a user skip an LLM call when a new request is
equivalent to content they already saved. Matching reuses the local MiniLM
embedding model (no API cost) and compares by cosine similarity.

This module keeps the decision logic pure and dependency-light so it can be
unit tested without a database or a model: only :func:`embed_signature`
touches the embedding model.
"""

from __future__ import annotations

import math
import re
from typing import Any, Optional, Sequence

#: Cosine similarity at or above which a saved item is considered equivalent.
REUSE_THRESHOLD = 0.86

_DIFFICULTY_LADDER = {"easy": "medium", "medium": "hard"}

_WHITESPACE = re.compile(r"\s+")


def normalize_text(value: Any) -> str:
    """Lowercase and collapse whitespace so trivial formatting differences match."""
    return _WHITESPACE.sub(" ", str(value or "")).strip().lower()


def signature_text(
    kind: str,
    topic: str,
    subject: str = "",
    objectives: str = "",
    custom_instructions: str = "",
) -> str:
    """Build the normalized text whose embedding identifies a saved item.

    Blank parts are dropped so an absent subject or objectives does not dilute
    the signature.
    """
    parts = [kind, topic, subject, objectives, custom_instructions]
    return " ".join(p for p in (normalize_text(x) for x in parts) if p)


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    """Cosine similarity of two vectors. Returns 0.0 for empty or mismatched input."""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b):
        dot += x * y
        na += x * x
        nb += y * y
    if na <= 0.0 or nb <= 0.0:
        return 0.0
    return dot / (math.sqrt(na) * math.sqrt(nb))


def best_match(
    query_vec: Sequence[float],
    candidates: Sequence[dict],
    threshold: float = REUSE_THRESHOLD,
) -> tuple[Optional[Any], float]:
    """Return ``(ref, score)`` for the best candidate at or above ``threshold``.

    Each candidate is ``{"ref": <anything>, "vec": <list[float]>}``. Candidates
    with an empty vector are skipped. When nothing clears the threshold the
    result is ``(None, best_score)`` so callers can log how close they got.
    """
    best_ref: Optional[Any] = None
    best_score = 0.0
    for candidate in candidates or []:
        vec = candidate.get("vec") or []
        if not vec:
            continue
        score = cosine(query_vec, vec)
        if score > best_score:
            best_score = score
            best_ref = candidate.get("ref")
    if best_ref is not None and best_score >= threshold:
        return best_ref, best_score
    return None, best_score


def next_difficulty(level: Optional[str]) -> Optional[str]:
    """Next difficulty up the ladder, or None when there is nothing harder."""
    return _DIFFICULTY_LADDER.get(normalize_text(level))


def embed_signature(text: str) -> list[float]:
    """Embed a signature with the local model. Blank text returns no vector.

    Imported lazily so the pure helpers above stay importable without loading
    the embedding model (and so tests that only exercise matching stay fast).
    """
    if not text or not text.strip():
        return []
    from .embeddings import embed_texts

    return embed_texts([text])[0]

