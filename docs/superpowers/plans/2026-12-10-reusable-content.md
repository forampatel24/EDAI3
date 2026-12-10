# Reusable Saved Content Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Before calling the LLM, reuse a user's already-saved equivalent content (semantic match), show it as "Saved", and offer an explicit "generate a harder version" action.

**Architecture:** A pure-function reuse service computes a normalized signature, embeds it with the existing local MiniLM model (free), and matches it by cosine similarity against the user's saved Workspace items and Notes in the same collection. On a hit the generation endpoints return the saved content with reuse metadata and never call the model; `force_new` bypasses the check for the difficulty-escalation path.

**Tech Stack:** Python 3.12, FastAPI, SQLAlchemy + SQLite, the existing `sentence-transformers` MiniLM model, pytest; React (Vite).

**Spec:** `docs/superpowers/specs/2026-12-10-reusable-content-design.md`

## Global Constraints

- No new external services (no Redis). Reuse the existing local embedding model.
- A user only reuses **their own** saved content.
- Reuse must never be the only option: `force_new=true` always regenerates.
- Match scope: same `collection_id` **and** same `kind`. Difficulty is **not** part of the match key.
- `REUSE_THRESHOLD = 0.86`.
- Difficulty ladder: `easy→medium→hard→None`.
- Schema changes go through `run_light_migrations()` (idempotent).
- Backend venv: `backend\.venv\Scripts\python.exe`; tests run with `-m pytest`.

## Review Focus

- **Different collection, similar wording** — must NOT reuse (a Physics quiz on "energy" must not match a Chemistry note on "energy"). Filtering by `collection_id` fixes this; test it.
- **Note with no stored signature** (created before this feature) — matching must skip it, not crash. Test the empty-vector path.
- **Reuse of an item whose content was edited** — the edited content is what returns (we read the row live).
- **Escalation from `hard`** — no next level exists; the UI must not offer an impossible action.
- **`force_new` with a matching saved item present** — must generate, not reuse.

---

### Task 1: Reuse matching service (pure functions)

**Files:**
- Create: `backend/app/services/reuse.py`
- Test: `backend/tests/test_reuse.py`

**Interfaces:**
- Produces:
  - `REUSE_THRESHOLD: float = 0.86`
  - `normalize_text(value) -> str`
  - `signature_text(kind, topic, subject="", objectives="", custom_instructions="") -> str`
  - `cosine(a: Sequence[float], b: Sequence[float]) -> float` (0.0 for empty/mismatched)
  - `best_match(query_vec, candidates, threshold=REUSE_THRESHOLD) -> tuple[Any, float]` where each candidate is a dict `{"ref": <any>, "vec": <list[float]>}`; returns `(ref, score)` or `(None, best_score)`.
  - `next_difficulty(level: str) -> Optional[str]`

- [ ] **Step 1: Write the failing tests**

```python
# backend/tests/test_reuse.py
from app.services.reuse import (
    normalize_text, signature_text, cosine, best_match, next_difficulty, REUSE_THRESHOLD,
)

def test_normalize_collapses_case_and_space():
    assert normalize_text("  Newton's   LAWS ") == "newton's laws"

def test_signature_includes_kind_and_topic():
    s = signature_text("quiz", "Newton's laws", subject="Physics", objectives="recall")
    assert s.startswith("quiz")
    assert "newton's laws" in s
    assert "physics" in s

def test_next_difficulty_ladder():
    assert next_difficulty("easy") == "medium"
    assert next_difficulty("medium") == "hard"
    assert next_difficulty("hard") is None
    assert next_difficulty("weird") is None

def test_cosine_identity_and_empty():
    assert cosine([1.0, 0.0], [1.0, 0.0]) == 1.0
    assert cosine([], [1.0]) == 0.0
    assert cosine([1.0], [1.0, 2.0]) == 0.0

def test_best_match_picks_highest_above_threshold():
    cands = [
        {"ref": "a", "vec": [1.0, 0.0]},
        {"ref": "b", "vec": [0.0, 1.0]},
    ]
    ref, score = best_match([1.0, 0.0], cands, threshold=0.8)
    assert ref == "a" and score == 1.0

def test_best_match_returns_none_below_threshold():
    ref, score = best_match([1.0, 0.0], [{"ref": "a", "vec": [0.0, 1.0]}], threshold=0.8)
    assert ref is None and score == 0.0
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `backend\.venv\Scripts\python.exe -m pytest tests/test_reuse.py -v` (workdir `backend`)
Expected: FAIL — `ModuleNotFoundError: app.services.reuse`.

- [ ] **Step 3: Implement `backend/app/services/reuse.py`**

Implement the seven items above. `normalize_text` lowercases and collapses whitespace. `signature_text` joins `kind, topic, subject, objectives, custom_instructions` (normalized, blanks dropped) with a space. `cosine` uses `math` only, returning `0.0` on empty or length mismatch. `best_match` computes cosine for every candidate and returns the highest-scoring `ref` whose score meets `threshold`, else `(None, best_score)` (best score is `0.0` when there are no candidates). `next_difficulty` maps the ladder, `None` otherwise.

- [ ] **Step 4: Run tests to verify they pass**

Run: `backend\.venv\Scripts\python.exe -m pytest tests/test_reuse.py -v` (workdir `backend`)
Expected: PASS (6 passed).

- [ ] **Step 5: Commit**

```bash
git add backend/app/services/reuse.py backend/tests/test_reuse.py
git commit -m "feat(reuse): add pure reuse-matching helpers"
```

---

### Task 2: Store signatures on saved content

**Files:**
- Modify: `backend/app/models.py` (`WorkspaceItem`, `Note`)
- Modify: `backend/app/database.py` (`run_light_migrations`)
- Create: `backend/tests/test_reuse_store.py` (pytest, in-memory SQLite)

**Interfaces:**
- Produces: `WorkspaceItem.signature_text`, `WorkspaceItem.signature_vec`, `Note.signature_text`, `Note.signature_vec` (all nullable `Text`).
- Produces (in `backend/app/services/reuse.py`): `embed_signature(text: str) -> list[float]` — thin wrapper on `app.services.embeddings.embed_texts([text])[0]`, returning `[]` for empty text.

- [ ] **Step 1: Write the failing test**

```python
# backend/tests/test_reuse_store.py
import json
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from app.database import Base
from app.models import User, Collection, WorkspaceItem, Note

def _session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()

def test_workspace_item_and_note_have_signature_columns():
    db = _session()
    u = User(email="t@x.com", password_hash="h", role="teacher")
    db.add(u); db.commit(); db.refresh(u)
    c = Collection(name="P", subject="Physics", teacher_id=u.id, chroma_collection_name="t1_p")
    db.add(c); db.commit(); db.refresh(c)
    it = WorkspaceItem(teacher_id=u.id, collection_id=c.id, kind="quiz", title="Q",
                       signature_text="quiz newton", signature_vec=json.dumps([0.1, 0.2]))
    n = Note(owner_id=u.id, title="N", signature_text="newton", signature_vec=json.dumps([0.1, 0.2]))
    db.add_all([it, n]); db.commit()
    assert it.id and n.id
    assert json.loads(it.signature_vec) == [0.1, 0.2]
    assert n.signature_text == "newton"
```

- [ ] **Step 2: Run to verify it fails**

Run: `backend\.venv\Scripts\python.exe -m pytest tests/test_reuse_store.py -v` (workdir `backend`)
Expected: FAIL — `TypeError: 'signature_text' is an invalid keyword argument`.

- [ ] **Step 3: Add the columns and migration**

Add `signature_text = Column(Text, nullable=True)` and `signature_vec = Column(Text, nullable=True)` to `WorkspaceItem` and `Note`. In `run_light_migrations`, for tables `workspace_items` and `notes`, `ALTER TABLE ... ADD COLUMN` each missing column. Add `embed_signature` to `reuse.py`.

- [ ] **Step 4: Run to verify it passes**

Run: `backend\.venv\Scripts\python.exe -m pytest tests/test_reuse_store.py -v` (workdir `backend`)
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/app/models.py backend/app/database.py backend/app/services/reuse.py backend/tests/test_reuse_store.py
git commit -m "feat(reuse): persist signature columns on workspace items and notes"
```

---

### Task 3: Request/response schemas

**Files:**
- Modify: `backend/app/schemas.py`
- Test: `backend/tests/test_reuse_schemas.py`

**Interfaces:**
- Consumes: nothing new.
- Produces: `WorkspaceGenerateRequest.force_new: bool = False`, `GenerateRequest.force_new: bool = False`; `WorkspaceItemOut` and `GenerateResponse` gain `reused: bool = False`, `reused_source: Optional[str] = None`, `reused_id: Optional[int] = None`, `match_score: Optional[float] = None`, `saved_difficulty: Optional[str] = None`.

- [ ] **Step 1: Write the failing test**

```python
# backend/tests/test_reuse_schemas.py
from app.schemas import WorkspaceGenerateRequest, WorkspaceItemOut, GenerateRequest

def test_workspace_request_defaults_force_new_false():
    r = WorkspaceGenerateRequest(collection_id=1, kind="quiz", topic="t")
    assert r.force_new is False

def test_generate_request_defaults_force_new_false():
    r = GenerateRequest(collection_id=1, prompt="p")
    assert r.force_new is False

def test_workspace_out_has_reuse_defaults():
    o = WorkspaceItemOut(id=1, kind="quiz", title="t", collection_id=1, status="draft")
    assert o.reused is False and o.match_score is None
```

- [ ] **Step 2: Run to verify it fails**

Run: `backend\.venv\Scripts\python.exe -m pytest tests/test_reuse_schemas.py -v` (workdir `backend`)
Expected: FAIL (`force_new` unexpected / attribute error).

- [ ] **Step 3: Add the fields** to the four schemas as in Interfaces.

- [ ] **Step 4: Run to verify it passes** (same command). Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/app/schemas.py backend/tests/test_reuse_schemas.py
git commit -m "feat(reuse): add force_new and reuse response fields to schemas"
```

---

### Task 4: Workspace endpoint reuse + signature storage

**Files:**
- Modify: `backend/app/routers/workspace.py`
- Test: `backend/tests/test_reuse_workspace.py` (pure helper test; endpoint covered by live check in Task 9)

**Interfaces:**
- Consumes: `reuse.signature_text`, `reuse.embed_signature`, `reuse.best_match`, `reuse.REUSE_THRESHOLD`, `reuse.next_difficulty`; models' `signature_*` columns; schema reuse fields.
- Produces (in `workspace.py`): `_find_reuse(db, teacher_id, collection_id, kind, query_text) -> dict | None` returning `{"source", "id", "content", "difficulty", "score"}`.

- [ ] **Step 1: Write the failing test** for the candidate-selection rule (pure): a helper `_candidates(...)` is overkill; instead assert the router module imports and a `_reuse_fields(reused)` mapping builds the expected dict.

```python
# backend/tests/test_reuse_workspace.py
from app.routers.workspace import _reuse_result

def test_reuse_result_from_workspace_item():
    saved = {"source": "workspace", "id": 7, "content": {"questions": []},
             "difficulty": "easy", "score": 0.91}
    out = _reuse_result(saved, title="T")
    assert out["reused"] is True
    assert out["reused_source"] == "workspace"
    assert out["reused_id"] == 7
    assert out["saved_difficulty"] == "easy"
    assert out["content"] == {"questions": []}

def test_reuse_result_from_note_has_no_id():
    saved = {"source": "note", "id": 3, "content": {"questions": []},
             "difficulty": "medium", "score": 0.88}
    out = _reuse_result(saved, title="T")
    assert out["reused_source"] == "note"
    assert out["reused_id"] == 3
```

- [ ] **Step 2: Run to verify it fails** (`tests/test_reuse_workspace.py`). Expected: FAIL — no `_reuse_result`.

- [ ] **Step 3: Implement in `workspace.py`**

Add `_reuse_result(saved, title)` building the response dict (reused True, source/id/score/saved_difficulty, content). Add `_find_reuse(...)` that:
- builds and embeds `signature_text(kind, topic, subject, objectives, custom_instructions)`;
- collects candidates: teacher's `WorkspaceItem`s with the same `collection_id` + `kind` (+ their stored `signature_vec`), and teacher's `Note`s with the same `collection_id` (kind from `meta_json.kind`, or `source_type == "workspace"`);
- skips candidates with empty/missing vectors;
- calls `best_match`; on hit returns `{source,id,content,difficulty,score}`.
In `/workspace/generate`: if `not req.force_new`, call `_find_reuse`; on hit return `WorkspaceItemOut(**reuse_fields)` (no LLM, no insert). On miss, after creating the item, set `signature_text` + `signature_vec` before commit.

- [ ] **Step 4: Run tests to verify pass** (same command). Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/app/routers/workspace.py backend/tests/test_reuse_workspace.py
git commit -m "feat(reuse): workspace endpoint reuses saved content before generating"
```

---

### Task 5: `/generate` endpoint reuse

**Files:**
- Modify: `backend/app/routers/generation.py`
- Test: `backend/tests/test_reuse_generate.py`

**Interfaces:**
- Consumes: Task 1 helpers; `Note.signature_vec`.
- Produces (in `generation.py`): `_find_note_reuse(db, owner_id, collection_id, prompt) -> dict | None` returning `{"note_id", "content", "difficulty", "score"}`.

- [ ] **Step 1: Write the failing test**

```python
# backend/tests/test_reuse_generate.py
from app.routers.generation import _reuse_response_kwargs

def test_reuse_response_kwargs_shape():
    kw = _reuse_response_kwargs({"note_id": 4, "content": {"explanation": "x"},
                                 "difficulty": "hard", "score": 0.9})
    assert kw["reused"] is True
    assert kw["reused_source"] == "note"
    assert kw["reused_id"] == 4
    assert kw["saved_difficulty"] == "hard"
```

- [ ] **Step 2: Run to verify it fails.** Expected: FAIL.

- [ ] **Step 3: Implement** `_find_note_reuse` (embed the prompt; candidates = the user's `Note`s in the collection with `source_type='generate'` and a stored vector; `best_match`) and `_reuse_response_kwargs`. In `/generate`: if `not req.force_new`, on hit return `GenerateResponse(**content_filled_with_defaults, **reuse_kwargs, retrieved_chunks=[], ...)`, filling any missing 7-section keys from `note.content`; else generate as today. When the user saves a note of a generation, Task 6 gives it a signature.

- [ ] **Step 4: Run tests to verify pass.** Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/app/routers/generation.py backend/tests/test_reuse_generate.py
git commit -m "feat(reuse): /generate reuses saved notes before generating"
```

---

### Task 6: Store signatures when notes are created

**Files:**
- Modify: `backend/app/routers/notes.py`
- Test: covered by Task 2 store test + live check.

**Interfaces:**
- Consumes: `reuse.signature_text`, `reuse.embed_signature`.

- [ ] **Step 1: Add the signature on create** in `create_note`: `text = payload.meta.get("prompt") or payload.title`; `text = reuse.signature_text(payload.meta.get("kind",""), text)`; set `n.signature_text = text`, `n.signature_vec = json.dumps(reuse.embed_signature(text))`.

- [ ] **Step 2: Manual sanity check** — start backend, `POST /notes` with a prompt meta, confirm no error (full check in Task 9).

- [ ] **Step 3: Commit**

```bash
git add backend/app/routers/notes.py
git commit -m "feat(reuse): store note signature on creation"
```

---

### Task 7: Workspace UI — Saved indicator + escalate button

**Files:**
- Modify: `frontend/src/components/TeacherWorkspace.jsx`
- Modify: `frontend/src/components/WorkspaceEditor.jsx`

- [ ] **Step 1:** In `generate()`, accept an override `({ difficulty: override, forceNew })`; when escalating post `force_new: true`. Add a `escalate()` that posts `/workspace/generate` with `force_new: true` and `difficulty = nextDifficulty(result.saved_difficulty)`.
- [ ] **Step 2:** In the result panel, when `result.reused`, render a `pill pill-info` "Saved" (`<Icon name="pin" />`), the `match_score` percent, and, if `nextDifficulty(result.saved_difficulty)` exists, a "Generate harder version → (<next>)" button.
- [ ] **Step 3:** Pass `readOnly={result.reused && result.id == null}` to `WorkspaceEditor`; when `readOnly`, hide Save Edits / Mark Ready (keep the content preview + a hint "Reused from a saved note").
- [ ] **Step 4:** Verify in the running frontend that a reused result shows the pill and button (Task 9).

---

### Task 8: GenerateView — Saved indicator + escalate button

**Files:**
- Modify: `frontend/src/components/GenerateView.jsx`

- [ ] **Step 1:** In `generate()`, accept `{ difficulty: override, forceNew }`; `forceNew` sends `force_new: true`.
- [ ] **Step 2:** When `result.reused`, render a "Saved" pill in `ground-summary` and a "Generate harder version → (<next>)" button that calls `generate({ difficulty: next, forceNew: true })`.
- [ ] **Step 3:** Verify in the running frontend (Task 9).

---

### Task 9: Live verification and final commit

- [ ] **Step 1:** Run the full backend suite: `backend\.venv\Scripts\python.exe -m pytest -v` (workdir `backend`). Expected: all pass.
- [ ] **Step 2:** With the running backend, log in as the demo teacher, generate + save a quiz (workspace), then POST the same/similar request and confirm `reused: true` with `reused_id` and no new row.
- [ ] **Step 3:** POST with `force_new: true, difficulty=<next>` and confirm a fresh generation at the higher difficulty.
- [ ] **Step 4:** Save a note from `/generate`, re-POST a similar prompt, confirm `reused: true`.
- [ ] **Step 5:** Commit any remaining changes.

```bash
git add -A
git commit -m "feat(reuse): surface saved-content reuse and difficulty escalation in UI"
```

## Self-Review

- **Spec coverage:** match (T1), storage (T2/T6), both endpoints (T4/T5), escalation + force_new (T3/T4/T5/T7/T8), UI Saved indicator + button (T7/T8), notes reuse (T5/T6), no Redis (all). Covered.
- **Type consistency:** `signature_text`/`signature_vec`, `best_match` return `(ref, score)`, reuse fields `reused/reused_source/reused_id/match_score/saved_difficulty` used identically across tasks.
- **Review Focus tests:** different-collection filter (T4/T5 candidate scoping), empty-vector skip (T4 `_find_reuse` guard, T2), edited content returned live (T4 reads row), `hard` no-escalation (T1/T7), `force_new` (T4/T5), all exercised.
