# CGGS Offline Evaluation — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a documented, reproducible **Curriculum-Grounded Generation Score** and paper-ready figures to the offline evaluation runner, without touching the app.

**Architecture:** A pure `evals/cgss.py` computes four dimensions (Evidence Support, Curriculum Alignment, Citation Coverage, Scope Compliance) from the `/generate` JSON the runner already stores, plus a weighted combine with renormalization. `evals/plots.py` renders figures from the CGGS payload. `evaluate.py` gains a save fix, a CGGS phase, figure/report outputs, and a quota-free `--regrade`.

**Tech Stack:** Python 3.12, httpx, numpy (present), scipy (present), **matplotlib (new)**, pytest. Run from `backend/` with `.venv\Scripts\python.exe`.

**Spec:** `docs/superpowers/specs/2026-12-11-cgss-evaluation-design.md`

## Global Constraints

- **No changes to `app/` or the frontend.** Only `backend/evals/`, `backend/evaluate.py`, `backend/tests/`, `docs/`, `backend/requirements.txt`.
- `evals` stays **import-time independent of `app`** — any app import must be lazy, inside a function (matches `evals/__init__.py` and `evals/judge.py`).
- Default weights `{es: 0.35, ca: 0.25, cc: 0.20, sc: 0.20}`; renormalize over dimensions that are not `None`.
- Every CGGS output carries the label exactly: `judge-based proxy — not yet validated against teacher judgments`.
- Judge method is always recorded; embedding fallbacks stay labelled `[fallback]`.
- Headline run uses `--judge llm`; `--judge none` disables CGGS unless `--cgss` is explicit.
- All runner outputs live under `backend/results/` (already git-ignored) and are **not committed**. Only source is committed.
- Tests run with `.venv\Scripts\python.exe -m pytest -q` from `backend/` (cwd is on `sys.path`, so `from evals import …` and `from app import …` both work).

## Review Focus

Likely-to-bite inputs/conditions; each gets a test in the owning task.

1. **Missing/`None` `raw_response`** on abstained, out-of-scope, mock or error rows — `score_row` must return `cgss=None` and not crash (Task 2).
2. **Response fields that are lists of dicts or `None`** (`worked_examples`, `key_concepts`, `descriptive_questions`) — `factual_field_texts` must not crash and must include `answer`/`text` (Task 1).
3. **Malformed `--cgss-weights`** (wrong count, non-numeric, all-zero) — clear `ValueError`, never a silent default (Task 2).
4. **Evidence Support undefined** (judge `none`: `claims_total>0`, groundedness `None`) — `combine_cgss` renormalizes instead of crashing or treating `None` as 0 (Task 1).
5. **matplotlib missing or headless** — figures use the `Agg` backend and a missing dependency prints a clear message, not a traceback (Task 3).

---

### Task 1: Pure CGGS dimensions and combine

**Files:**
- Create: `backend/evals/cgss.py`
- Test: `backend/tests/test_cgss.py`

**Interfaces:**
- Produces (module-level in `evals/cgss.py`):
  - `DIMENSION_KEYS = ("es", "ca", "cc", "sc")`
  - `DEFAULT_WEIGHTS = {"es": 0.35, "ca": 0.25, "cc": 0.20, "sc": 0.20}`
  - `ALIGNMENT_PENALTY = 0.25`
  - `NOT_VALIDATED_LABEL = "judge-based proxy — not yet validated against teacher judgments"`
  - `FACTUAL_FIELDS = ("explanation", "key_concepts", "worked_examples", "descriptive_answers", "revision_notes")`
  - `factual_field_texts(response: dict) -> dict[str, str]`
  - `response_text(response: dict) -> str`
  - `has_inline_citation(text: str) -> bool`
  - `stem_match(term: str, token: str) -> bool`
  - `term_coverage(query: str, text: str, *, key_terms_fn=None) -> float`
  - `evidence_support(claims_total, claims_supported) -> float | None`
  - `curriculum_alignment(query, response, *, semantic_sim=None, alignment_warning=None, key_terms_fn=None) -> float`
  - `citation_coverage(response, *, citation_fabrication_rate) -> float | None`
  - `scope_compliance(expect, *, abstained, alignment_warning, false_abstention=False) -> float`
  - `renormalized_weights(dimensions: dict, weights: dict) -> dict`
  - `combine_cgss(dimensions: dict, weights: dict) -> float | None`

- [ ] **Step 1: Write the failing tests** (`backend/tests/test_cgss.py`)

```python
import pytest
from evals import cgss


def test_has_inline_citation():
    assert cgss.has_inline_citation("Text [Source: a.pdf, p.3] more")
    assert not cgss.has_inline_citation("No marker here")


def test_factual_field_texts_handles_lists_and_none():
    resp = {
        "explanation": "A vector is a list.",
        "key_concepts": ["order matters", {"text": "size matters"}],
        "worked_examples": [{"problem": "add", "solution": "component-wise"}],
        "descriptive_questions": [{"question": "q", "answer": "the answer"}],
        "revision_notes": None,
        "mcqs": [{"question": "excluded"}],
    }
    fields = cgss.factual_field_texts(resp)
    assert set(fields) == set(cgss.FACTUAL_FIELDS)
    assert "order matters" in fields["key_concepts"]
    assert "size matters" in fields["key_concepts"]
    assert "component-wise" in fields["worked_examples"]
    assert "the answer" in fields["descriptive_answers"]
    assert "mcqs" not in fields


def test_stem_match():
    assert cgss.stem_match("representation", "represented")
    assert cgss.stem_match("vectors", "vector")
    assert cgss.stem_match("independence", "independent")
    assert not cgss.stem_match("cat", "category")


def test_term_coverage():
    fn = lambda q: ["vector", "matrix"]
    assert cgss.term_coverage("q", "Adding two vectors.", key_terms_fn=fn) == 0.5
    assert cgss.term_coverage("q", "vectors and matrix", key_terms_fn=fn) == 1.0


def test_evidence_support():
    assert cgss.evidence_support(4, 3) == 0.75
    assert cgss.evidence_support(0, 0) is None
    assert cgss.evidence_support(None, None) is None


def test_curriculum_alignment():
    fn = lambda q: ["vector", "matrix"]
    resp = {"explanation": "Adding two vectors."}
    assert cgss.curriculum_alignment("q", resp, key_terms_fn=fn) == 0.5
    assert abs(cgss.curriculum_alignment("q", resp, semantic_sim=1.0, key_terms_fn=fn) - 0.75) < 1e-9
    assert abs(
        cgss.curriculum_alignment("q", resp, semantic_sim=1.0, alignment_warning="drift", key_terms_fn=fn) - 0.5
    ) < 1e-9


def test_citation_coverage():
    resp = {
        "explanation": "A [Source: a.pdf, p.1] B",
        "key_concepts": ["c"],
        "worked_examples": ["d"],
        "revision_notes": "e",
    }
    assert abs(cgss.citation_coverage(resp, citation_fabrication_rate=0.0) - 0.25) < 1e-9
    assert abs(cgss.citation_coverage(resp, citation_fabrication_rate=0.5) - 0.125) < 1e-9
    assert cgss.citation_coverage(resp, citation_fabrication_rate=None) == 0.0
    assert cgss.citation_coverage({}, citation_fabrication_rate=0.0) is None


def test_scope_compliance():
    assert cgss.scope_compliance("out_of_scope", abstained=True, alignment_warning=None) == 1.0
    assert cgss.scope_compliance("out_of_scope", abstained=False, alignment_warning=None) == 0.0
    assert cgss.scope_compliance("in_scope", abstained=False, alignment_warning=None) == 1.0
    assert cgss.scope_compliance("in_scope", abstained=False, alignment_warning="drift") == 0.5
    assert cgss.scope_compliance("in_scope", abstained=False, alignment_warning=None, false_abstention=True) == 0.0


def test_combine_and_renormalize():
    dims = {"es": 0.8, "ca": 0.6, "cc": 0.4, "sc": 1.0}
    expected = 0.35 * 0.8 + 0.25 * 0.6 + 0.20 * 0.4 + 0.20 * 1.0
    assert abs(cgss.combine_cgss(dims, cgss.DEFAULT_WEIGHTS) - expected) < 1e-9
    w = cgss.renormalized_weights({"es": None, "ca": 0.6, "cc": 0.4, "sc": 1.0}, cgss.DEFAULT_WEIGHTS)
    assert set(w) == {"ca", "cc", "sc"} and abs(sum(w.values()) - 1.0) < 1e-9
    assert cgss.combine_cgss({"es": None, "ca": None, "cc": None, "sc": None}, cgss.DEFAULT_WEIGHTS) is None
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv\Scripts\python.exe -m pytest tests/test_cgss.py -q` (workdir `backend`)
Expected: FAIL / collection error — no module `evals.cgss`.

- [ ] **Step 3: Implement `backend/evals/cgss.py`**

Pure module (stdlib + `re` only at import; no `app`, no matplotlib). Key points:
- `factual_field_texts` maps the five fields to text, flattening `key_concepts`/`worked_examples` via `text`/`problem`+`solution`/`question`+`answer` (or `str` item), and `descriptive_answers` from `descriptive_questions[].answer`; `None` → `""`.
- `has_inline_citation` = `re.search(r"\[source\s*:", text, re.IGNORECASE)`.
- `_stem(token)` lowercases, strips non-alnum, then strips the first matching suffix from `("ations","ation","ingly","edly","ness","ment","ance","ence","ity","ies","ing","ed","ly","al","s")` when the remainder is ≥3 chars. `stem_match(a,b)` = `_stem(a)==_stem(b)` or (len≥4 stem is a prefix of the other stem).
- `term_coverage` lazily imports `app.services.evidence.key_terms` when `key_terms_fn` is `None`; returns matched/len(terms), `0.0` if no terms.
- `curriculum_alignment` = `clamp(base − penalty, 0, 1)` where `base = tc` if `semantic_sim is None` else `0.5*tc + 0.5*semantic_sim`, and `penalty = ALIGNMENT_PENALTY if alignment_warning else 0`.
- `citation_coverage` = `clamp(valid_rate × section_coverage, 0, 1)`, `valid_rate = 1−cfr` or `0.0` when `cfr is None`; `section_coverage` over non-empty fields (once each); `None` if no non-empty fields.
- `scope_compliance` per the tests above.
- `renormalized_weights` keeps only non-`None` keys, normalizes to sum 1; `combine_cgss` returns `None` when nothing is defined.

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv\Scripts\python.exe -m pytest tests/test_cgss.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/evals/cgss.py backend/tests/test_cgss.py
git commit -m "feat(cgss): pure curriculum-grounded generation score dimensions"
```

---

### Task 2: Orchestration, weights, report text, optional LLM alignment

**Files:**
- Modify: `backend/evals/cgss.py`
- Test: `backend/tests/test_cgss.py`

**Interfaces:**
- Consumes: Task 1's functions.
- Produces:
  - `parse_weights(spec: str) -> dict[str, float]` — `"0.35,0.25,0.20,0.20"` → `{"es":…,"ca":…,"cc":…,"sc":…}`; raises `ValueError` for wrong count / non-numeric / non-positive sum.
  - `score_row(row: dict, weights: dict = DEFAULT_WEIGHTS, *, semantic_sim=None, key_terms_fn=None) -> dict` → keys `cgss`, `cgss_es`, `cgss_ca`, `cgss_cc`, `cgss_sc`, `cgss_regime`, `cgss_eligible`, `cgss_weights`.
  - `summarize_cgss(rows: list[dict], weights: dict = DEFAULT_WEIGHTS) -> dict` → `{label, cgss, cgss_es, cgss_ca, cgss_cc, cgss_sc (each a metrics.summarize dict), n_eligible, n_out_of_scope, n_false_abstention, out_of_scope_caught, out_of_scope_total, false_abstention_rate}`.
  - `render_report(meta: dict, summary: dict, figures: list[dict]) -> str` — Markdown.
  - `alignment_llm(query: str, response: dict, *, call_json=None) -> float | None` — 0/0.5/1 from an LLM rubric; `None` on error (caller falls back to the heuristic).

- [ ] **Step 1: Write the failing tests** (append to `backend/tests/test_cgss.py`)

```python
def _row(**kw):
    base = {
        "id": "q1", "query": "What is a vector?", "expect": "in_scope",
        "abstained": False, "mock": False, "claims_total": 4, "claims_supported": 3,
        "citation_fabrication_rate": 0.0, "alignment_warning": None,
        "raw_response": {
            "explanation": "A vector [Source: a.pdf, p.1]", "key_concepts": ["v"],
            "worked_examples": [], "descriptive_questions": [], "revision_notes": "",
        },
    }
    base.update(kw)
    return base


def test_parse_weights():
    assert cgss.parse_weights("0.35,0.25,0.20,0.20") == cgss.DEFAULT_WEIGHTS
    with pytest.raises(ValueError):
        cgss.parse_weights("0.5,0.5")
    with pytest.raises(ValueError):
        cgss.parse_weights("x,y,z,w")


def test_score_row_eligible():
    out = cgss.score_row(_row(), key_terms_fn=lambda q: ["vector"])
    assert out["cgss_eligible"] is True
    assert out["cgss_es"] == 0.75
    assert 0.0 <= out["cgss"] <= 1.0 and out["cgss_regime"] == "in_scope"


def test_score_row_out_of_scope_not_eligible():
    out = cgss.score_row(_row(expect="out_of_scope", abstained=True), key_terms_fn=lambda q: ["vector"])
    assert out["cgss_eligible"] is False and out["cgss"] is None and out["cgss_sc"] == 1.0


def test_score_row_false_abstention_and_missing_response():
    out = cgss.score_row(_row(abstained=True, false_abstention=True, raw_response=None),
                         key_terms_fn=lambda q: ["vector"])
    assert out["cgss_eligible"] is False and out["cgss"] is None


def test_summarize_cgss():
    row = {**_row(), **cgss.score_row(_row(), key_terms_fn=lambda q: ["vector"])}
    s = cgss.summarize_cgss([row])
    assert s["cgss"]["n"] == 1 and s["label"] == cgss.NOT_VALIDATED_LABEL


def test_render_report_has_label_and_figures():
    md = cgss.render_report(
        {"collection_name": "X"},
        {"cgss": {"n": 1, "mean": 0.7, "median": 0.7, "min": 0.7, "max": 0.7}, "label": cgss.NOT_VALIDATED_LABEL},
        [{"title": "Fig 1", "caption": "cap", "path": "fig1.png"}],
    )
    assert "not yet validated" in md and "Fig 1" in md


def test_alignment_llm_and_fallback():
    assert cgss.alignment_llm("q", {"explanation": "x"}, call_json=lambda s, u: {"score": 0.5}) == 0.5
    def boom(system, user):
        raise RuntimeError("nope")
    assert cgss.alignment_llm("q", {"explanation": "x"}, call_json=boom) is None
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv\Scripts\python.exe -m pytest tests/test_cgss.py -q`
Expected: FAIL — missing `parse_weights`, `score_row`, etc.

- [ ] **Step 3: Implement** the new functions in `cgss.py`.

`score_row` regime decision: `mock` → `"mock"`; `error` → `"error"`; `expect == "out_of_scope"` → `"out_of_scope"`; `abstained` → `"false_abstention"`; else `"in_scope"`. Only `"in_scope"` is eligible. For eligible rows compute ES/CA/CC/SC and `combine_cgss`. For non-eligible rows leave `es/ca/cc` as `None` but set `sc` (so out-of-scope compliance is still visible). `summarize_cgss` uses `evals.metrics.summarize` over eligible rows for each dimension. `render_report` builds a short Markdown: title, the `NOT_VALIDATED_LABEL`, a dimension table, the figure list with captions, and a limitations line. `alignment_llm` lazily imports `evals.judge._call_json` when `call_json` is `None`, prompts for strict JSON `{"score": 0/0.5/1, "reason": "…"}`, clamps, and returns `None` on any exception.

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv\Scripts\python.exe -m pytest tests/test_cgss.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/evals/cgss.py backend/tests/test_cgss.py
git commit -m "feat(cgss): row scoring, weights, summary and report text"
```

---

### Task 3: Figures

**Files:**
- Create: `backend/evals/plots.py`
- Modify: `backend/requirements.txt` (add `matplotlib==3.8.4`)
- Test: `backend/tests/test_cgss.py`

**Interfaces:**
- Consumes: CGGS payload dicts `{meta, summary, rows}`.
- Produces: `make_all_figures(payloads: list[dict], out_dir: Path, *, dpi: int = 300) -> list[dict]` — writes `fig1…fig7` as `.png` and `.svg` into `out_dir`, writes `figures.json`, returns `[{"title","caption","path"}]`.

- [ ] **Step 1: Install the dependency**

Run: `.venv\Scripts\python.exe -m pip install matplotlib==3.8.4` (workdir `backend`); add `matplotlib==3.8.4` to `backend/requirements.txt`.

- [ ] **Step 2: Write the failing test** (append to `backend/tests/test_cgss.py`)

```python
def _payload():
    def r(i, **kw):
        base = {"cgss": 0.8, "cgss_es": 0.9, "cgss_ca": 0.7, "cgss_cc": 0.6, "cgss_sc": 1.0,
                "cgss_eligible": True, "expect": "in_scope", "groundedness": 0.9,
                "hallucination_rate": 0.1, "correctness": 0.5, "p_at_5": 1.0,
                "latency_s": 5.0, "query": f"q{i}"}
        base.update(kw); return base
    rows = [r(1), r(2), r(3, expect="out_of_scope", cgss_eligible=False, cgss=None)]
    summary = {"cgss": {"n": 2, "mean": 0.8, "median": 0.8, "min": 0.7, "max": 0.9},
               "out_of_scope_total": 1, "out_of_scope_caught": 1, "n_false_abstention": 0}
    return {"meta": {"collection_name": "X", "difficulty": "medium"}, "summary": summary, "rows": rows}


def test_make_all_figures(tmp_path):
    from evals import plots
    entries = plots.make_all_figures([_payload()], tmp_path)
    assert (tmp_path / "fig1_dimension_means.png").exists()
    assert (tmp_path / "fig1_dimension_means.svg").exists()
    assert (tmp_path / "figures.json").exists()
    assert entries and all({"title", "caption", "path"} <= set(e) for e in entries)
```

- [ ] **Step 3: Run test to verify it fails**

Run: `.venv\Scripts\python.exe -m pytest tests/test_cgss.py::test_make_all_figures -q`
Expected: FAIL — no module `evals.plots`.

- [ ] **Step 4: Implement `backend/evals/plots.py`**

Call `matplotlib.use("Agg")` before importing `pyplot`. Provide the figures from the spec §6.5: `fig1_dimension_means`, `fig2_cgss_distribution`, `fig3_per_query_breakdown`, `fig4_metric_correlation` (Spearman via `scipy.stats.spearmanr`, drop all-`None`/constant columns), `fig5_cgss_vs_hallucination` (least-squares line via `numpy.polyfit`), `fig6_scope_abstention`, and `fig7_difficulty_effect` **only** when `{meta['difficulty']}` across `payloads` has ≥2 values. Save each with `fig.savefig(base.with_suffix('.png'), dpi=dpi)` and `base.with_suffix('.svg')`; write `figures.json`. If `matplotlib` import fails, print a clear one-line message and return `[]`.

- [ ] **Step 5: Run test to verify it passes**

Run: `.venv\Scripts\python.exe -m pytest tests/test_cgss.py -q`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add backend/evals/plots.py backend/tests/test_cgss.py backend/requirements.txt
git commit -m "feat(cgss): paper-ready figures"
```

---

### Task 4: Persist raw responses and reference answers

**Files:**
- Modify: `backend/evaluate.py`
- Test: `backend/tests/test_cgss.py`

**Interfaces:**
- Produces: every saved row carries `raw_response` (the `/generate` JSON) and `reference_answer`; `_judge_row` no longer discards the response.

- [ ] **Step 1: Write the failing tests** (append to `backend/tests/test_cgss.py`)

```python
def test_judge_row_preserves_raw_response():
    import evaluate
    row = {"query": "x", "_response": {"explanation": "hi"}, "reference_answer": "ref"}
    evaluate._judge_row(row, "none")
    assert row["raw_response"] == {"explanation": "hi"}
    assert row["reference_answer"] == "ref"


def test_save_results_persists_raw_response(tmp_path):
    import json as _json
    import evaluate
    rows = [{"id": "q1", "query": "x", "expect": "in_scope",
             "raw_response": {"explanation": "hi"}, "reference_answer": "ref",
             "p_at_5": 1.0, "retrieved_pages": []}]
    _, json_path = evaluate._save_results(rows, {"n": 1}, {"collection_name": "X"}, tmp_path, "llm")
    data = _json.loads(json_path.read_text(encoding="utf-8"))
    assert data["rows"][0]["raw_response"] == {"explanation": "hi"}
    assert data["rows"][0]["reference_answer"] == "ref"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv\Scripts\python.exe -m pytest tests/test_cgss.py -k "raw_response" -q`
Expected: FAIL.

- [ ] **Step 3: Implement**

In `_generate_row`, store `row["reference_answer"] = reference` (drop the private `_reference`). In `_judge_row`, set `row["raw_response"] = response` right after retrieving it and read the reference from `row.get("reference_answer")`. In `_save_results`, keep the `raw_response`/`reference_answer` fields (they have no `_` prefix so they persist); leave the CSV `fields` list unchanged here.

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv\Scripts\python.exe -m pytest tests/test_cgss.py -k "raw_response" -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/evaluate.py backend/tests/test_cgss.py
git commit -m "fix(eval): persist raw responses and reference answers for regrade"
```

---

### Task 5: Wire CGGS into the runner

**Files:**
- Modify: `backend/evaluate.py`, `backend/evals/README.md`
- Test: `backend/tests/test_cgss.py`

**Interfaces:**
- Consumes: `evals.cgss`, `evals.plots`.
- Produces:
  - `_apply_cgss(rows: list[dict], weights: dict, *, embedder=None, alignment_llm_fn=None) -> dict` — sets `cgss*` fields on each row, returns `cgss.summarize_cgss(rows, weights)`.
  - CLI flags `--cgss/--no-cgss` (default on; auto-off under `--judge none` unless explicit), `--cgss-weights`, `--cgss-alignment-llm`, `--figures`, `--figures-dir`.
  - Writes `results/cgss_<stamp>.json` (payload) and `results/cgss_report.md`; adds `cgss, cgss_es, cgss_ca, cgss_cc, cgss_sc, cgss_regime` to the CSV.

- [ ] **Step 1: Write the failing test** (append to `backend/tests/test_cgss.py`)

```python
def test_apply_cgss_sets_fields_and_summary():
    import evaluate
    rows = [{"id": "q1", "query": "What is a vector?", "expect": "in_scope", "abstained": False,
             "mock": False, "claims_total": 4, "claims_supported": 3,
             "citation_fabrication_rate": 0.0, "alignment_warning": None,
             "raw_response": {"explanation": "A vector [Source: a.pdf, p.1]"}}]
    summary = evaluate._apply_cgss(rows, cgss.DEFAULT_WEIGHTS, embedder=lambda q, r: 0.9)
    assert rows[0]["cgss_eligible"] is True and rows[0]["cgss"] is not None
    assert summary["cgss"]["n"] == 1 and summary["label"] == cgss.NOT_VALIDATED_LABEL
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv\Scripts\python.exe -m pytest tests/test_cgss.py::test_apply_cgss_sets_fields_and_summary -q`
Expected: FAIL — no `_apply_cgss`.

- [ ] **Step 3: Implement**

- Build `_apply_cgss(rows, weights, *, embedder=None, alignment_llm_fn=None)`: for each row compute `semantic_sim = embedder(row["query"], row.get("raw_response") or {})` when `embedder` is provided and the row is in-scope/non-abstained; when `alignment_llm_fn` is set, use its value for CA instead of the heuristic (record via `cgss_method`); merge `cgss.score_row(...)` into the row; return `cgss.summarize_cgss(rows, weights)`.
- Add `_embedder()` using the lazy app embedding model (same pattern as `evals/judge.judge_claims_embedding`) returning a callable `(query, response) -> float | None` (clamped cosine), or `None` on failure.
- In `main()`: parse the new flags; after the judge phase call `_apply_cgss` when CGGS is on; write `results/cgss_<stamp>.json` and `results/cgss_report.md` via `cgss.render_report`; extend the CSV `fields` and the printed summary.
- Update `backend/evals/README.md`: add a CGGS section (formula, dimensions, the `--cgss*` flags, `--figures`) and **remove/replace the false "re-judge a saved run" claim** with the correct `--regrade` behaviour.

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv\Scripts\python.exe -m pytest tests/test_cgss.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/evaluate.py backend/evals/README.md backend/tests/test_cgss.py
git commit -m "feat(cgss): compute and report CGGS in the evaluation runner"
```

---

### Task 6: `--regrade` and `--rejudge`

**Files:**
- Modify: `backend/evaluate.py`
- Test: `backend/tests/test_cgss.py`

**Interfaces:**
- Produces:
  - `load_saved_run(path) -> dict`
  - `regrade(path, *, weights, cgss_on=True, embedder=None, out_dir) -> dict` — recomputes CGGS + summary + `results/cgss_<stamp>.json` + report from a saved run's `raw_response`/`judge_details`; **no backend/LLM calls** unless `rejudge` is set.

- [ ] **Step 1: Write the failing test** (append to `backend/tests/test_cgss.py`)

```python
def test_regrade_recomputes_cgss_from_saved_run(tmp_path):
    import json as _json
    import evaluate
    run = {"meta": {"collection_name": "X", "difficulty": "medium", "collection_id": 3},
           "summary": {},
           "rows": [{"id": "q1", "query": "What is a vector?", "expect": "in_scope",
                     "abstained": False, "mock": False, "claims_total": 4, "claims_supported": 3,
                     "citation_fabrication_rate": 0.0, "alignment_warning": None,
                     "raw_response": {"explanation": "A vector [Source: a.pdf, p.1]"}}]}
    p = tmp_path / "run.json"
    p.write_text(_json.dumps(run), encoding="utf-8")
    out = evaluate.regrade(p, weights=cgss.DEFAULT_WEIGHTS, cgss_on=True, embedder=lambda q, r: 0.9, out_dir=tmp_path)
    assert out["summary"]["cgss"]["n"] == 1
    assert (tmp_path / "cgss_report.md").exists()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv\Scripts\python.exe -m pytest tests/test_cgss.py::test_regrade_recomputes_cgss_from_saved_run -q`
Expected: FAIL — no `regrade`.

- [ ] **Step 3: Implement** `load_saved_run` + `regrade`, and wire `--regrade <run>` / `--rejudge llm` into `main()` (regrade short-circuits before login). `--rejudge llm` re-runs `_judge_row` for rows that have a `reference_answer`.

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv\Scripts\python.exe -m pytest tests/test_cgss.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/evaluate.py backend/tests/test_cgss.py
git commit -m "feat(cgss): quota-free regrade from a saved run"
```

---

### Task 7: Docs + live run + figures

**Files:**
- Modify: `docs/ADDITIONAL_CONTRIBUTIONS.md` (§7 status + Phase 5 checklist)

- [ ] **Step 1:** Update `docs/ADDITIONAL_CONTRIBUTIONS.md` §7 to *"proposed — score + figures implemented, human validation pending"* and tick the Phase 5 checklist items that are now done (leave "validate against teacher judgments" unticked).

- [ ] **Step 2:** Run the full test suite.

Run: `.venv\Scripts\python.exe -m pytest -q` (workdir `backend`)
Expected: all pass (previous 37 + new CGGS tests).

- [ ] **Step 3:** Confirm the backend is up, then run the evaluation with figures.

Run: `.venv\Scripts\python.exe evaluate.py --judge llm --sleep 60 --judge-sleep 60 --figures`
Expected: rows judged, `results/figures/fig1…` written, `results/cgss_<stamp>.json` and `results/cgss_report.md` written. If the free tier forces mock fallbacks, re-run `--regrade` on the saved run to regenerate figures/quota-free.

- [ ] **Step 4:** Verify the artifacts exist.

Run: `Get-ChildItem backend\results\figures` and `Get-Content backend\results\cgss_report.md`
Expected: `fig1…` PNG/SVG + `figures.json`, and a report carrying the "not yet validated" label.

- [ ] **Step 5: Commit**

```bash
git add docs/ADDITIONAL_CONTRIBUTIONS.md
git commit -m "docs(cgss): mark score + figures implemented, validation pending"
```

---

## Self-Review

- **Spec coverage:** dimensions/formulas/weights (T1), regimes + label (T2), figures 1–7 (T3), save fix (T4), runner wiring + CLI + outputs + README (T5), `--regrade`/`--rejudge` (T6), docs + live run (T7). Non-goal (no validation module, no app changes) respected. Covered.
- **Type consistency:** `score_row` returns `cgss/cgss_es/cgss_ca/cgss_cc/cgss_sc/cgss_regime/cgss_eligible/cgss_weights`; `_apply_cgss` returns the `summarize_cgss` dict; `make_all_figures` returns `{title,caption,path}` used by `render_report`. Names match across tasks.
- **Review Focus:** missing `raw_response` (T2 `test_score_row_false_abstention_and_missing_response`), list/dict/None fields (T1 `test_factual_field_texts_handles_lists_and_none`), malformed weights (T2 `test_parse_weights`), ES undefined renormalization (T1 `test_combine_and_renormalize`), matplotlib missing/headless (T3 clear message + `Agg`). All pinned.
- **Proportion:** the plan gives signatures and assertions, not bodies, except where the value is pinned by the spec.
