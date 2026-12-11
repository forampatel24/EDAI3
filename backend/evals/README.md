# RAG evaluation runner

A terminal-first evaluator for the curriculum-grounded RAG backend. It talks to
the **already running** FastAPI server over HTTP, so it measures the real
pipeline (`retrieve_with_repair` → `generate_content` → validators) and cannot
change application behaviour.

## Run

From `backend/`, with the backend already running on port 8000:

```powershell
# full run, LLM judge with embedding fallback (default)
.\.venv\Scripts\python.exe evaluate.py

# paced run for a free tier with a low tokens-per-minute limit
.\.venv\Scripts\python.exe evaluate.py --sleep 60 --judge-sleep 60

# faster local-only run, no LLM judge calls
.\.venv\Scripts\python.exe evaluate.py --judge embedding

# smoke test: first 5 queries, plain table
.\.venv\Scripts\python.exe evaluate.py --limit 5 --no-color
```

Useful flags:

| Flag | Default | Meaning |
|---|---|---|
| `--base-url` | `http://localhost:8000` | Backend URL. |
| `--email` / `--password` | `student@demo.com` / `student123` | Login used to obtain a JWT. |
| `--dataset` | `evals/dataset.json` | Evaluation dataset. |
| `--collection` | from dataset meta | Override the Chroma/SQL collection id. |
| `--judge` | `llm` | `llm`, `embedding`, or `none`. |
| `--limit` | all | Run only the first N queries. |
| `--difficulty` | `medium` | Passed to `/generate`. |
| `--retries` | `3` | Retries for transient HTTP errors and backend mock responses. |
| `--sleep` | `3.0` | Seconds between generation queries. |
| `--judge-sleep` | `1.0` | Seconds between judged rows. |
| `--out-dir` | `results/` | Where CSV and JSON are written. |
| `--cgss` / `--no-cgss` | on (`--judge none` turns it off) | Compute the Curriculum-Grounded Generation Score. |
| `--cgss-weights` | `0.35,0.25,0.20,0.20` | ES,CA,CC,SC weights (comma-separated). |
| `--cgss-alignment-llm` | off | Use the LLM alignment rubric for Curriculum Alignment (opt-in; uses quota). |
| `--figures` | off | Render CGGS figures after the run. |
| `--figures-dir` | `results/figures` | Where CGGS figures are written. |
| `--regrade` | — | Recompute CGGS + summary from a saved run (no backend/LLM calls); add `--figures` to render figures. |
| `--rejudge [llm\|embedding]` | (off) | With `--regrade`, re-run the judge (default `llm`) instead of reusing stored verdicts (not quota-free). |

Environment variables `EVAL_BASE_URL`, `EVAL_EMAIL`, `EVAL_PASSWORD` are also
honoured.

## Metrics

All metrics are computed from the live `POST /generate` response.

| Metric | Definition |
|---|---|
| **Precision@5** | Relevant retrieved pages ÷ unique pages returned (at most 5). `n/a` without gold labels. |
| **Recall@5** | Relevant retrieved pages ÷ all gold pages. |
| **Hit@5** | 1 if at least one gold page was retrieved, else 0. |
| **Hallucination rate** | Unsupported claims ÷ total claims. |
| **Groundedness** | Supported claims ÷ total claims (complement of hallucination). |
| **Answer correctness** | LLM rubric over the explanation and descriptive answers: 1.0 correct, 0.5 partial, 0.0 wrong. |
| **MCQ accuracy** | LLM checks whether each generated MCQ's marked answer is supported by the retrieved chunks. |
| **Latency** | Wall-clock time around the HTTP `/generate` call, including any retries; mean / p50 / p95. |
| **CGGS** | Curriculum-Grounded Generation Score — see the CGGS section below. |

`precision@5` deliberately divides by the number of unique pages actually
returned rather than by a fixed 5, because chunks are page-scoped and a page can
appear more than once. This is documented so the number is not mistaken for a
standard IR precision.

Claims are extracted at sentence level from `explanation`, `key_concepts`,
`worked_examples`, `revision_notes` and the descriptive answers. MCQ questions
are excluded because they are questions, not claims.

## CGGS — Curriculum-Grounded Generation Score

CGGS rates how well a generation satisfies *curriculum-grounded* generation,
not fluency. It is reported **per generation** and aggregated, and it is a
**judge-based proxy — not yet validated against teacher judgments.**

Four dimensions in `[0,1]`, combined with default weights (configurable):
`CGGS = 0.35·ES + 0.25·CA + 0.20·CC + 0.20·SC`, renormalized over the
dimensions that are actually defined for a row.

| Dim | Name | Definition |
|---|---|---|
| ES | Evidence Support | supported claims ÷ total claims (the grounding judge's `groundedness`). |
| CA | Curriculum Alignment | `0.5·term_coverage + 0.5·MiniLM(query, response_text) − 0.25·scope_warning`. |
| CC | Citation Coverage | valid-citation rate × share of factual fields carrying an inline `[Source:]`. |
| SC | Scope Compliance | out-of-scope must abstain (1.0/0.0); in-scope 1.0 clean, 0.5 on a scope warning, 0.0 false abstention. |

Only **in-scope, non-abstained, non-mock** rows get a CGGS; out-of-scope and
false-abstention rows are reported on the scope/abstention axis and excluded
from the CGGS mean. The formula here is exactly what `evals/cgss.py` computes.

Outputs: `results/cgss_<timestamp>.json` (per-row breakdown + summary),
`results/cgss_report.md` (definitions, dimensions, figures, limitations), and
(with `--figures`) `results/figures/fig1…fig7` as PNG (300 dpi) + SVG plus
`figures.json`. Recompute any of it from a saved run with
`--regrade results/eval_<timestamp>.json` — no backend or LLM calls.

## Judge

- `llm` (default): one batched call per response asking a strict judge to mark
  each claim supported/unsupported using **only** the retrieved chunks. If the
  call fails, the row automatically falls back to the embedding judge and is
  labelled `[fallback]`.
- `embedding`: local MiniLM cosine similarity between each claim and its best
  chunk (threshold 0.60). This is a **proxy**, not entailment, and is labelled
  as such in the report.
- `none`: skip generation metrics; still computes retrieval, latency and
  abstention.

The judge model is the same provider configured in `backend/.env`
(`LLM_PROVIDER`, default `groq`). No extra API key is needed.

### Two-phase run

The runner generates **all** answers first, then judges them:

1. **Generate** — calls `/generate` for each query, records retrieval, latency,
   abstention and the raw response.
2. **Judge** — scores groundedness, correctness and MCQs from the stored
   responses.

This matters on free tiers: if judging happened inline, judge calls could
consume the token budget and make the *next* generation fall back to mock.
Separating the phases keeps generation stable. If the provider is still rate
limited, the runner backs off (`5s`, `10s`, `20s`, capped at `30s`) and retries.

### Free-tier rate limits

The default Groq model (`openai/gpt-oss-20b`) has an observed **8,000
tokens/minute** limit and a 200,000 tokens/day cap. A single 7-section
generation is roughly 3,000–5,000 tokens, so back-to-back queries exceed the
per-minute budget and the backend returns its mock response. Recommended:

```powershell
.\.venv\Scripts\python.exe evaluate.py --judge llm --sleep 60 --judge-sleep 60
```

If the daily cap is exhausted, wait for it to reset or use
`--judge embedding` for a full run with no judge API calls. The report always
labels which judge produced each row, so a fallback is never hidden.

## Dataset

`evals/dataset.json` holds the queries. Each item:

```json
{
  "id": "vectors-dot",
  "query": "What does the dot product measure and how is it computed?",
  "expect": "in_scope",
  "gold_pages": [["Unit 1- vectors.pdf", 49], ["Unit 1- vectors.pdf", 38]],
  "reference_answer": "..."
}
```

- `gold_pages` are `[source_filename, page]` pairs matching the `source` and
  `page` metadata stored in Chroma. Gold pages were read from the PDFs, **not**
  taken from retrieval output.
- `expect` is `in_scope` or `out_of_scope`. For `out_of_scope`, the correct
  behaviour is to abstain; `gold_pages` and `reference_answer` are empty.
- If `gold_pages` is empty on an in-scope item, retrieval metrics show `n/a`
  rather than a fake number.
- If `reference_answer` is empty, correctness shows `n/a`.

To add queries, append to the JSON. To label a new collection, copy the file and
change `meta.collection_id`, `meta.collection_name`, and the source filenames.

## Output

- A per-query table (rich if installed, plain text otherwise).
- A summary block with mean/median/min/max for each metric, latency p50/p95,
  abstention confusion, evidence-score distribution, citation issues and judge
  errors.
- `results/eval_<timestamp>.csv` — one row per query.
- `results/eval_<timestamp>.json` — full payload including every judge verdict,
  each row's `raw_response` (the `/generate` JSON) and the reference answer.
  Recompute CGGS and re-render figures from it with `--regrade` without
  spending generation tokens; `--rejudge` re-runs the LLM judge instead of
  reusing the stored verdicts.

## Honesty notes

- **No cost metric.** The project runs on free models, so cost per query is
  out of scope.
- **Mock mode is detected** (`warning` contains "Mock response") and excluded
  from generation metrics. Because the free provider occasionally returns JSON
  the backend cannot parse, `--retries` retries mock responses; the `attempts`
  column records how many calls were needed, and a mock that survives all
  retries is still reported as a mock rather than hidden.
- **Abstention is scored correctly**: out-of-scope + abstained = correct;
  in-scope + abstained = false abstention and correctness 0.
- **The judge method is printed and saved** with every row.
- **Structural checks** (7 sections present, MCQ answer-letter sanity) are
  reported as diagnostics, not as quality metrics.
