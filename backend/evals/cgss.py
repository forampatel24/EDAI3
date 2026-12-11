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

import math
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


# ---------------------------------------------------------------------------
# Row orchestration
# ---------------------------------------------------------------------------


def parse_weights(spec: str) -> dict[str, float]:
    """Parse ``"0.35,0.25,0.20,0.20"`` into the ES/CA/CC/SC weight dict."""
    parts = [p.strip() for p in str(spec).split(",")]
    if len(parts) != len(DIMENSION_KEYS):
        raise ValueError(
            f"--cgss-weights needs {len(DIMENSION_KEYS)} comma-separated numbers "
            f"(es,ca,cc,sc); got {len(parts)}."
        )
    try:
        values = [float(p) for p in parts]
    except ValueError as exc:
        raise ValueError(f"--cgss-weights must be numbers: {spec!r}") from exc
    if any(not math.isfinite(v) for v in values):
        raise ValueError(f"--cgss-weights must be finite numbers: {spec!r}")
    if any(v < 0 for v in values) or sum(values) <= 0:
        raise ValueError(f"--cgss-weights must be non-negative with a positive sum: {spec!r}")
    return dict(zip(DIMENSION_KEYS, values))


def score_row(
    row: Mapping[str, Any],
    weights: Mapping[str, float] = DEFAULT_WEIGHTS,
    *,
    semantic_sim: Optional[float] = None,
    key_terms_fn: Optional[Callable[[str], list[str]]] = None,
    alignment_llm_fn: Optional[Callable[[str, Mapping[str, Any]], Optional[float]]] = None,
) -> dict[str, Any]:
    """Compute the CGGS dimensions for one evaluation row.

    Only in-scope, non-abstained, non-mock rows are *eligible* (their ``cgss``
    is set). Out-of-scope and false-abstention rows still get ``cgss_sc`` so
    scope compliance stays visible, but ``cgss`` is ``None``.
    """
    response = row.get("raw_response")
    if response is None:
        response = row.get("_response")
    response = response or {}
    expect = row.get("expect", "in_scope")
    abstained = bool(row.get("abstained"))
    has_text = bool(response_text(response).strip())

    if row.get("error"):
        regime, eligible = "error", False
    elif row.get("mock"):
        regime, eligible = "mock", False
    elif expect == "out_of_scope":
        regime, eligible = "out_of_scope", False
    elif abstained:
        regime, eligible = "false_abstention", False
    elif not has_text:
        # No usable response to grade — never invent a score from a missing response.
        regime, eligible = "no_response", False
    else:
        regime, eligible = "in_scope", True

    alignment_warning = row.get("alignment_warning") or response.get("alignment_warning")

    dims: dict[str, Optional[float]] = {"es": None, "ca": None, "cc": None, "sc": None}
    if eligible:
        query = row.get("query", "")
        dims["es"] = evidence_support(row.get("claims_total"), row.get("claims_supported"))
        ca = None
        if alignment_llm_fn is not None:
            ca = alignment_llm_fn(query, response)
        if ca is None:
            ca = curriculum_alignment(
                query, response,
                semantic_sim=semantic_sim,
                alignment_warning=alignment_warning,
                key_terms_fn=key_terms_fn,
            )
        dims["ca"] = ca
        dims["cc"] = citation_coverage(
            response, citation_fabrication_rate=row.get("citation_fabrication_rate")
        )
        dims["sc"] = scope_compliance("in_scope", abstained=False, alignment_warning=alignment_warning)
    elif regime in ("out_of_scope", "false_abstention"):
        dims["sc"] = scope_compliance(
            expect, abstained=abstained, alignment_warning=alignment_warning,
            false_abstention=(regime == "false_abstention"),
        )
    # error / mock / no_response: every dimension stays None (no score invented).

    cgss = combine_cgss(dims, weights) if eligible else None
    return {
        "cgss": cgss,
        "cgss_es": dims["es"],
        "cgss_ca": dims["ca"],
        "cgss_cc": dims["cc"],
        "cgss_sc": dims["sc"],
        "cgss_regime": regime,
        "cgss_eligible": eligible,
        "cgss_weights": renormalized_weights(dims, weights) if eligible else {},
    }


def summarize_cgss(
    rows: list[Mapping[str, Any]], weights: Mapping[str, float] = DEFAULT_WEIGHTS
) -> dict[str, Any]:
    """Aggregate CGGS over the eligible rows; report the non-eligible counts apart."""
    from . import metrics  # lazy: keep this module import-light

    eligible = [r for r in rows if r.get("cgss_eligible")]
    out_scope = [r for r in rows if r.get("expect") == "out_of_scope" and not r.get("error")]
    false_abs = [r for r in rows if r.get("false_abstention")]

    summary: dict[str, Any] = {
        "label": NOT_VALIDATED_LABEL,
        "n_eligible": len(eligible),
        "n_out_of_scope": len(out_scope),
        "out_of_scope_total": len(out_scope),
        "out_of_scope_caught": sum(1 for r in out_scope if r.get("abstention_correct")),
        "n_false_abstention": len(false_abs),
        "false_abstention_rate": (
            len(false_abs) / (len(eligible) + len(false_abs)) if (eligible or false_abs) else 0.0
        ),
    }
    for key, field in (
        ("cgss", "cgss"),
        ("cgss_es", "cgss_es"),
        ("cgss_ca", "cgss_ca"),
        ("cgss_cc", "cgss_cc"),
        ("cgss_sc", "cgss_sc"),
    ):
        summary[key] = metrics.summarize([r.get(field) for r in eligible])
    return summary


def _fmt_stat(value: Optional[float]) -> str:
    return "—" if value is None else f"{value:.3f}"


def render_report(
    meta: Mapping[str, Any],
    summary: Mapping[str, Any],
    figures: Optional[list[Mapping[str, Any]]] = None,
    *,
    weights: Optional[Mapping[str, float]] = None,
    degraded: Optional[Sequence[str]] = None,
) -> str:
    """Render the paper-facing CGGS report as Markdown."""
    weights = weights or DEFAULT_WEIGHTS
    lines = [f"# CGGS report — {meta.get('collection_name', '?')}", ""]
    lines.append(f"> **{summary.get('label', NOT_VALIDATED_LABEL)}**")
    lines.append("")
    lines.append("## Dimensions")
    lines.append("")
    lines.append("| Dimension | mean | median | min | max | n |")
    lines.append("|---|---|---|---|---|---|")
    for key, name in (
        ("cgss", "CGGS"),
        ("cgss_es", "Evidence Support"),
        ("cgss_ca", "Curriculum Alignment"),
        ("cgss_cc", "Citation Coverage"),
        ("cgss_sc", "Scope Compliance"),
    ):
        s = summary.get(key) or {}
        lines.append(
            f"| {name} | {_fmt_stat(s.get('mean'))} | {_fmt_stat(s.get('median'))} | "
            f"{_fmt_stat(s.get('min'))} | {_fmt_stat(s.get('max'))} | {s.get('n', 0)} |"
        )
    lines.append("")
    lines.append(
        f"Eligible generations: {summary.get('n_eligible', 0)} · "
        f"out-of-scope caught: {summary.get('out_of_scope_caught', 0)}/"
        f"{summary.get('out_of_scope_total', 0)} · "
        f"in-scope false abstentions: {summary.get('n_false_abstention', 0)}"
    )
    lines.append("")
    lines.append("## Formula")
    lines.append("")
    lines.append(
        f"`CGGS = {weights.get('es', 0):.2f}·ES + {weights.get('ca', 0):.2f}·CA + "
        f"{weights.get('cc', 0):.2f}·CC + {weights.get('sc', 0):.2f}·SC` "
        "(renormalized over the dimensions defined for each row)."
    )
    if degraded:
        lines.append("")
        lines.append("**Degraded/undefined in this run:** " + "; ".join(degraded) + ".")
    lines.append("")
    lines.append("## Figures")
    lines.append("")
    for fig in figures or []:
        lines.append(f"### {fig.get('title', '')}")
        lines.append("")
        lines.append(f"![{fig.get('title', '')}]({fig.get('path', '')})")
        lines.append("")
        if fig.get("caption"):
            lines.append(str(fig["caption"]))
            lines.append("")
    lines.append("## Limitations")
    lines.append("")
    lines.append("- Claim↔citation is not 1:1, so Citation Coverage is a coverage proxy.")
    lines.append("- Curriculum Alignment's semantic term is similarity, not entailment.")
    lines.append("- Scope Compliance leans on the app's heuristic `alignment_warning`.")
    lines.append("- Dimension scores are a **judge-based proxy**, not yet validated against")
    lines.append("  teacher judgments (see the design doc's future-work section).")
    return "\n".join(lines) + "\n"


def alignment_llm(
    query: str,
    response: Mapping[str, Any],
    *,
    call_json: Optional[Callable[[str, str], dict]] = None,
) -> Optional[float]:
    """Opt-in LLM curriculum-alignment rubric → 0.0 / 0.5 / 1.0, or ``None``."""
    try:
        if call_json is None:
            from . import judge  # lazy: only when the opt-in flag is used

            call_json = judge._call_json
        system = (
            "You are a strict curriculum-alignment judge for a curriculum RAG system. "
            "Given a syllabus query and a generated study pack, rate how well the pack "
            "addresses the asked topic and stays inside the requested scope. "
            "Use only the pack. Return valid JSON only: "
            '{"score":0.0,"reason":"..."} where score is 0.0 (off-topic), '
            "0.5 (partly on-topic), or 1.0 (fully on-topic and in scope)."
        )
        user = (
            f"Query: {query}\n\nStudy pack:\n{response_text(response)[:4000]}\n\nReturn JSON only."
        )
        data = call_json(system, user)
        if not isinstance(data, Mapping):
            return None
        score = float(data.get("score"))
        if score in (0.0, 0.5, 1.0):
            return score
        return _clamp(round(score * 2) / 2)
    except Exception:  # noqa: BLE001 - caller falls back to the heuristic
        return None
