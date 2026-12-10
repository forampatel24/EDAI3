# Reusable Saved Content (Reuse Cache + Difficulty Escalation) — Design

> Project: RAG-Based Educational Content Generator (`EDAI3`)
> Date: 2026-12-10
> Status: approved by partner; building on branch `feature/reusable-content`

## Intent & why

Today every generation calls the LLM, even when the exact same (or a
near-identical) request was already generated and saved. A teacher who
saves a quiz and later types a similar prompt pays for the model again
and ends up with two near-duplicate items. We want to **reuse saved
content when the request is equivalent**, show it as a saved item, and
let the user **ask for a harder version on demand** (only then spending
credits).

## Goals

- When a generation request is similar to content the user already saved,
  return the saved content **without calling the LLM** (zero credits).
- Surface that clearly in the UI: a **"Saved"** indicator at the top.
- Offer a **"Generate harder version"** button that regenerates one
  difficulty step up (`easy → medium → hard`), and saves it.
- Cover both generation surfaces: teacher **Workspace** and the shared
  **Generate** page (student + teacher).
- Treat saved **Notes** and saved **Workspace items** as reusable sources.

## Non-goals

- No Redis or any new external service.
- No new embeddings/API cost — reuse the existing local MiniLM model.
- No cross-user reuse: a user only reuses **their own** saved content.
- No re-architecture of the generation pipeline, evidence gate, or repair
  loop — reuse runs in front of them and is simply skipped when disabled.

## Anti-goals (would make this a failure)

- Silently returning saved content when the user clearly asked for
  something materially different (different collection or kind).
- Making the escalation path free — a harder version must be a real,
  grounded generation.
- Trapping the user: there must always be an explicit way to force a
  fresh generation.

## Constraints

- Localhost, single FastAPI process, SQLite + ChromaDB, React (Vite) frontend.
- Must work with no LLM key present (mock fallback) — reuse is orthogonal.
- Existing patterns: `run_light_migrations()` for schema adds; pure-function
  services in `app/services/`; role guards via `require_role`.

## Approaches considered

1. **Exact-key cache** — hash normalized params, look up identical saved
   item. Cheap and deterministic but misses reworded prompts (the real
   case).
2. **Semantic reuse (chosen)** — embed a normalized *signature* with the
   local MiniLM model already used for retrieval (free), compare by cosine
   similarity against the user's saved items, reuse above a threshold.
   Catches reworded prompts; costs nothing.
3. **Always-regenerate variation** — force a fresh, different output. This
   still spends credits, so it is the *complement* (the escalation button),
   not the solution.

**Chosen: 2**, with exact text as a fast pre-check inside it, and 3 as the
explicit "Generate harder version" action. No Redis: the "cache" is durable
saved content, which belongs in SQLite next to the items themselves.

## Design

### Signature & matching

Each saved item stores a small fingerprint:

- `signature_text` — normalized text: for workspace items
  `"{kind} {topic} {subject} {objectives} {custom_instructions}"`; for
  notes the note's `meta.prompt` (or `title`).
- `signature_vec` — JSON list of 384 floats: the local MiniLM embedding of
  `signature_text`.
- difficulty is taken from `params_json.difficulty` (workspace) or
  `meta.difficulty` (notes) — it is **not** part of the match key, because
  it is the escalation axis.

**Match rule:** among the current user's saved content with the **same
`collection_id`** and the **same `kind`**, pick the candidate with the
highest cosine similarity to the query's embedded signature. If the best
score `>= REUSE_THRESHOLD` (0.86) and `force_new` is not set → reuse.

### Backend behaviour

- `POST /workspace/generate` (teacher):
  1. `force_new` set? → generate as today.
  2. Else compute query signature, find a match over the teacher's
     Workspace items + Notes in that collection & kind.
  3. Hit → return the saved content as a `WorkspaceItemOut` with
     `reused=true`, `reused_source` (`workspace`|`note`), `reused_id`,
     `match_score`, `saved_difficulty`; no LLM call, no new row.
     - source `workspace`: `id` = that item's id (edit/save/publish work).
     - source `note`: `id = null` (view + escalate only).
  4. Miss → generate, save, and store the signature on the new item.
- `POST /generate` (both roles): same reuse check over the user's **Notes**
  with `source_type='generate'` in that collection, returning the note's
  stored content as a `GenerateResponse` with the same reuse fields; on
  miss, generate and (if the user saves a note) the note carries a
  signature.

### Difficulty escalation

`next_difficulty`: `easy→medium`, `medium→hard`, `hard→None`. The UI shows
the button only when `saved_difficulty` has a next level. Clicking it calls
the same endpoint with `force_new=true` and `difficulty=<next>`.

### Frontend

- **Workspace**: a "Saved" pill at the top of the result; a
  "Generate harder version →" button when applicable. When reused from a
  note (`id == null`), hide Save Edits / Mark Ready (nothing to persist),
  keep the escalate action.
- **GenerateView** (student + teacher): a "Saved" pill and the same
  escalate button.
- Escalation always sends `force_new: true`, so a harder version is always
  a genuine generation.

### Files

- Create `backend/app/services/reuse.py` — pure matching + thin embed wrapper.
- Modify `backend/app/models.py` — add `signature_text`/`signature_vec` to
  `WorkspaceItem` and `Note`.
- Modify `backend/app/database.py` — light migrations for those columns.
- Modify `backend/app/schemas.py` — `force_new` on requests; reuse fields
  on responses.
- Modify `backend/app/routers/workspace.py` — reuse check + signature store.
- Modify `backend/app/routers/generation.py` — reuse check for `/generate`.
- Modify `backend/app/routers/notes.py` — store signature on create.
- Modify `frontend/src/components/TeacherWorkspace.jsx`,
  `frontend/src/components/GenerateView.jsx`,
  `frontend/src/components/WorkspaceEditor.jsx` — Saved indicator + escalate
  button.
- Tests: `backend/tests/test_reuse.py` (pure functions, no DB/model).

## Decisions left to the builder

- Exact wording of the Saved pill / button copy.
- Whether to also show the escalate button on reused notes of `hard`
  difficulty (design says: no — nothing harder to escalate to).
- Threshold value, if live testing shows 0.86 too loose/tight.
