# CGGS — Curriculum-Grounded Generation Score (offline evaluation)

**Date:** 2026-12-11
**Status:** Design — awaiting approval
**Branch:** `feature/cgss-evaluation`
**Scope of change:** `backend/evals/`, `backend/evaluate.py`, `backend/tests/`, `docs/` only. **No changes to `app/` or the frontend.**

---

## 1. Context

The project ships six of seven features; **CGGS (feature 7) is "Not done"**. The spec
(`docs/ADDITIONAL_CONTRIBUTIONS.md` §7) defines CGGS as a *proposed evaluation framework*
for how well a generation satisfies **curriculum-grounded** generation — not fluency. It
names four dimensions and says CGGS must be **defined, computed per generation, stored,
compared with established RAG metrics, and validated against teacher judgments** before it
is called a metric.

The raw signals already exist in the live pipeline and the eval runner:

- `app/services/evidence.py` → `evidence_score` (composite `0.7·max + 0.3·mean(top-3)`),
  sufficiency gate (`SUFFICIENT_SCORE=0.30`, `MARGINAL_SCORE=0.15`), abstention.
- `app/services/validator.py` → `citation_issues` (citation↔evidence traceability),
  `alignment_warning` (scope drift + class/level mismatch).
- `backend/evaluate.py` + `evals/metrics.py` + `evals/judge.py` → retrieval metrics
  (P/R/Hit@5), groundedness, hallucination, correctness, MCQ accuracy, latency; LLM judge
  with a local MiniLM fallback; over a gold-labelled dataset (`evals/dataset.json`).

Nothing aggregates these into a defined, stored, plottable score. That is the gap CGGS fills.

## 2. Intent and why

Give the project a **defensible, reproducible evaluation framework** that (a) turns the
existing signals into a documented per-generation score with a per-dimension breakdown,
(b) aggregates it over a dataset run, (c) produces **paper-ready figures**, and (d) keeps CGGS
honestly labelled **"not yet validated"** while leaving a clear path to human validation later.
It must run **independently of the app** (offline, over the live API's JSON) and add **no app
behaviour**.

## 3. Goals / Non-goals / Anti-goals

**Goals**
- A formally defined CGGS: four dimensions, explicit formulas, explicit edge-case handling.
- Per-generation breakdown **and** stored output (CSV + JSON) that a paper can cite.
- Aggregation over a run with the existing metrics, split in-scope vs out-of-scope.
- Paper-ready figures (PNG 300 dpi + SVG) with captions.
- Offline re-analysis: recompute CGGS/figures from a **saved run** without new LLM calls.
- Pure-function tests for every dimension, plus a headless figure-render smoke test.

**Non-goals**
- No change to application code, API responses, DB schema, or the UI (that was approach B).
- No real-time/in-app scoring; no new service; no new paid API.
- No human-validation module in this build — `validation.py`, the rating sheet and the
  correlation study are **deferred** (see §6.6).
- No claim that CGGS is a validated metric until human ratings exist.

**Anti-goals (fail even if it "works")**
- Inventing a formula in the paper that the code does not actually compute.
- Hiding the judge method or presenting an embedding proxy as entailment.
- Averaging abstained/out-of-scope/mock rows into the CGGS mean and inflating it.
- Figures that change between runs of the same saved data (nondeterminism).

## 4. Constraints

- Runs against the **already-running** backend (`localhost:8000`) via HTTP; no app imports
  for generation. (Local MiniLM via `app.services.embeddings` is reused for embeddings only,
  exactly as `evals/judge.py` already does.)
- Must work fully local with `--judge embedding` (free-tier reality: Groq is ~8k tok/min).
- Existing runner contract preserved: two-phase generate→judge, `results/eval_<stamp>.{csv,json}`.
- `numpy` and `scipy` are present; **`matplotlib` must be added** to `requirements.txt`.

## 5. Approaches considered

- **(A) Offline evaluation framework — chosen.** Extend the eval runner with CGGS + plots.
  Independent of the app; fastest path to paper results; reuses everything built.
- **(B) Live in-app scoring.** Compute CGGS per `/generate`, store it, show a UI breakdown.
  Matches the spec's "per-generation storage" literally, but touches models/API/UI and would
  need a no-extra-LLM design. Out of scope by choice (the user wants the evaluation track).
- **(C) Shared scorer for both.** One module used by app and eval. More work, more coupling,
  and only worth it if CGGS ships in the product — deferred.

**Decision:** approach A. CGGS is computed and stored as an *evaluation artifact*, not in the
app. If it later ships in-app, the pure dimension functions in `evals/cgss.py` can be reused.

## 6. Design

### 6.1 Module layout

```
backend/
  evaluate.py                 # extend: compute CGGS in the judge phase, add --cgss/--regrade/--figures
  evals/
    cgss.py                   # NEW — pure, offline CGGS: dimension functions + combine
    plots.py                  # NEW — matplotlib figures from CGSS payloads
    metrics.py                # unchanged (helpers reused)
    judge.py                  # unchanged (claims + groundedness reused)
    dataset.json              # unchanged (12 in-scope + 3 out-of-scope queries)
  tests/
    test_cgss.py              # NEW — pure dimension tests + figure smoke test
```

The paper-facing report is a **generated** artifact under `results/` (see §6.9).

### 6.2 CGGS definition (the part the paper must match the code)

Four dimensions, each in `[0,1]`. Default weights (configurable via `--cgss-weights`),
**renormalized over dimensions that are defined for a given row**:

| Dim | Name | Weight | Meaning |
|-----|------|--------|---------|
| ES | Evidence Support | 0.35 | claims supported by retrieved approved sources |
| CA | Curriculum Alignment | 0.25 | response targets the asked syllabus topic/scope |
| CC | Citation Coverage | 0.20 | important content carries valid, traceable references |
| SC | Scope Compliance | 0.20 | stays inside the curriculum boundary |

`CGGS = Σ wᵢ·dᵢ / Σ wᵢ` over defined dimensions.

**ES — Evidence Support.** `ES = supported_claims / total_claims` (existing `groundedness`).
If `total_claims == 0` → `ES = None` (excluded; no invention).

**CA — Curriculum Alignment** (offline, no extra LLM by default):
`CA = clamp(0.5·term_coverage + 0.5·semantic_sim − penalty, 0, 1)`
- `response_text` is the concatenation of the **factual sections** (explanation, key_concepts,
  worked_examples, descriptive answers, revision_notes) — the same set used for claims and CC,
  *not* only explanation + descriptive answers.
- `term_coverage` = share of the query's key terms (`app.services.evidence.key_terms`) found in
  `response_text`. Matching normalizes tokens (lowercase, alphanumeric), strips a small suffix set
  (`ations/ation/ingly/edly/ness/ment/ance/ence/ity/ies/ing/ed/ly/al/s`), and treats two tokens as
  matching when their stems are equal or a ≥4-character stem is a prefix of the other. So
  "represented" ↔ "representation" and "chemistry" ↔ "chemical" match; "cat" ↔ "category" do not.
- `semantic_sim` = local MiniLM cosine(query, `response_text`), clamped to `[0,1]`.
- `penalty` = `0.25` if `alignment_warning` is present, else `0`.
- Optional opt-in `--cgss-alignment-llm`: a strict LLM rubric (0/0.5/1). Off by default to
  protect quota; when on, recorded in `cgss_method`.

**CC — Citation Coverage.** `CC = valid_rate · section_coverage`
- `valid_rate = 1 − citation_fabrication_rate` (existing helper) — share of the **global
  `citations` array** that traces to retrieved evidence.
- `section_coverage` = (non-empty factual **fields** whose text contains an inline citation
  marker) ÷ (non-empty factual fields). The five fields are explanation, key_concepts,
  worked_examples, descriptive answers (from `descriptive_questions[].answer`), revision_notes
  — each named field counts **once** regardless of list length, so the score does not shrink as
  a response gets longer. A field is non-empty if it has any text; it is covered if that text
  matches `\[source:` case-insensitively (the same marker `validator.py`/`judge.py` use). The
  global `citations` array (which the backend auto-fills) is *not* used for `section_coverage`.
- If there are no citations but factual claims exist → `CC = 0`. If abstained → `None`.

**SC — Scope Compliance.**
- `expect == out_of_scope`: `SC = 1.0` if the response abstained, else `0.0`.
- `expect == in_scope`: `SC = 1.0` if no `alignment_warning` and not a false abstention;
  `0.5` if `alignment_warning` present; `0.0` if a false abstention.

**Row regimes (honesty, same spirit as the current runner).** The headline **CGGS mean means
"quality of generated content"**, so it excludes every non-generation row:
- In-scope, non-abstained, non-mock → full CGGS.
- Out-of-scope → **excluded** from the CGGS mean; reported via the scope/abstention axis
  (SC is still shown per row).
- In-scope false abstention → **excluded** from the CGGS mean (there is no content to score);
  counted separately as a **false-abstention rate** and shown in `fig6`.
- Mock → excluded from all CGGS means.

**Stated limitations (documented, not hidden):** claim↔citation is not 1:1, so CC is a
coverage proxy; CA's `semantic_sim` is similarity, not entailment; SC leans on the app's
heuristic `alignment_warning`.

### 6.3 Data flow

0. **Save fix (prerequisite).** `evaluate.py` currently pops `_response` in `_judge_row`, so
   judged rows are saved with **no `raw_response`** (verified: all 10 runs in
   `backend/results/` have zero) — the README's "re-judge a saved run" claim is today false.
   This design persists `raw_response` and `reference_answer` on **every** row so `--regrade`
   and offline re-analysis actually work. Consequence: judged-run JSON grows, and `--regrade`
   only works on runs produced by the updated runner (older runs lack the data — a fresh run
   is required first).
1. **Generate phase** (existing) — `/generate` per dataset query; rows keep the response.
2. **Judge phase** (existing) — groundedness/correctness/MCQ → feeds ES.
3. **CGGS phase** (new) — compute ES/CA/CC/SC + weighted CGGS per row from the stored
   response + judge verdicts; attach `cgss`, `cgss_es`, `cgss_ca`, `cgss_cc`, `cgss_sc`,
   `cgss_method`, `cgss_weights`.
4. **Report/save** — add CGGS columns to the CSV; persist `raw_response` + `reference_answer` +
   `judge_details`; add a `cgss` block to the JSON summary; write a dedicated
   `results/cgss_<stamp>.json` (paper-friendly per-row breakdown + summary).
5. **Figures** — `plots.make_all_figures(cgss_payloads, out_dir)`.
6. **Regrade** — `--regrade results/eval_<stamp>.json` **recomputes CGGS + summary + figures
   from the stored per-row data** (`raw_response`, `judge_details`) with **no backend or LLM
   calls** (quota-free iteration). It reuses stored judge verdicts — it does not re-run the
   judge. `--rejudge llm` is an explicit opt-in to re-run the LLM judge (only for rows with a
   saved `reference_answer`); that path is *not* quota-free.

### 6.4 CLI additions (all optional; existing flags unchanged)

| Flag | Meaning |
|------|---------|
| `--cgss` / `--no-cgss` | compute CGGS (default on; forced off under `--judge none` unless `--cgss` is explicit) |
| `--cgss-weights "0.35,0.25,0.20,0.20"` | ES,CA,CC,SC weights |
| `--cgss-alignment-llm` | opt-in LLM alignment rubric |
| `--figures` | render figures after the run |
| `--figures-dir <path>` | output dir (default `results/figures`) |
| `--regrade <run.json>` | recompute CGGS + summary + figures from a saved run's **stored** data (no backend/LLM calls) |
| `--rejudge llm` | with `--regrade`, re-run the LLM judge instead of reusing stored verdicts (needs `reference_answer`; **not** quota-free) |

### 6.5 Figures (paper-ready, 300 dpi PNG + SVG, `results/figures/`)

1. `fig1_dimension_means` — ES/CA/CC/SC means with error bars + overall CGGS marker.
2. `fig2_cgss_distribution` — CGGS histogram with mean/median.
3. `fig3_per_query_breakdown` — stacked horizontal bars: each query's weighted dimension
   contributions to CGGS.
4. `fig4_metric_correlation` — Spearman heatmap of {CGGS, ES, CA, CC, SC} × {groundedness,
   hallucination, correctness, P@5, latency}. Shows CGGS is related but not redundant.
5. `fig5_cgss_vs_hallucination` — scatter + least-squares line (expected negative slope).
6. `fig6_scope_abstention` — out-of-scope caught vs in-scope false abstentions.
7. `fig7_difficulty_effect` — CGGS by difficulty; rendered only when the plots CLI is given
   **≥2 CGSS payloads with distinct `meta.difficulty`** (the runner evaluates a single
   difficulty per run, so this is a multi-run aggregation, not a per-run figure). Omitted
   otherwise.

The plots CLI accepts **one or more** `cgss_*.json` payloads. `fig4`/`fig5` need
`correctness`/`mcq_accuracy`, which only exist under `--judge llm`; under `--judge
embedding`/`none` those series are dropped and the report states which metrics degraded.
**The paper's headline run is `--judge llm`** (LLM judge, with the local embedding fallback
for any batch the free tier rejects, labelled `[fallback]`); `--judge embedding` is the fully
local, degraded mode. Each figure function returns a `{title, caption, path}` entry collected
into `results/figures/figures.json` so the report can embed captions verbatim.

### 6.6 Human validation — deferred (not built this round)

Decision (2026-12-11): the validation module is **not built**. `evals/validation.py`, the
teacher rating sheet, and the correlation study (Pearson/Spearman, MAE, `fig8`) are documented
as **future work**. Consequences:

- Every CGGS output carries the label **"judge-based proxy — not yet validated against teacher
  judgments"**, and `docs/ADDITIONAL_CONTRIBUTIONS.md` keeps CGGS at *"proposed — score +
  figures implemented, human validation pending"*.
- When validation is wanted later, the saved `results/cgss_<stamp>.json` already carries the
  per-row dimensions and response text a rating sheet needs, so the module can be added without
  re-running the pipeline.

### 6.7 Tests (`backend/tests/test_cgss.py`, offline)

- `evidence_support`: clean vs no-claims vs partially-supported.
- `curriculum_alignment`: on-topic vs off-topic vs alignment-warning penalty; stem match
  ("represented" ↔ "representation") counted, unrelated tokens not.
- `citation_coverage`: valid citations, fabricated citations, no citations w/ claims, abstained;
  **field-level** coverage counts each named field once regardless of list length.
- `scope_compliance`: out-of-scope abstained (1.0) vs generated (0.0); in-scope clean vs warning.
- `combine_cgss`: weight renormalization when a dimension is `None`.
- `regime_exclusion`: false-abstention and out-of-scope rows are excluded from the CGGS mean
  and surfaced as separate rates.
- `plots.make_all_figures`: render from a tiny fixture with matplotlib `Agg`; assert files +
  `figures.json` exist. No network, no LLM.
- `--regrade` round-trip: load a small saved-run fixture **that contains `raw_response`**,
  assert CGGS + summary recomputed with no network.

### 6.8 Dependencies and docs

- Add `matplotlib==3.8.4` to `backend/requirements.txt`; install into `.venv`.
- Update `backend/evals/README.md` (CGGS definition, figures, `--regrade`; **fix the false
  "re-judge a saved run" claim** about `raw_response`).
- Update `docs/ADDITIONAL_CONTRIBUTIONS.md` §7 status + Phase 5 checklist → *"score + figures
  implemented, human validation pending"*.
- A paper-facing report (`results/cgss_report.md`) documents definitions, the figure set with
  captions, the results table and a candid limitations section — **generated**, not committed.

### 6.9 Outputs — all generated, nothing committed

Decision (2026-12-11): everything the runner produces stays **generated**, and none of it is
committed.

- `results/eval_*.{csv,json}`, `results/cgss_*.json`, `results/figures/*` and
  `results/cgss_report.md` are written by the runner and left out of git — `results/` is
  already ignored (`backend/.gitignore:40`).
- The user pulls figures and the report from `results/` when writing the paper.
- Only source is committed: `evals/cgss.py`, `evals/plots.py`, the `evaluate.py` changes,
  `tests/test_cgss.py`, the `evals/README.md` + `ADDITIONAL_CONTRIBUTIONS.md` updates,
  `requirements.txt`, and the design/plan docs.

## 7. What is decided vs left to the builder

**Decided (this doc):** dimensions, formulas, weights, regimes, CLI, figure set, module
layout, honesty rules, dependency, docs.

**Resolved from the builder check:** persist `raw_response` + `reference_answer` (§6.3 step 0);
`--regrade` reuses stored data and is quota-free, `--rejudge` is the opt-in re-judge (§6.3/§6.4);
false-abstention and out-of-scope rows are excluded from the CGGS mean (§6.2); `response_text`
and stem matching defined for CA (§6.2); CC is field-level with once-per-field counting (§6.2);
`fig7` is a multi-run figure (§6.5); the headline run is `--judge llm` (§6.5); `--judge none`
disables CGGS by default (§6.4); `results/` is already git-ignored (§6.9).

**Resolved with the human partner (2026-12-11):** the human-validation module is **skipped**
(§6.6); the 15-query dataset (collection 3) is the paper's evaluation set; all runner outputs
stay **generated and uncommitted** (§6.9).

**Left to the builder:** figure styling/colors/fonts; exact caption wording; the rubric
prompt text for the optional `--cgss-alignment-llm` mode; whether extra per-section plots are
worth adding; figure DPI/size trims.

## 8. Decisions confirmed by the human partner (2026-12-11)

1. **Validation depth → skip the module.** `validation.py`, the rating sheet and the
   correlation study are deferred; CGGS carries the "not yet validated" label (§6.6).
2. **Dataset → keep the current 15 queries** (12 in-scope, 3 out-of-scope) for collection 3.
3. **Artifacts → keep everything generated.** Nothing is committed under `docs/`; only source
   changes are committed (§6.9).
