# Shared Generation Cache (Cross-User) — Design

> Project: RAG-Based Educational Content Generator (`EDAI3`)
> Date: 2026-12-11
> Branch: `feature/shared-generation-cache`
> Builds on: the merged reusable-saved-content feature (`docs/superpowers/specs/2026-12-10-reusable-content-design.md`)

## Intent & why

Today we only reuse content a user explicitly **saved**. Content that was
generated but *not* saved is thrown away, so the next person asking a similar
question pays the model again. Because generation is grounded in the same
approved corpus and the prompt carries no user identity, the same question in
the same collection yields effectively the same content. We want a **shared,
cross-user cache**: generate once (by anyone), serve the identical result to
everyone afterwards.

## Goals

- Cache **every successful generation** (workspace and `/generate`), saved or not.
- Serve a **cache hit across users** — a student's generation can satisfy a
  teacher's (and vice versa) when collection + content type + difficulty match.
- Return cached content with a **"Cached"** badge and **no model call**.
- Provide a **Regenerate** escape (`force_new`) so a cached result is never a trap.
- Ephemeral: entries expire (TTL) and are disposable.

## Non-goals

- No Redis or any new service. A SQLite table is the home for the cache.
- No cross-collection reuse. No cross-content-type reuse (a student 7-section
  pack is a different shape from a teacher workspace quiz).
- No re-architecture of the evidence gate or repair loop.

## Anti-goals

- Trapping the user with no way to force a fresh generation (the previous
  review's Critical finding).
- Serving a *different* difficulty when a cached entry exists at the requested
  one (a cache is memoization — difficulty is part of the key).
- Leaking one user's private/generated content in a way that breaks the
  names-only catalog guarantees.

## Constraints

- Localhost, single FastAPI process, SQLite + ChromaDB, React (Vite) frontend.
- Reuse the local MiniLM embeddings (no API cost for matching).
- New table is created by `Base.metadata.create_all`; no column migration needed.

## Why not Redis

Redis fits a shared, TTL'd, high-throughput cache across many instances. This
is one process on localhost with a modest number of rows. Plain Redis also
cannot do *semantic* matching without Redis Stack's vector index. Adding a
daemon to duplicate what SQLite + local embeddings already do is the wrong
trade. Revisit Redis only if the backend later runs multiple replicas.

## Design

### Table `generation_cache`

| column | purpose |
|---|---|
| `id` | PK |
| `collection_id` | match key |
| `kind` | workspace kind (`quiz`, `lesson_plan`, …) or `"generate"` |
| `difficulty` | match key (memoization is per difficulty) |
| `num_questions`, `question_type` | match key when present |
| `signature_text` | normalized topic/prompt text |
| `signature_vec` | local MiniLM embedding (JSON list) |
| `content_json` | the generated payload |
| `created_by` | attribution only — **not** used for matching |
| `hits` | how many times served |
| `created_at`, `updated_at`, `expires_at` | lifecycle |

### Matching

Look up rows with the **same `collection_id`, `kind`, `difficulty`,
`num_questions`, `question_type`**, not expired, reached by the best cosine
similarity (`>= REUSE_THRESHOLD`) between the query embedding and
`signature_vec`. First match wins (candidates ordered `updated_at DESC`). On a
hit, increment `hits` and return the stored `content_json`. No model call.

### Precedence

1. **Shared cache** (cross-user) → `reused_source = "cache"`.
2. **Saved content** (the existing per-user match) → `reused_source = "workspace" | "note"`.
3. Otherwise generate, then **write the cache** (and the saved-content signature).

`force_new = true` skips 1 and 2 entirely.

### TTL

`CACHE_TTL_DAYS = 7`. `expires_at = now + TTL` on write. Lookups ignore expired
rows; expired rows for the collection are opportunistically deleted on write.

### Frontend

- A **"Cached"** badge when `reused_source === "cache"` (the existing **"Saved"**
  badge stays for saved matches).
- A **"Regenerate"** button whenever a result is reused (any source), sending
  `force_new: true` with the current form values. This is the escape the previous
  review found missing, and it replaces the fragile "harder version" as the only
  way out (that button stays as a convenience).

### Folded-in review fixes

From the review of the merged feature: key `WorkspaceEditor` on source+id (stale
content bug I1); order reuse candidates by `updated_at DESC` (I2); guard
non-dict `meta_json`/`params_json`; pass `retrieved_chunks` through on reused
`/generate`; `disabled={loading}` on the escalate button; DB-backed tests for the
review-focus guarantees (I4).

## Files

- Create `backend/app/services/cache.py` — `get_cached`, `store_cache`, `purge_expired`, `CACHE_TTL_DAYS`.
- Modify `backend/app/models.py` — `GenerationCache`.
- Modify `backend/app/routers/workspace.py` — cache check + write; ordering; guards.
- Modify `backend/app/routers/generation.py` — cache check + write; guards; pass-through.
- Modify `backend/app/schemas.py` — nothing new required (`reused_source` already carries `"cache"`).
- Modify frontend `TeacherWorkspace.jsx`, `GenerateView.jsx`, `WorkspaceEditor.jsx` — Cached badge, Regenerate button, key fix.
- Tests `backend/tests/test_cache.py`, `backend/tests/test_reuse_finders.py`.

## Decisions left to the builder

- Badge copy and whether "Regenerate" is ghost or primary.
- TTL value (7 days assumed).
- Whether a saved-content hit should ever outrank a cache hit (design says cache
  first, because it is the cross-user cost lever).
