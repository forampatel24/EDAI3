"""Pure, dependency-light metric helpers for the RAG evaluation runner.

Everything here operates on the JSON returned by the live ``POST /generate``
endpoint. No database, no network, no model loading — so these functions are
easy to unit test and cannot mutate application state.
"""

from __future__ import annotations

from statistics import mean
from typing import Any, Optional, Sequence

PAGE_METRICS = ("p_at_5", "r_at_5", "hit_at_5")
GENERATION_METRICS = ("hallucination_rate", "groundedness", "correctness", "mcq_accuracy")


def _norm_source(value: Any) -> str:
    return str(value or "").strip().lower()


def _norm_page(value: Any) -> str:
    if value is None or str(value).strip() == "":
        return "?"
    return str(value).strip()


def page_key(chunk: dict) -> tuple[str, str]:
    """Return the (source, page) identity of a retrieved chunk."""
    meta = chunk.get("metadata") or {}
    return (_norm_source(meta.get("source")), _norm_page(meta.get("page")))


def retrieved_pages(chunks: Sequence[dict], k: int = 5) -> list[tuple[str, str]]:
    """Top-k retrieved pages, deduplicated by (source, page), order preserved."""
    out: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for chunk in (chunks or [])[:k]:
        key = page_key(chunk)
        if key not in seen:
            seen.add(key)
            out.append(key)
    return out


def gold_page_set(gold_pages: Optional[Sequence[Sequence[Any]]]) -> set[tuple[str, str]]:
    return {(_norm_source(src), _norm_page(page)) for src, page in (gold_pages or [])}


def precision_at_k(
    chunks: Sequence[dict], gold_pages: Optional[Sequence[Sequence[Any]]], k: int = 5
) -> Optional[float]:
    """Fraction of the retrieved top-k pages that are relevant.

    Denominator is the number of *unique* pages actually returned (at most k),
    so a small collection is not unfairly punished for returning fewer than k
    chunks. Returns None when there are no gold labels.
    """
    gold = gold_page_set(gold_pages)
    if not gold:
        return None
    top = retrieved_pages(chunks, k)
    if not top:
        return None
    return len(set(top) & gold) / len(top)


def recall_at_k(
    chunks: Sequence[dict], gold_pages: Optional[Sequence[Sequence[Any]]], k: int = 5
) -> Optional[float]:
    """Fraction of all gold pages that appear in the retrieved top-k."""
    gold = gold_page_set(gold_pages)
    if not gold:
        return None
    top = set(retrieved_pages(chunks, k))
    return len(top & gold) / len(gold)


def hit_at_k(
    chunks: Sequence[dict], gold_pages: Optional[Sequence[Sequence[Any]]], k: int = 5
) -> Optional[float]:
    """1.0 if at least one gold page is in the retrieved top-k, else 0.0."""
    gold = gold_page_set(gold_pages)
    if not gold:
        return None
    return 1.0 if set(retrieved_pages(chunks, k)) & gold else 0.0


def citation_issue_count(response: dict) -> int:
    """Number of citation problems reported by the backend validator."""
    issues = response.get("citation_issues") or []
    return len(issues)


def citation_fabrication_rate(response: dict) -> Optional[float]:
    """Approximate share of citations that failed the source/page check.

    The backend returns human-readable issue strings, so this is an upper-bound
    proxy: one issue may mention more than one citation.
    """
    citations = response.get("citations") or []
    if not citations:
        return None
    issues = response.get("citation_issues") or []
    return min(len(issues), len(citations)) / len(citations)


def structural_completeness(response: dict) -> dict:
    """How many of the 7 required sections are non-empty, plus MCQ sanity."""
    sections = [
        "explanation",
        "key_concepts",
        "worked_examples",
        "mcqs",
        "descriptive_questions",
        "quiz",
        "revision_notes",
    ]
    present = sum(1 for name in sections if response.get(name))
    mcqs = response.get("mcqs") or []
    bad = 0
    for mcq in mcqs:
        if not isinstance(mcq, dict):
            bad += 1
            continue
        options = mcq.get("options") or []
        answer = str(mcq.get("answer") or "").strip()
        if not options or not answer:
            bad += 1
            continue
        letters = {str(opt).strip()[:1].upper() for opt in options if str(opt).strip()}
        if answer[:1].upper() not in letters:
            bad += 1
    return {
        "sections_present": present,
        "sections_total": len(sections),
        "mcq_bad": bad,
        "mcq_total": len(mcqs),
    }


def percentile(values: Sequence[Optional[float]], p: float) -> Optional[float]:
    """Linear-interpolated percentile, ignoring None. p is in [0, 1]."""
    vals = sorted(float(v) for v in values if v is not None)
    if not vals:
        return None
    if len(vals) == 1:
        return vals[0]
    idx = (len(vals) - 1) * p
    lo = int(idx)
    hi = min(lo + 1, len(vals) - 1)
    frac = idx - lo
    return vals[lo] * (1.0 - frac) + vals[hi] * frac


def summarize(values: Sequence[Optional[float]]) -> dict:
    """Mean/median/min/max/n for a metric column, ignoring None."""
    vals = [float(v) for v in values if v is not None]
    if not vals:
        return {"n": 0, "mean": None, "median": None, "min": None, "max": None}
    ordered = sorted(vals)
    mid = len(ordered) // 2
    median = (
        ordered[mid]
        if len(ordered) % 2
        else (ordered[mid - 1] + ordered[mid]) / 2.0
    )
    return {
        "n": len(vals),
        "mean": mean(vals),
        "median": median,
        "min": ordered[0],
        "max": ordered[-1],
    }
