"""Curriculum-Grounded Generation Score (CGGS) — pure, offline scoring.

CGGS rates how well a generated study pack satisfies *curriculum-grounded*
generation, not fluency. It combines four dimensions in ``[0, 1]``:

    ES  Evidence Support      claims supported by the retrieved sources
    CA  Curriculum Alignment  response targets the asked syllabus topic/scope
    CC  Citation Coverage     important content carries valid, traceable refs
    SC  Scope Compliance      stays inside the curriculum boundary

This module is intentionally independent of ``app`` at import time; the one
application helper it needs (``key_terms``) is imported lazily, matching
``evals/__init__.py`` and ``evals/judge.py``. It has no matplotlib/network deps.
"""

from __future__ import annotations

import re
from typing import Any, Callable, Mapping, Optional

DIMENSION_KEYS = ("es", "ca", "cc", "sc")
DEFAULT_WEIGHTS = {"es": 0.35, "ca": 0.25, "cc": 0.20, "sc": 0.20}
ALIGNMENT_PENALTY = 0.25
NOT_VALIDATED_LABEL = "judge-based proxy — not yet validated against teacher judgments"

#: The factual fields of a study pack, each counted once by Citation Coverage.
FACTUAL_FIELDS = (
    "explanation",
    "key_concepts",
    "worked_examples",
    "descriptive_answers",
    "revision_notes",
)

_INLINE_CITATION_RE = re.compile(r"\[source\s*:", re.IGNORECASE)
_TOKEN_RE = re.compile(r"[a-zA-Z0-9]+")
_WORD_RE = re.compile(r"[^a-z0-9]")

# Longest / most specific first so "actions" strips "ation" before "s".
_SUFFIXES = (
    "ations", "ation", "ingly", "edly", "ness", "ment", "ance", "ence",
    "ity", "ies", "ing", "ed", "ly", "al", "s",
)


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------


def _stringify(item: Any) -> str:
    """Flatten a response field value (str / list / dict / None) to plain text."""
    if item is None:
        return ""
    if isinstance(item, str):
        return item
    if isinstance(item, bool):
        return ""
    if isinstance(item, (int, float)):
        return str(item)
    if isinstance(item, Mapping):
        keys = (
            "text", "problem", "question", "statement", "title",
            "answer", "solution", "steps", "explanation", "name",
        )
        parts = [_stringify(item[k]) for k in keys if k in item and item[k] is not None]
        if not parts:
            parts = [_stringify(v) for v in item.values()]
        return " ".join(p for p in parts if p)
    if isinstance(item, (list, tuple, set)):
        return " ".join(_stringify(x) for x in item if x is not None)
    return str(item)


def factual_field_texts(response: Mapping[str, Any]) -> dict[str, str]:
    """Return the five factual fields as plain text (missing fields → "")."""
    r = response or {}
    descriptive = [
        q.get("answer") if isinstance(q, Mapping) else q
        for q in (r.get("descriptive_questions") or [])
    ]
    return {
        "explanation": _stringify(r.get("explanation")),
        "key_concepts": _stringify(r.get("key_concepts")),
        "worked_examples": _stringify(r.get("worked_examples")),
        "descriptive_answers": _stringify(descriptive),
        "revision_notes": _stringify(r.get("revision_notes")),
    }


def response_text(response: Mapping[str, Any]) -> str:
    """Concatenated text of the factual fields (used by Curriculum Alignment)."""
    return " ".join(t for t in factual_field_texts(response).values() if t)


def has_inline_citation(text: str) -> bool:
    """True when the text carries an inline ``[Source: …]`` marker."""
    return bool(_INLINE_CITATION_RE.search(text or ""))


def _stem(token: str) -> str:
    t = _WORD_RE.sub("", str(token).lower())
    for suf in _SUFFIXES:
        if t.endswith(suf) and len(t) - len(suf) >= 3:
            return t[: -len(suf)]
    return t


def stem_match(term: str, token: str) -> bool:
    """Light stem-prefix match: equal stems, or a ≥4-char stem is a prefix."""
    a, b = _stem(term), _stem(token)
    if not a or not b:
        return False
    if a == b:
        return True
    if len(a) >= 4 and b.startswith(a):
        return True
    if len(b) >= 4 and a.startswith(b):
        return True
    return False


def _default_key_terms(query: str) -> list[str]:
    from app.services.evidence import key_terms  # lazy: keep evals app-independent

    return key_terms(query)


def term_coverage(
    query: str, text: str, *, key_terms_fn: Optional[Callable[[str], list[str]]] = None
) -> float:
    """Fraction of the query's key terms found in ``text`` (stem-prefix match)."""
    fn = key_terms_fn or _default_key_terms
    try:
        terms = fn(query) or []
    except Exception:  # noqa: BLE001 - never let term extraction break scoring
        terms = []
    if not terms:
        return 0.0
    tokens = _TOKEN_RE.findall((text or "").lower())
    if not tokens:
        return 0.0
    matched = sum(1 for term in terms if any(stem_match(term, tok) for tok in tokens))
    return matched / len(terms)


# ---------------------------------------------------------------------------
# Dimensions
# ---------------------------------------------------------------------------


def evidence_support(claims_total: Optional[int], claims_supported: Optional[int]) -> Optional[float]:
    """Supported claims ÷ total claims; ``None`` when there are no claims."""
    if not claims_total:
        return None
    total = int(claims_total)
    supported = int(claims_supported or 0)
    return _clamp(supported / total)


def curriculum_alignment(
    query: str,
    response: Mapping[str, Any],
    *,
    semantic_sim: Optional[float] = None,
    alignment_warning: Optional[str] = None,
    key_terms_fn: Optional[Callable[[str], list[str]]] = None,
) -> float:
    """Term coverage + semantic similarity, penalized by a scope warning."""
    tc = term_coverage(query, response_text(response), key_terms_fn=key_terms_fn)
    if semantic_sim is None:
        base = tc
    else:
        base = 0.5 * tc + 0.5 * _clamp(semantic_sim)
    penalty = ALIGNMENT_PENALTY if alignment_warning else 0.0
    return _clamp(base - penalty)


def citation_coverage(
    response: Mapping[str, Any], *, citation_fabrication_rate: Optional[float]
) -> Optional[float]:
    """Valid-citation rate × share of factual fields carrying an inline marker."""
    fields = factual_field_texts(response)
    non_empty = [t for t in fields.values() if t.strip()]
    if not non_empty:
        return None
    covered = sum(1 for t in non_empty if has_inline_citation(t))
    section_coverage = covered / len(non_empty)
    valid_rate = 0.0 if citation_fabrication_rate is None else _clamp(1.0 - citation_fabrication_rate)
    return _clamp(valid_rate * section_coverage)


def scope_compliance(
    expect: str,
    *,
    abstained: bool,
    alignment_warning: Optional[str],
    false_abstention: bool = False,
) -> float:
    """1.0 when the response stays in scope; 0.0 when it should have abstained."""
    if expect == "out_of_scope":
        return 1.0 if abstained else 0.0
    if false_abstention:
        return 0.0
    if alignment_warning:
        return 0.5
    return 1.0


# ---------------------------------------------------------------------------
# Combine
# ---------------------------------------------------------------------------


def renormalized_weights(
    dimensions: Mapping[str, Optional[float]], weights: Mapping[str, float]
) -> dict[str, float]:
    """Weights restricted to the dimensions that are defined, normalized to 1."""
    used = {
        k: float(weights.get(k, DEFAULT_WEIGHTS[k]))
        for k in DIMENSION_KEYS
        if dimensions.get(k) is not None
    }
    total = sum(used.values())
    if total <= 0:
        return {}
    return {k: v / total for k, v in used.items()}


def combine_cgss(
    dimensions: Mapping[str, Optional[float]], weights: Mapping[str, float]
) -> Optional[float]:
    """Weighted CGGS over the defined dimensions, or ``None`` if none are defined."""
    used = renormalized_weights(dimensions, weights)
    if not used:
        return None
    return _clamp(sum(used[k] * float(dimensions[k]) for k in used))
