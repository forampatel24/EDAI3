"""Terminal evaluation runner for the curriculum-grounded RAG system.

Run from the backend directory:

    .\\.venv\\Scripts\\python.exe evaluate.py
    .\\.venv\\Scripts\\python.exe evaluate.py --judge embedding
    .\\.venv\\Scripts\\python.exe evaluate.py --limit 5 --no-color

The runner talks to the *already running* backend over HTTP. It does not import
or modify application code, so it cannot change the app's behaviour.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import httpx  # noqa: E402

from evals import cgss as cgss_mod  # noqa: E402
from evals import judge as judge_mod  # noqa: E402
from evals import metrics  # noqa: E402

DEFAULT_BASE_URL = os.environ.get("EVAL_BASE_URL", "http://localhost:8000")
DEFAULT_EMAIL = os.environ.get("EVAL_EMAIL", "student@demo.com")
DEFAULT_PASSWORD = os.environ.get("EVAL_PASSWORD", "student123")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _fmt(value: Optional[float], digits: int = 2) -> str:
    if value is None:
        return "—"
    return f"{value:.{digits}f}"


def _fmt_latency(value: Optional[float]) -> str:
    if value is None:
        return "—"
    return f"{value:.1f}s"


def _truncate(text: str, width: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= width else text[: width - 1] + "…"


def _plain_table(headers: list[str], rows: list[list[str]], widths: list[int]) -> str:
    sep = "+" + "+".join("-" * (w + 2) for w in widths) + "+"
    lines = [sep]
    lines.append(
        "| " + " | ".join(h.ljust(w) for h, w in zip(headers, widths)) + " |"
    )
    lines.append(sep)
    for row in rows:
        lines.append(
            "| " + " | ".join(str(c).ljust(w) for c, w in zip(row, widths)) + " |"
        )
    lines.append(sep)
    return "\n".join(lines)


def _print_table(headers: list[str], rows: list[list[str]], widths: list[int], no_color: bool) -> None:
    if not no_color:
        try:
            from rich.console import Console
            from rich.table import Table

            table = Table(show_header=True, header_style="bold cyan", box=None, pad_edge=False)
            for header, width in zip(headers, widths):
                table.add_column(header, width=width, overflow="fold")
            for row in rows:
                table.add_row(*[str(c) for c in row])
            Console().print(table)
            return
        except Exception:
            pass
    print(_plain_table(headers, rows, widths))


def _summarize(values: list[Optional[float]]) -> dict:
    return metrics.summarize(values)


# ---------------------------------------------------------------------------
# CGGS (offline, from the stored responses)
# ---------------------------------------------------------------------------


def _embedder():
    """A local MiniLM ``(query, response) -> similarity`` callable, or None."""
    try:
        from app.services.embeddings import get_embedding_model

        model = get_embedding_model()
    except Exception:  # noqa: BLE001 - CGGS still works without the semantic term
        return None
    import numpy as np

    def similarity(query: str, response: dict) -> Optional[float]:
        text = cgss_mod.response_text(response or {})
        if not text.strip():
            return None
        vecs = model.encode([query or "", text], normalize_embeddings=True, show_progress_bar=False)
        return max(0.0, min(1.0, float(np.dot(vecs[0], vecs[1]))))

    return similarity


def _apply_cgss(
    rows: list[dict],
    weights: Optional[dict] = None,
    *,
    embedder=None,
    alignment_llm_fn=None,
) -> dict:
    """Score every row with CGGS and return the aggregate summary."""
    weights = weights or cgss_mod.DEFAULT_WEIGHTS
    for row in rows:
        if not row.get("raw_response") and row.get("_response"):
            row["raw_response"] = row["_response"]
        response = row.get("raw_response") or {}
        semantic = None
        eligible_now = (
            not row.get("abstained")
            and not row.get("error")
            and not row.get("mock")
            and row.get("expect") != "out_of_scope"
            and bool(cgss_mod.response_text(response).strip())
        )
        if embedder is not None and eligible_now:
            try:
                semantic = embedder(row.get("query", ""), response)
            except Exception:  # noqa: BLE001 - semantic term is optional
                semantic = None
        row.update(
            cgss_mod.score_row(
                row, weights, semantic_sim=semantic, alignment_llm_fn=alignment_llm_fn
            )
        )
    return cgss_mod.summarize_cgss(rows, weights)


def _cgss_rows(rows: list[dict]) -> list[dict]:
    """Trim rows to the CGGS-relevant fields for the payload/figures."""
    keys = (
        "id", "query", "expect", "abstained", "false_abstention", "abstention_correct",
        "cgss", "cgss_es", "cgss_ca", "cgss_cc", "cgss_sc", "cgss_regime",
        "cgss_eligible", "cgss_weights", "groundedness", "hallucination_rate",
        "correctness", "p_at_5", "latency_s",
    )
    return [{k: row.get(k) for k in keys} for row in rows]


def _degraded_metrics(judge_mode: str, embedder_available: bool) -> list[str]:
    """Metrics/series that are unavailable in this run (for the report)."""
    degraded = []
    if judge_mode != "llm":
        degraded.append(f"answer correctness & MCQ accuracy (judge={judge_mode})")
    if not embedder_available:
        degraded.append(
            "Curriculum Alignment semantic term (no local embedder) — term coverage only"
        )
    return degraded


def _relative_figure_entries(figures: list[dict], base_dir: Path) -> list[dict]:
    """Rewrite figure paths relative to the report dir so Markdown links resolve."""
    out = []
    for fig in figures or []:
        entry = dict(fig)
        try:
            entry["path"] = os.path.relpath(fig["path"], base_dir).replace(os.sep, "/")
        except Exception:  # noqa: BLE001 - keep the original path if relpath fails
            pass
        out.append(entry)
    return out


def _print_cgss(summary: dict) -> None:
    """Print the CGGS block under the main report."""
    print("\nCGGS — " + summary.get("label", cgss_mod.NOT_VALIDATED_LABEL))
    print(f"  {'Eligible generations':<22} {summary.get('n_eligible', 0)}")

    def line(label: str, key: str) -> None:
        s = summary.get(key) or {}
        if not s.get("n"):
            print(f"  {label:<22} n/a")
            return
        print(f"  {label:<22} mean {s['mean']:.3f}   median {s['median']:.3f}   (n={s['n']})")

    line("CGGS", "cgss")
    line("Evidence Support", "cgss_es")
    line("Curriculum Align.", "cgss_ca")
    line("Citation Coverage", "cgss_cc")
    line("Scope Compliance", "cgss_sc")
    print(
        f"  {'Abstention':<22} out-of-scope caught "
        f"{summary.get('out_of_scope_caught', 0)}/{summary.get('out_of_scope_total', 0)}   ·   "
        f"in-scope false abstain {summary.get('n_false_abstention', 0)}"
    )


def load_saved_run(path: Path) -> dict:
    """Read a saved ``results/eval_*.json`` payload."""
    return json.loads(Path(path).read_text(encoding="utf-8"))


def regrade(
    path: Path,
    *,
    weights: Optional[dict] = None,
    cgss_on: bool = True,
    embedder=None,
    rejudge: bool = False,
    judge_mode: str = "llm",
    alignment_llm_fn=None,
    out_dir: Optional[Path] = None,
    figures: bool = False,
    figures_dir: Optional[Path] = None,
) -> dict:
    """Recompute CGGS (+ report/figures) from a saved run — no backend or LLM calls.

    ``rejudge=True`` re-runs the LLM judge for rows that still carry a
    ``raw_response``; that path is *not* quota-free.
    """
    data = load_saved_run(path)
    rows = data.get("rows") or []
    meta = dict(data.get("meta") or {})
    weights = weights or cgss_mod.DEFAULT_WEIGHTS
    out_dir = Path(out_dir) if out_dir else Path(path).parent
    out_dir.mkdir(parents=True, exist_ok=True)

    missing = sum(
        1 for r in rows
        if r.get("expect") == "in_scope" and not r.get("abstained") and not r.get("error")
        and not r.get("mock") and not r.get("raw_response")
    )
    if missing:
        print(
            f"[cgss] warning: {missing} in-scope row(s) have no saved raw_response; their "
            "CGGS is undefined. Re-run the evaluation to grade them.",
            file=sys.stderr,
        )

    if rejudge:
        for row in rows:
            if row.get("raw_response") is not None:
                row["_response"] = row.get("raw_response")
                _judge_row(row, judge_mode)

    summary = dict(data.get("summary") or {})
    if cgss_on:
        cgss_summary = _apply_cgss(
            rows, weights, embedder=embedder, alignment_llm_fn=alignment_llm_fn
        )
        summary.update(cgss_summary)
        payload = {
            "meta": {**meta, "cgss_weights": weights, "label": cgss_mod.NOT_VALIDATED_LABEL},
            "summary": cgss_summary,
            "rows": _cgss_rows(rows),
        }
        stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
        (out_dir / f"cgss_{stamp}.json").write_text(
            json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        fig_entries: list[dict] = []
        if figures:
            from evals import plots as plots_mod

            fig_dir = Path(figures_dir) if figures_dir else out_dir / "figures"
            fig_entries = plots_mod.make_all_figures([payload], fig_dir)
        (out_dir / "cgss_report.md").write_text(
            cgss_mod.render_report(
                meta, cgss_summary, _relative_figure_entries(fig_entries, out_dir),
                weights=weights, degraded=_degraded_metrics(judge_mode, embedder is not None),
            ),
            encoding="utf-8",
        )
    return {"meta": meta, "summary": summary, "rows": rows}


# ---------------------------------------------------------------------------
# Backend client
# ---------------------------------------------------------------------------


def _login(client: httpx.Client, email: str, password: str, attempts: int = 3) -> str:
    last_error = "unknown error"
    for attempt in range(1, attempts + 1):
        try:
            response = client.post(
                "/auth/login", json={"email": email, "password": password}
            )
        except httpx.HTTPError as exc:
            last_error = str(exc)
            if attempt < attempts:
                time.sleep(1.5 * attempt)
                continue
            raise SystemExit(f"Login failed after {attempts} attempts: {last_error}")

        if response.status_code != 200:
            raise SystemExit(
                f"Login failed ({response.status_code}): {response.text[:300]}"
            )
        data = response.json()
        token = data.get("access_token")
        if not token:
            raise SystemExit("Login succeeded but no access_token was returned.")
        return token
    raise SystemExit(f"Login failed: {last_error}")


def _generate(client: httpx.Client, collection_id: int, prompt: str, difficulty: str) -> dict:
    response = client.post(
        "/generate",
        json={
            "collection_id": collection_id,
            "prompt": prompt,
            "difficulty": difficulty,
        },
    )
    if response.status_code != 200:
        raise RuntimeError(f"HTTP {response.status_code}: {response.text[:400]}")
    return response.json()


def _is_mock(response: dict) -> bool:
    return "mock response" in str(response.get("warning") or "").lower()


def _generate_with_retries(
    client: httpx.Client,
    collection_id: int,
    prompt: str,
    difficulty: str,
    retries: int,
) -> tuple[dict, int]:
    """Call /generate, retrying transient errors and mock (JSON-parse) failures.

    Returns the last response and the number of attempts used. A mock that
    survives every retry is returned as-is so the report can flag it.
    """
    last_response: Optional[dict] = None
    for attempt in range(1, retries + 2):
        try:
            response = _generate(client, collection_id, prompt, difficulty)
        except Exception:
            if attempt <= retries:
                time.sleep(_backoff(attempt))
                continue
            raise
        last_response = response
        if not _is_mock(response):
            return response, attempt
        if attempt <= retries:
            time.sleep(_backoff(attempt))
    assert last_response is not None
    return last_response, retries + 1


def _backoff(attempt: int) -> float:
    """Exponential backoff for free-tier rate limits: 5s, 10s, 20s, capped at 30s."""
    return min(30.0, 5.0 * (2 ** (attempt - 1)))


# ---------------------------------------------------------------------------
# Per-query evaluation
# ---------------------------------------------------------------------------


def _generate_row(
    client: httpx.Client,
    item: dict,
    collection_id: int,
    difficulty: str,
    retries: int = 3,
) -> dict:
    query = item["query"]
    expect = item.get("expect", "in_scope")
    gold_pages = item.get("gold_pages") or []
    reference = item.get("reference_answer") or ""

    row: dict[str, Any] = {
        "id": item.get("id") or query,
        "query": query,
        "expect": expect,
        "collection_id": collection_id,
        "gold_pages": gold_pages,
        "has_reference_answer": bool(reference),
        "reference_answer": reference,
        "latency_s": None,
        "attempts": None,
        "abstained": None,
        "evidence_score": None,
        "evidence_status": None,
        "citation_issues": 0,
        "citation_fabrication_rate": None,
        "mock": False,
        "error": None,
        "judge_method": None,
        "judge_error": None,
        "claims_total": None,
        "claims_supported": None,
        "groundedness": None,
        "hallucination_rate": None,
        "correctness": None,
        "mcq_accuracy": None,
        "abstention_correct": None,
        "false_abstention": False,
        "retrieved_pages": [],
        "structural": None,
        "judge_details": None,
    }

    try:
        started = time.perf_counter()
        response, attempts = _generate_with_retries(
            client, collection_id, query, difficulty, retries
        )
        row["latency_s"] = time.perf_counter() - started
        row["attempts"] = attempts
    except Exception as exc:  # noqa: BLE001 - keep the run going
        row["error"] = str(exc)[:500]
        return row

    row["abstained"] = bool(response.get("abstained"))
    row["evidence_score"] = response.get("evidence_score")
    row["evidence_status"] = response.get("evidence_status")
    row["warning"] = response.get("warning")
    row["citation_issues"] = metrics.citation_issue_count(response)
    row["citation_fabrication_rate"] = metrics.citation_fabrication_rate(response)
    row["structural"] = metrics.structural_completeness(response)
    row["mock"] = "mock response" in str(response.get("warning") or "").lower()

    chunks = response.get("retrieved_chunks") or []
    row["retrieved_pages"] = [
        f"{source}:{page}" for source, page in metrics.retrieved_pages(chunks, 5)
    ]

    if expect == "in_scope":
        row["p_at_5"] = metrics.precision_at_k(chunks, gold_pages, 5)
        row["r_at_5"] = metrics.recall_at_k(chunks, gold_pages, 5)
        row["hit_at_5"] = metrics.hit_at_k(chunks, gold_pages, 5)
    else:
        row["p_at_5"] = None
        row["r_at_5"] = None
        row["hit_at_5"] = None

    if row["abstained"]:
        if expect == "out_of_scope":
            row["abstention_correct"] = True
        else:
            row["abstention_correct"] = False
            row["false_abstention"] = True
            row["correctness"] = 0.0
        return row

    if expect == "out_of_scope":
        row["abstention_correct"] = False
        return row

    if row["mock"]:
        # Mock text is not a real generation; do not score it as grounded.
        return row

    # Keep the raw response for the second (judging) phase. It is stripped
    # before results are written, so it never bloats the saved JSON.
    row["_response"] = response
    return row


def _judge_row(row: dict, judge_mode: str) -> None:
    """Fill generation metrics from the stored response. Mutates ``row``."""
    response = row.pop("_response", None)
    if not response:
        return
    row["raw_response"] = response
    query = row["query"]
    reference = row.get("reference_answer") or ""
    chunks = response.get("retrieved_chunks") or []

    claims = judge_mod.extract_claims(response)
    row["claims_total"] = len(claims)

    if judge_mode in ("llm", "embedding") and claims:
        if judge_mode == "llm":
            try:
                verdict = judge_mod.judge_claims_llm(query, claims, chunks)
                row["judge_method"] = verdict.get("method")
            except Exception as exc:  # noqa: BLE001 - fall back to embeddings
                row["judge_error"] = f"LLM grounding judge failed: {exc}"[:400]
                verdict = judge_mod.judge_claims_embedding(claims, chunks)
                row["judge_method"] = verdict.get("method") + " [fallback]"
        else:
            verdict = judge_mod.judge_claims_embedding(claims, chunks)
            row["judge_method"] = verdict.get("method")

        if verdict.get("errors"):
            note = "LLM grounding judge fell back for some claims: " + "; ".join(
                verdict["errors"]
            )
            row["judge_error"] = (
                f"{row['judge_error']} | {note}" if row["judge_error"] else note
            )[:400]

        total = verdict.get("total") or 0
        supported = verdict.get("supported") or 0
        row["claims_supported"] = supported
        if total:
            row["groundedness"] = supported / total
            row["hallucination_rate"] = (total - supported) / total
        row["judge_details"] = verdict.get("verdicts")

    if judge_mode == "llm" and reference:
        try:
            correctness = judge_mod.judge_correctness_llm(query, reference, response)
            if correctness is not None:
                row["correctness"] = correctness["score"]
                row["correctness_reason"] = correctness.get("reason")
        except Exception as exc:  # noqa: BLE001 - keep other metrics
            note = f"Correctness judge failed: {exc}"[:300]
            row["judge_error"] = (
                f"{row['judge_error']} | {note}" if row["judge_error"] else note
            )
            try:
                fallback = judge_mod.judge_correctness_embedding(
                    query, reference, response
                )
                if fallback is not None:
                    row["correctness"] = fallback["score"]
                    row["correctness_reason"] = (
                        fallback["reason"] + " [embedding fallback]"
                    )
            except Exception:  # noqa: BLE001 - leave the metric unset
                pass

    if judge_mode == "llm" and (response.get("mcqs") or []):
        try:
            mcq = judge_mod.judge_mcqs_llm(query, response.get("mcqs") or [], chunks)
            if mcq is not None:
                row["mcq_accuracy"] = mcq["accuracy"]
                row["mcq_details"] = mcq.get("items")
        except Exception as exc:  # noqa: BLE001 - keep other metrics
            note = f"MCQ judge failed: {exc}"[:300]
            row["judge_error"] = (
                f"{row['judge_error']} | {note}" if row["judge_error"] else note
            )


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------


def _print_report(rows: list[dict], meta: dict, no_color: bool, judge_mode: str) -> dict:
    in_scope = [
        r for r in rows if r["expect"] == "in_scope" and not r.get("error")
    ]
    out_scope = [
        r for r in rows if r["expect"] == "out_of_scope" and not r.get("error")
    ]

    headers = ["#", "Query", "P@5", "R@5", "Hit", "Halluc", "Ground", "Correct", "Latency"]
    widths = [3, 38, 6, 6, 5, 7, 7, 8, 8]
    table_rows: list[list[str]] = []
    for index, row in enumerate(rows, start=1):
        if row.get("error"):
            table_rows.append(
                [
                    str(index),
                    _truncate(row["query"], widths[1]),
                    "—",
                    "—",
                    "—",
                    "—",
                    "—",
                    "ERR",
                    "—",
                ]
            )
            continue
        if row["expect"] == "out_of_scope":
            behaviour = "1.00*" if row.get("abstention_correct") else "0.00*"
            table_rows.append(
                [
                    str(index),
                    _truncate(row["query"], widths[1]),
                    "—",
                    "—",
                    "—",
                    "—",
                    "—",
                    behaviour,
                    _fmt_latency(row.get("latency_s")),
                ]
            )
            continue
        table_rows.append(
            [
                str(index),
                _truncate(row["query"], widths[1]),
                _fmt(row.get("p_at_5")),
                _fmt(row.get("r_at_5")),
                _fmt(row.get("hit_at_5")),
                _fmt(row.get("hallucination_rate")),
                _fmt(row.get("groundedness")),
                _fmt(row.get("correctness")),
                _fmt_latency(row.get("latency_s")),
            ]
        )

    print()
    _print_table(headers, table_rows, widths, no_color)
    print("* out-of-scope: 1.00 = correctly abstained, 0.00 = generated anyway")

    latency = [r.get("latency_s") for r in in_scope]
    summary = {
        "n_in_scope": len(in_scope),
        "n_out_of_scope": len(out_scope),
        "n_errors": sum(1 for r in rows if r.get("error")),
        "n_generation_scored": sum(
            1 for r in in_scope if r.get("groundedness") is not None
        ),
        "p_at_5": _summarize([r.get("p_at_5") for r in in_scope]),
        "r_at_5": _summarize([r.get("r_at_5") for r in in_scope]),
        "hit_at_5": _summarize([r.get("hit_at_5") for r in in_scope]),
        "hallucination_rate": _summarize(
            [r.get("hallucination_rate") for r in in_scope]
        ),
        "groundedness": _summarize([r.get("groundedness") for r in in_scope]),
        "correctness": _summarize([r.get("correctness") for r in in_scope]),
        "mcq_accuracy": _summarize([r.get("mcq_accuracy") for r in in_scope]),
        "latency_s": _summarize(latency),
        "latency_p50": metrics.percentile(latency, 0.50),
        "latency_p95": metrics.percentile(latency, 0.95),
        "evidence_score": _summarize([r.get("evidence_score") for r in in_scope]),
        "citation_issues": sum(r.get("citation_issues") or 0 for r in rows),
        "mock_rows": sum(1 for r in rows if r.get("mock")),
        "judge_errors": sum(1 for r in rows if r.get("judge_error")),
        "out_of_scope_caught": sum(
            1 for r in out_scope if r.get("abstention_correct")
        ),
        "out_of_scope_total": len(out_scope),
        "in_scope_false_abstentions": sum(
            1 for r in in_scope if r.get("false_abstention")
        ),
        "in_scope_total": len(in_scope),
    }

    print("\nSummary")
    print(f"  In-scope queries       {summary['n_in_scope']}")
    print(f"  Out-of-scope queries   {summary['n_out_of_scope']}")
    print(f"  Scored generations     {summary['n_generation_scored']}")
    print(f"  Errors                 {summary['n_errors']}")
    print(f"  Judge                  {judge_mode}")

    def line(label: str, key: str, digits: int = 2) -> None:
        s = summary[key]
        if not s["n"]:
            print(f"  {label:<22} n/a")
            return
        print(
            f"  {label:<22} mean {s['mean']:.{digits}f}   "
            f"median {s['median']:.{digits}f}   "
            f"min {s['min']:.{digits}f}   max {s['max']:.{digits}f}   "
            f"(n={s['n']})"
        )

    line("Precision@5", "p_at_5")
    line("Recall@5", "r_at_5")
    line("Hit@5", "hit_at_5")
    line("Hallucination rate", "hallucination_rate")
    line("Groundedness", "groundedness")
    line("Answer correctness", "correctness")
    line("MCQ accuracy", "mcq_accuracy")

    lat = summary["latency_s"]
    if lat["n"]:
        print(
            f"  {'Latency':<22} mean {lat['mean']:.1f}s   "
            f"p50 {summary['latency_p50']:.1f}s   "
            f"p95 {summary['latency_p95']:.1f}s   "
            f"(end-to-end HTTP, n={lat['n']})"
        )
    else:
        print(f"  {'Latency':<22} n/a")

    print(
        f"  {'Abstention':<22} out-of-scope caught "
        f"{summary['out_of_scope_caught']}/{summary['out_of_scope_total']}   ·   "
        f"in-scope false abstain "
        f"{summary['in_scope_false_abstentions']}/{summary['in_scope_total']}"
    )
    ev = summary["evidence_score"]
    if ev["n"]:
        print(
            f"  {'Evidence score':<22} mean {ev['mean']:.2f}   "
            f"min {ev['min']:.2f}   max {ev['max']:.2f}"
        )
    print(f"  Citation issues        {summary['citation_issues']}")
    print(f"  Mock rows              {summary['mock_rows']}")
    print(f"  Judge errors           {summary['judge_errors']}")

    return summary


def _save_results(
    rows: list[dict], summary: dict, meta: dict, out_dir: Path, judge_mode: str
) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    csv_path = out_dir / f"eval_{stamp}.csv"
    json_path = out_dir / f"eval_{stamp}.json"

    fields = [
        "id",
        "query",
        "expect",
        "collection_id",
        "p_at_5",
        "r_at_5",
        "hit_at_5",
        "hallucination_rate",
        "groundedness",
        "correctness",
        "mcq_accuracy",
        "latency_s",
        "attempts",
        "abstained",
        "abstention_correct",
        "false_abstention",
        "evidence_score",
        "evidence_status",
        "citation_issues",
        "mock",
        "judge_method",
        "judge_error",
        "error",
        "retrieved_pages",
        "cgss",
        "cgss_es",
        "cgss_ca",
        "cgss_cc",
        "cgss_sc",
        "cgss_regime",
        "warning",
    ]
    # Strip internal fields, but keep the raw response in the JSON so a run can
    # be re-judged later without spending generation tokens.
    clean_rows = []
    for row in rows:
        clean = {key: value for key, value in row.items() if not key.startswith("_")}
        if "_response" in row:
            clean["raw_response"] = row["_response"]
        clean_rows.append(clean)

    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in clean_rows:
            flat = dict(row)
            flat["retrieved_pages"] = "; ".join(row.get("retrieved_pages") or [])
            writer.writerow(flat)

    payload = {
        "meta": {
            **meta,
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "judge_mode": judge_mode,
        },
        "summary": summary,
        "rows": clean_rows,
    }
    json_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return csv_path, json_path


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main(argv: Optional[list[str]] = None) -> int:
    # Windows consoles default to a legacy code page; the report uses '—' and '…'.
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001 - older / redirected streams
        pass

    parser = argparse.ArgumentParser(
        description="Evaluate the live curriculum-grounded RAG backend."
    )
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--email", default=DEFAULT_EMAIL)
    parser.add_argument("--password", default=DEFAULT_PASSWORD)
    parser.add_argument(
        "--dataset",
        default=str(BASE_DIR / "evals" / "dataset.json"),
        help="Path to the evaluation dataset JSON.",
    )
    parser.add_argument("--collection", type=int, default=None, help="Override collection id.")
    parser.add_argument("--limit", type=int, default=None, help="Only run the first N queries.")
    parser.add_argument(
        "--judge",
        choices=["llm", "embedding", "none"],
        default="llm",
        help="Grounding judge. 'llm' falls back to embeddings on failure.",
    )
    parser.add_argument("--difficulty", default="medium")
    parser.add_argument(
        "--retries",
        type=int,
        default=3,
        help="Retries for transient HTTP errors and backend mock (JSON-parse) responses.",
    )
    parser.add_argument(
        "--sleep",
        type=float,
        default=3.0,
        help="Seconds to wait between generation queries (free-tier rate-limit pacing).",
    )
    parser.add_argument(
        "--judge-sleep",
        type=float,
        default=1.0,
        help="Seconds to wait between judging rows.",
    )
    parser.add_argument("--timeout", type=float, default=240.0)
    parser.add_argument("--out-dir", default=str(BASE_DIR / "results"))
    parser.add_argument("--no-color", action="store_true")
    parser.add_argument(
        "--cgss", dest="cgss", action="store_true", default=None,
        help="Compute CGGS (default on, but off under --judge none).",
    )
    parser.add_argument("--no-cgss", dest="cgss", action="store_false", help="Disable CGGS.")
    parser.add_argument(
        "--cgss-weights", default="0.35,0.25,0.20,0.20",
        help="ES,CA,CC,SC weights (comma-separated).",
    )
    parser.add_argument(
        "--cgss-alignment-llm", action="store_true",
        help="Use the LLM alignment rubric for Curriculum Alignment (opt-in; uses quota).",
    )
    parser.add_argument("--figures", action="store_true", help="Render CGGS figures after the run.")
    parser.add_argument(
        "--figures-dir", default=str(BASE_DIR / "results" / "figures"),
        help="Where to write CGGS figures.",
    )
    parser.add_argument(
        "--regrade", default=None, metavar="RUN_JSON",
        help="Recompute CGGS + report from a saved results/eval_*.json (no backend calls).",
    )
    parser.add_argument(
        "--rejudge", nargs="?", const="llm", default=None, choices=["llm", "embedding"],
        help="With --regrade, re-run the judge (default llm) instead of reusing stored verdicts.",
    )
    args = parser.parse_args(argv)

    # Validate CGGS weights before any login/generation so a typo fails fast (exit 2).
    try:
        weights = cgss_mod.parse_weights(args.cgss_weights)
    except ValueError as exc:
        print(f"Invalid --cgss-weights: {exc}", file=sys.stderr)
        return 2

    if args.regrade:
        cgss_on = args.cgss if args.cgss is not None else True
        result = regrade(
            Path(args.regrade),
            weights=weights,
            cgss_on=cgss_on,
            embedder=_embedder() if cgss_on else None,
            rejudge=args.rejudge is not None,
            judge_mode=args.rejudge or args.judge,
            alignment_llm_fn=cgss_mod.alignment_llm if args.cgss_alignment_llm else None,
            out_dir=Path(args.out_dir),
            figures=args.figures,
            figures_dir=Path(args.figures_dir),
        )
        if result["summary"].get("cgss") is not None:
            _print_cgss(result["summary"])
        print(f"\nRegraded {args.regrade} -> {Path(args.out_dir)}")
        print(f"Saved: {Path(args.out_dir) / 'cgss_report.md'}")
        return 0

    dataset_path = Path(args.dataset)
    if not dataset_path.exists():
        print(f"Dataset not found: {dataset_path}", file=sys.stderr)
        return 2
    try:
        dataset = json.loads(dataset_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        print(f"Could not read dataset: {exc}", file=sys.stderr)
        return 2

    meta = dataset.get("meta") or {}
    queries = dataset.get("queries") or []
    collection_id = args.collection or meta.get("collection_id")
    if not collection_id:
        print("Dataset has no meta.collection_id and --collection was not given.", file=sys.stderr)
        return 2
    if args.limit:
        queries = queries[: args.limit]

    print("Curriculum-Grounded RAG — Evaluation")
    print(f"backend    : {args.base_url}")
    print(f"collection : {collection_id} — {meta.get('collection_name', '?')}")
    print(f"queries    : {len(queries)}")
    print(f"judge      : {args.judge}")
    print(f"dataset    : {dataset_path}")
    print()

    timeout = httpx.Timeout(args.timeout, connect=15.0)
    rows: list[dict] = []
    with httpx.Client(base_url=args.base_url, timeout=timeout) as client:
        token = _login(client, args.email, args.password)
        client.headers["Authorization"] = f"Bearer {token}"

        print("Phase 1/2 — generating answers")
        for index, item in enumerate(queries, start=1):
            print(f"[{index}/{len(queries)}] {_truncate(item['query'], 70)}")
            row = _generate_row(
                client,
                item,
                collection_id=int(collection_id),
                difficulty=args.difficulty,
                retries=max(0, args.retries),
            )
            rows.append(row)
            if row.get("error"):
                print(f"    ERROR: {row['error']}")
            else:
                print(
                    "    "
                    f"P@5={_fmt(row.get('p_at_5'))} "
                    f"R@5={_fmt(row.get('r_at_5'))} "
                    f"Hit={_fmt(row.get('hit_at_5'))} "
                    f"Latency={_fmt_latency(row.get('latency_s'))}"
                    + (
                        f"  attempts={row['attempts']}"
                        if (row.get("attempts") or 1) > 1
                        else ""
                    )
                )
                if row.get("mock"):
                    print(
                        "    NOTE: backend returned a mock response; "
                        "excluded from generation metrics."
                    )
            if args.sleep and index < len(queries):
                time.sleep(args.sleep)

        if args.judge != "none":
            print("\nPhase 2/2 — judging groundedness and correctness")
            to_judge = [r for r in rows if r.get("_response")]
            for index, row in enumerate(to_judge, start=1):
                print(f"[{index}/{len(to_judge)}] {_truncate(row['query'], 60)}")
                _judge_row(row, args.judge)
                print(
                    "    "
                    f"Halluc={_fmt(row.get('hallucination_rate'))} "
                    f"Ground={_fmt(row.get('groundedness'))} "
                    f"Correct={_fmt(row.get('correctness'))} "
                    f"MCQ={_fmt(row.get('mcq_accuracy'))} "
                    f"method={row.get('judge_method') or '—'}"
                )
                if row.get("judge_error"):
                    print(f"    judge note: {row['judge_error']}")
                if args.judge_sleep and index < len(to_judge):
                    time.sleep(args.judge_sleep)

    # CGGS phase — offline, from the stored responses (no extra generation calls).
    cgss_summary = None
    embedder = None
    cgss_on = args.cgss if args.cgss is not None else (args.judge != "none")
    if cgss_on:
        print("\nPhase 3/3 — computing CGGS (judge-based proxy)")
        alignment_fn = cgss_mod.alignment_llm if args.cgss_alignment_llm else None
        embedder = _embedder()
        cgss_summary = _apply_cgss(
            rows, weights, embedder=embedder, alignment_llm_fn=alignment_fn
        )
    elif args.figures:
        print("\nCGGS disabled (--judge none / --no-cgss); no figures written.")

    summary = _print_report(rows, meta, args.no_color, args.judge)
    if cgss_summary is not None:
        summary.update(cgss_summary)
        _print_cgss(cgss_summary)
    csv_path, json_path = _save_results(
        rows, summary, meta, Path(args.out_dir), args.judge
    )
    print(f"\nSaved: {csv_path}")
    print(f"Saved: {json_path}")

    if cgss_summary is not None:
        out_dir = Path(args.out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
        payload = {
            "meta": {
                **meta,
                "generated_at": datetime.now().isoformat(timespec="seconds"),
                "judge_mode": args.judge,
                "cgss_weights": weights,
                "label": cgss_mod.NOT_VALIDATED_LABEL,
            },
            "summary": cgss_summary,
            "rows": _cgss_rows(rows),
        }
        cgss_json = out_dir / f"cgss_{stamp}.json"
        cgss_json.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        figures: list[dict] = []
        if args.figures:
            from evals import plots as plots_mod

            figures = plots_mod.make_all_figures([payload], Path(args.figures_dir))
        report = cgss_mod.render_report(
            meta, cgss_summary, _relative_figure_entries(figures, out_dir),
            weights=weights, degraded=_degraded_metrics(args.judge, embedder is not None),
        )
        report_path = out_dir / "cgss_report.md"
        report_path.write_text(report, encoding="utf-8")
        print(f"Saved: {cgss_json}")
        print(f"Saved: {report_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
