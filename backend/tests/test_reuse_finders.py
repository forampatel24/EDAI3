import json
from datetime import datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.routers.generation as gen
import app.routers.workspace as ws
from app.database import Base
from app.models import User, Collection, WorkspaceItem, Note
from app.schemas import WorkspaceGenerateRequest, GenerateRequest


@pytest.fixture
def db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()


def _teacher(db, email="t@x.com"):
    u = User(email=email, password_hash="h", role="teacher")
    db.add(u)
    db.commit()
    db.refresh(u)
    return u


def _collection(db, teacher_id, name="P", chroma="c1"):
    c = Collection(name=name, subject="Physics", teacher_id=teacher_id, chroma_collection_name=chroma)
    db.add(c)
    db.commit()
    db.refresh(c)
    return c


def test_find_reuse_scopes_to_collection(db, monkeypatch):
    monkeypatch.setattr(ws, "embed_signature", lambda text: [1.0, 0.0])
    u = _teacher(db)
    c1 = _collection(db, u.id, "A", "c1")
    c2 = _collection(db, u.id, "B", "c2")
    item = WorkspaceItem(
        teacher_id=u.id, collection_id=c1.id, kind="quiz", title="Q",
        signature_vec=json.dumps([1.0, 0.0]),
    )
    db.add(item)
    db.commit()
    # Same wording, different collection -> must NOT match.
    assert ws._find_reuse(db, u.id, c2.id, "quiz", "vector addition") is None
    # Same collection -> match.
    hit = ws._find_reuse(db, u.id, c1.id, "quiz", "vector addition")
    assert hit and hit["id"] == item.id


def test_find_reuse_skips_missing_signature(db, monkeypatch):
    monkeypatch.setattr(ws, "embed_signature", lambda text: [1.0, 0.0])
    u = _teacher(db)
    c = _collection(db, u.id)
    db.add(WorkspaceItem(teacher_id=u.id, collection_id=c.id, kind="quiz", title="no-sig"))
    db.commit()
    assert ws._find_reuse(db, u.id, c.id, "quiz", "x") is None


def test_find_reuse_returns_current_content(db, monkeypatch):
    monkeypatch.setattr(ws, "embed_signature", lambda text: [1.0, 0.0])
    u = _teacher(db)
    c = _collection(db, u.id)
    item = WorkspaceItem(
        teacher_id=u.id, collection_id=c.id, kind="quiz", title="Q",
        content_json=json.dumps({"questions": ["orig"]}),
        signature_vec=json.dumps([1.0, 0.0]),
    )
    db.add(item)
    db.commit()
    item.content_json = json.dumps({"questions": ["edited"]})
    db.commit()
    hit = ws._find_reuse(db, u.id, c.id, "quiz", "x")
    assert hit["content"] == {"questions": ["edited"]}


def test_find_reuse_does_not_leak_other_users(db, monkeypatch):
    monkeypatch.setattr(ws, "embed_signature", lambda text: [1.0, 0.0])
    u1 = _teacher(db, "a@x.com")
    u2 = _teacher(db, "b@x.com")
    c1 = _collection(db, u1.id, "A", "c1")
    db.add(WorkspaceItem(
        teacher_id=u2.id, collection_id=c1.id, kind="quiz", title="other",
        signature_vec=json.dumps([1.0, 0.0]),
    ))
    db.commit()
    assert ws._find_reuse(db, u1.id, c1.id, "quiz", "x") is None


def test_find_reuse_prefers_most_recently_updated_on_tie(db, monkeypatch):
    monkeypatch.setattr(ws, "embed_signature", lambda text: [1.0, 0.0])
    u = _teacher(db)
    c = _collection(db, u.id)
    older = WorkspaceItem(
        teacher_id=u.id, collection_id=c.id, kind="quiz", title="easy",
        params_json=json.dumps({"difficulty": "easy"}),
        signature_vec=json.dumps([1.0, 0.0]), updated_at=datetime(2026, 1, 1),
    )
    newer = WorkspaceItem(
        teacher_id=u.id, collection_id=c.id, kind="quiz", title="hard",
        params_json=json.dumps({"difficulty": "hard"}),
        signature_vec=json.dumps([1.0, 0.0]), updated_at=datetime(2026, 6, 1),
    )
    db.add_all([older, newer])
    db.commit()
    hit = ws._find_reuse(db, u.id, c.id, "quiz", "x")
    assert hit["id"] == newer.id
    assert hit["difficulty"] == "hard"


def test_find_reuse_tolerates_non_object_meta(db, monkeypatch):
    monkeypatch.setattr(ws, "embed_signature", lambda text: [1.0, 0.0])
    u = _teacher(db)
    c = _collection(db, u.id)
    # A note whose meta_json decodes to a list must be skipped, not crash.
    db.add(Note(
        owner_id=u.id, collection_id=c.id, title="N", source_type="workspace",
        meta_json=json.dumps([]), signature_vec=json.dumps([1.0, 0.0]),
    ))
    db.commit()
    assert ws._find_reuse(db, u.id, c.id, "quiz", "x") is None


def test_find_note_reuse_scopes_and_skips(db, monkeypatch):
    monkeypatch.setattr(gen, "embed_signature", lambda text: [1.0, 0.0])
    u = _teacher(db)
    c = _collection(db, u.id)
    note = Note(
        owner_id=u.id, collection_id=c.id, title="N", source_type="generate",
        content_json=json.dumps({"explanation": "x"}),
        meta_json=json.dumps({"prompt": "p", "difficulty": "easy"}),
        signature_vec=json.dumps([1.0, 0.0]),
    )
    db.add(note)
    db.commit()
    hit = gen._find_note_reuse(db, u.id, c.id, "p")
    assert hit and hit["note_id"] == note.id
    c2 = _collection(db, u.id, "B", "c2")
    assert gen._find_note_reuse(db, u.id, c2.id, "p") is None


def _stub_ws_generation(monkeypatch):
    monkeypatch.setattr(ws, "embed_signature", lambda text: [1.0, 0.0])
    monkeypatch.setattr(
        ws, "retrieve_with_repair",
        lambda *a, **k: ([{"text": "chunk", "metadata": {"source": "d", "page": 1}, "score": 0.9}],
                         {"sufficient": True, "repaired": False, "evidence_score": 0.9}),
    )
    monkeypatch.setattr(ws, "generate_workspace_content", lambda kind, params, chunks: {"questions": ["new"]})
    monkeypatch.setattr(ws, "validate_citations", lambda *a, **k: [])
    monkeypatch.setattr(ws, "check_alignment", lambda *a, **k: None)


def test_workspace_generate_force_new_bypasses_reuse(db, monkeypatch):
    _stub_ws_generation(monkeypatch)
    u = _teacher(db)
    c = _collection(db, u.id)
    db.add(WorkspaceItem(
        teacher_id=u.id, collection_id=c.id, kind="quiz", title="saved",
        content_json=json.dumps({"questions": ["saved"]}),
        params_json=json.dumps({"difficulty": "easy"}),
        signature_vec=json.dumps([1.0, 0.0]),
    ))
    db.commit()

    reused = ws.workspace_generate(
        WorkspaceGenerateRequest(collection_id=c.id, kind="quiz", topic="vector addition"),
        db=db, current_user=u,
    )
    assert reused.reused is True
    assert reused.content == {"questions": ["saved"]}

    fresh = ws.workspace_generate(
        WorkspaceGenerateRequest(collection_id=c.id, kind="quiz", topic="vector addition", force_new=True),
        db=db, current_user=u,
    )
    assert fresh.reused is False
    assert fresh.content == {"questions": ["new"]}


def _stub_gen_generation(monkeypatch):
    monkeypatch.setattr(gen, "embed_signature", lambda text: [1.0, 0.0])
    monkeypatch.setattr(
        gen, "retrieve_with_repair",
        lambda *a, **k: ([{"text": "chunk", "metadata": {"source": "d", "page": 1}, "score": 0.9}],
                         {"sufficient": True, "repaired": False, "evidence_score": 0.9}),
    )
    monkeypatch.setattr(
        gen, "generate_content",
        lambda prompt, chunks, difficulty="medium", class_level="Class 11": {
            "explanation": "new", "key_concepts": [], "worked_examples": [], "mcqs": [],
            "descriptive_questions": [], "quiz": [], "revision_notes": "", "citations": [],
        },
    )
    monkeypatch.setattr(gen, "validate_grounding", lambda *a, **k: (True, None))
    monkeypatch.setattr(gen, "validate_citations", lambda *a, **k: [])
    monkeypatch.setattr(gen, "check_alignment", lambda *a, **k: None)


def test_generate_serves_shared_cache_cross_user_and_force_new(db, monkeypatch):
    _stub_gen_generation(monkeypatch)
    u1 = _teacher(db, "a@x.com")
    u2 = _teacher(db, "b@x.com")
    c = _collection(db, u1.id)

    r1 = gen.generate(
        GenerateRequest(collection_id=c.id, prompt="vector addition", difficulty="easy"),
        db=db, current_user=u1,
    )
    assert r1.reused is False
    assert r1.explanation == "new"

    # A different user, same request -> served from the shared cache.
    r2 = gen.generate(
        GenerateRequest(collection_id=c.id, prompt="vector addition", difficulty="easy"),
        db=db, current_user=u2,
    )
    assert r2.reused is True
    assert r2.reused_source == "cache"
    assert r2.explanation == "new"

    # force_new bypasses the cache.
    r3 = gen.generate(
        GenerateRequest(collection_id=c.id, prompt="vector addition", difficulty="easy", force_new=True),
        db=db, current_user=u2,
    )
    assert r3.reused is False
