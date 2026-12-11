import pytest
from datetime import timedelta
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models import Collection, GenerationCache
from app.utils import utcnow
import app.services.cache as cache


@pytest.fixture
def db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()


@pytest.fixture(autouse=True)
def stub_embed(monkeypatch):
    monkeypatch.setattr(cache, "embed_signature", lambda text: [1.0, 0.0, 0.0])


def _col(db, name="P", chroma="c1"):
    c = Collection(name=name, subject="Physics", teacher_id=1, chroma_collection_name=chroma)
    db.add(c)
    db.commit()
    db.refresh(c)
    return c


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
    assert hit is not None and hit["hits"] >= 2


def test_different_difficulty_does_not_collide(db):
    c = _col(db)
    cache.store_cache(db, c.id, "quiz", "easy", 5, "MCQ", "vectors", {"q": "easy"}, 1)
    assert cache.get_cached(db, c.id, "quiz", "hard", 5, "MCQ", "vectors") is None


def test_cross_user_hit(db):
    c = _col(db)
    cache.store_cache(db, c.id, "quiz", "easy", 5, "MCQ", "vectors", {"q": "a"}, created_by=1)
    # created_by is attribution only; any user gets the hit.
    assert cache.get_cached(db, c.id, "quiz", "easy", 5, "MCQ", "vectors") is not None


def test_cross_collection_and_kind_do_not_hit(db):
    c1 = _col(db, "A", "c1")
    c2 = _col(db, "B", "c2")
    cache.store_cache(db, c1.id, "quiz", "easy", 5, "MCQ", "vectors", {"q": "a"}, 1)
    assert cache.get_cached(db, c2.id, "quiz", "easy", 5, "MCQ", "vectors") is None
    assert cache.get_cached(db, c1.id, "generate", "easy", None, None, "vectors") is None


def test_store_overwrites_same_mode(db):
    c = _col(db)
    cache.store_cache(db, c.id, "quiz", "easy", 5, "MCQ", "vectors", {"q": "old"}, 1)
    cache.store_cache(db, c.id, "quiz", "easy", 5, "MCQ", "vectors", {"q": "new"}, 1)
    assert db.query(GenerationCache).count() == 1
    hit = cache.get_cached(db, c.id, "quiz", "easy", 5, "MCQ", "vectors")
    assert hit["content"] == {"q": "new"}


def test_expired_entry_is_not_served_and_is_purged(db):
    c = _col(db)
    row = cache.store_cache(db, c.id, "quiz", "easy", 5, "MCQ", "vectors", {"q": "a"}, 1)
    row.expires_at = utcnow() - timedelta(days=1)
    db.commit()
    assert cache.get_cached(db, c.id, "quiz", "easy", 5, "MCQ", "vectors") is None
    cache.purge_expired(db)
    assert db.query(GenerationCache).count() == 0
