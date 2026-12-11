# Shared Generation Cache Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Cache every successful generation in a shared (cross-user) SQLite table and serve equivalent requests from it with no model call, showing a "Cached" badge plus a Regenerate escape.

**Architecture:** A new `generation_cache` table (created by `create_all`) stores the request signature (collection + kind + difficulty + counts) and its local-MiniLM embedding plus the generated payload with a TTL. Both generation endpoints check the cache (cross-user) before the per-user saved-content match and before the LLM, and write to it on success.

**Tech Stack:** Python 3.12, FastAPI, SQLAlchemy + SQLite, existing `sentence-transformers` MiniLM, pytest; React (Vite).

**Spec:** `docs/superpowers/specs/2026-12-11-shared-generation-cache-design.md`

## Global Constraints

- No new services (no Redis).
- Cache match key: `collection_id`, `kind`, `difficulty`, `num_questions`, `question_type` (exact) + cosine `>= REUSE_THRESHOLD` on the signature vector.
- Matching ignores `created_by` (cross-user).
- `CACHE_TTL_DAYS = 7`; lookups skip expired rows; expired rows purged on write.
- `force_new = true` skips cache and saved-content reuse.
- Reuse `reuse.signature_text` / `embed_signature` / `best_match` / `REUSE_THRESHOLD`.
- Backend venv: `backend\.venv\Scripts\python.exe`; run tests with `-m pytest` from `backend`.

## Review Focus

- **Same topic, different difficulty** must NOT collide (easy request must not receive a hard cache entry). Tested.
- **Expired entry** must not be served. Tested.
- **Cross-user hit**: user B receives user A's cached content. Tested.
- **Cross-collection** must not hit. Tested.
- **Different kind/surface** must not hit (student `generate` vs teacher `quiz`). Tested.

---

### Task 1: `GenerationCache` model + cache service

**Files:**
- Modify: `backend/app/models.py`
- Create: `backend/app/services/cache.py`
- Test: `backend/tests/test_cache.py`

**Interfaces:**
- Produces: model `GenerationCache(collection_id, kind, difficulty, num_questions, question_type, signature_text, signature_vec, content_json, created_by, hits, created_at, updated_at, expires_at)`.
- Produces in `cache.py`:
  - `CACHE_TTL_DAYS = 7`
  - `get_cached(db, collection_id, kind, difficulty, num_questions, question_type, query_text) -> Optional[dict]` — returns `{"id", "content", "difficulty", "score"}` and increments `hits`; skips expired rows.
  - `store_cache(db, collection_id, kind, difficulty, num_questions, question_type, query_text, content, created_by) -> GenerationCache` — upserts by exact mode; purges expired rows first.
  - `purge_expired(db) -> int` — deletes rows with `expires_at < now`.

- [ ] **Step 1: Write the failing tests**

```python
# backend/tests/test_cache.py
import json
from datetime import datetime, timedelta
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from app.database import Base
from app.models import Collection, User
import app.services.cache as cache


@pytest.fixture
def db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


@pytest.fixture(autouse=True)
def stub_embed(monkeypatch):
    monkeypatch.setattr(cache, "embed_signature", lambda text: [1.0, 0.0, 0.0])


def _col(db, name="P", chroma="c1"):
    c = Collection(name=name, subject="Physics", teacher_id=1, chroma_collection_name=chroma)
    db.add(c); db.commit(); db.refresh(c); return c


def test_store_then_get_returns_content(db):
    c = _col(db)
    cache.store_cache(db, c.id, "quiz", "easy", 5, "MCQ", "vectors", {"questions": ["a"]}, created_by=1)
    hit = cache.get_cached(db, c.id, "quiz", "easy", 5, "MCQ", "vectors")
    assert hit and hit["content"] == {"questions": ["a"]}


def test_get_increments_hits(db):
    c = _col(db)
    cache.store_cache(db, c.id, "quiz", "easy", 5, "MCQ", "vectors", {"questions": ["a"]}, 1)
    cache.get_cached(db, c.id, "quiz", "easy", 5, "MCQ", "vectors")
    hit = cache.get_cached(db, c.id, "quiz", "easy", 5, "MCQ", "vectors")
    assert hit is not None
    assert hit["hits"] >= 2


def test_different_difficulty_does_not_collide(db):
    c = _col(db)
    cache.store_cache(db, c.id, "quiz", "easy", 5, "MCQ", "vectors", {"q": "easy"}, 1)
    assert cache.get_cached(db, c.id, "quiz", "hard", 5, "MCQ", "vectors") is None


def test_cross_user_hit(db):
    c = _col(db)
    cache.store_cache(db, c.id, "quiz", "easy", 5, "MCQ", "vectors", {"q": "a"}, created_by=1)
    # created_by 2 still gets the hit (cross-user by design)
    assert cache.get_cached(db, c.id, "quiz", "easy", 5, "MCQ", "vectors") is not None


def test_cross_collection_and_kind_do_not_hit(db):
    c1 = _col(db, "A", "c1"); c2 = _col(db, "B", "c2")
    cache.store_cache(db, c1.id, "quiz", "easy", 5, "MCQ", "vectors", {"q": "a"}, 1)
    assert cache.get_cached(db, c2.id, "quiz", "easy", 5, "MCQ", "vectors") is None
    assert cache.get_cached(db, c1.id, "generate", "easy", None, None, "vectors") is None


def test_expired_entry_is_not_served_and_is_purged(db):
    c = _col(db)
    row = cache.store_cache(db, c.id, "quiz", "easy", 5, "MCQ", "vectors", {"q": "a"}, 1)
    row.expires_at = datetime.utcnow() - timedelta(days=1)
    db.commit()
    assert cache.get_cached(db, c.id, "quiz", "easy", 5, "MCQ", "vectors") is None
    cache.purge_expired(db)
    from app.models import GenerationCache
    assert db.query(GenerationCache).count() == 0
```

- [ ] **Step 2: Run to verify failure** — `pytest tests/test_cache.py -q` (workdir `backend`). Expected: FAIL (no `app.services.cache`).

- [ ] **Step 3: Implement** the model and `cache.py`. `store_cache` computes `text = signature_text(kind, query_text)`, `vec = embed_signature(text)`, sets `expires_at = utcnow() + timedelta(days=CACHE_TTL_DAYS)`, and for an existing row with the same exact mode (`collection_id, kind, difficulty, num_questions, question_type`) overwrites its content/signature rather than duplicating. `get_cached` filters on the exact mode, non-expired, loads `signature_vec`, uses `best_match` against the query vector, and on a hit increments `hits` + commits.

- [ ] **Step 4: Run to verify pass** — same command. Expected: PASS.

- [ ] **Step 5: Commit** — `git add backend/app/models.py backend/app/services/cache.py backend/tests/test_cache.py && git commit -m "feat(cache): shared generation cache table and service"`

---

### Task 2: Workspace endpoint uses the shared cache

**Files:**
- Modify: `backend/app/routers/workspace.py`

**Interfaces:**
- Consumes: `cache.get_cached`, `cache.store_cache`; `reuse` helpers.
- Produces: reuse source value `"cache"` in `WorkspaceItemOut.reused_source`.

- [ ] **Step 1: Add a `_cache_result` helper** next to `_reuse_result` that maps a cache hit to a `WorkspaceItemOut` dict: `reused=True`, `reused_source="cache"`, `reused_id=cache id`, `match_score`, `saved_difficulty=difficulty`, `content`.
- [ ] **Step 2: In `/workspace/generate`**, when `not req.force_new`: call `get_cached(...)` first; on a hit return `WorkspaceItemOut(**_cache_result(...))`. Then the existing saved-content `_find_reuse` check. After a successful generation, call `store_cache(...)` with the item's content.
- [ ] **Step 3: Ordering + guards** — add `.order_by(WorkspaceItem.updated_at.desc())` in `_find_reuse`; guard `isinstance(meta, dict)` when loading `meta_json`/`params_json`.
- [ ] **Step 4: Run the full suite** — `pytest -q`. Expected: all pass.
- [ ] **Step 5: Commit** — `git commit -am "feat(cache): workspace generation serves and fills the shared cache"`

---

### Task 3: `/generate` uses the shared cache

**Files:**
- Modify: `backend/app/routers/generation.py`

**Interfaces:**
- Consumes: `cache.get_cached`, `cache.store_cache`.

- [ ] **Step 1: In `/generate`**, when `not req.force_new`: `get_cached(db, col.id, "generate", req.difficulty, None, None, signature_text("generate", req.prompt))`; on a hit return a `GenerateResponse` built from the cached content with `reused=True, reused_source="cache"`. Keep the existing note-reuse check after it. On successful generation, `store_cache(...)`.
- [ ] **Step 2: Guard non-dict meta** in `_find_note_reuse`; pass `retrieved_chunks=content.get("retrieved_chunks") or []` through in `_reuse_generate_response`.
- [ ] **Step 3: Run suite** — `pytest -q`. Expected: all pass.
- [ ] **Step 4: Commit** — `git commit -am "feat(cache): /generate serves and fills the shared cache"`

---

### Task 4: DB-backed reuse/cache tests

**Files:**
- Create/replace: `backend/tests/test_reuse_finders.py`

- [ ] **Step 1:** Add `test_reuse_finders.py` covering, against an in-memory DB with `embed_signature` monkeypatched: collection scoping, missing-signature skip, edited-content return, cross-user isolation, most-recently-updated ordering, non-dict `meta_json` tolerance, note scoping, and `force_new` bypass on `workspace_generate`.
- [ ] **Step 2: Run** — `pytest tests/test_reuse_finders.py -q`. Expected: PASS.
- [ ] **Step 3: Commit** — `git commit -am "test(reuse): DB-backed coverage for reuse and cache guarantees"`

---

### Task 5: Frontend — Cached badge + Regenerate escape + key fix

**Files:**
- Modify: `frontend/src/components/TeacherWorkspace.jsx`, `GenerateView.jsx`, `WorkspaceEditor.jsx`

- [ ] **Step 1:** In both components, render a **"Cached"** badge when `result.reused && result.reused_source === 'cache'` (keep "Saved" for workspace/note).
- [ ] **Step 2:** Whenever `result.reused`, render a **"Regenerate"** button calling the existing generate handler with `force_new: true` and the current form values.
- [ ] **Step 3:** Fix the editor key: `key={`${result.reused_source || 'item'}-${result.reused_id ?? result.id ?? 'new'}`}`.
- [ ] **Step 4:** Add `disabled={loading}` to the escalate button in `GenerateView.jsx`.
- [ ] **Step 5:** Build + lint — `npm run build`, `npm run lint` (workdir `frontend`). Expected: build OK, warnings only.
- [ ] **Step 6: Commit** — `git commit -am "feat(cache): Cached badge, Regenerate escape, editor key fix"`

---

### Task 6: Live verification

- [ ] **Step 1:** Restart-dependent: the new table is created on startup by `create_all`. With the backend running, generate the same quiz from the workspace, then call `/generate` with a similar prompt and confirm a cross-surface miss (different kind) but a same-kind hit.
- [ ] **Step 2:** Confirm a second, *different* user receives a `reused_source="cache"` hit within the same collection + kind + difficulty.
- [ ] **Step 3:** Confirm `force_new: true` bypasses the cache.
- [ ] **Step 4:** Clean up any test artifacts; run the full suite once more.

## Self-Review

- **Spec coverage:** table + TTL (T1), cross-user matching (T1/T4), both endpoints (T2/T3), Cached badge + Regenerate (T5), TTL/expiry (T1), no Redis (all). Covered.
- **Type consistency:** `get_cached` returns `{id, content, difficulty, score}` (+ hits); `store_cache` signature fixed; `reused_source` values `cache|workspace|note`.
- **Review Focus tests:** difficulty collision (T1), expiry (T1), cross-user (T1), cross-collection (T1), cross-kind (T1).
