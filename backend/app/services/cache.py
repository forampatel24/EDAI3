"""Shared (cross-user) generation cache.

Every successful generation is stored here keyed by its *request mode*
(collection + content kind + difficulty + question count/type) plus a semantic
signature of the topic. A later request with a similar topic in the same mode is
served from the cache with no LLM call.

The cache is deliberately shared: ``created_by`` records who produced an entry
for attribution only and is never part of matching, so a generation by one user
can satisfy another user's request in the same collection.
"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any, Optional

from sqlalchemy import or_
from sqlalchemy.orm import Query, Session

from ..models import GenerationCache
from ..utils import utcnow
from .reuse import REUSE_THRESHOLD, best_match, embed_signature, signature_text

#: How long an un-refreshed cache entry lives before it is ignored and purged.
CACHE_TTL_DAYS = 7


def _load_json(raw: Any, fallback: Any) -> Any:
    try:
        value = json.loads(raw or "")
    except Exception:
        return fallback
    return value if isinstance(value, type(fallback)) else fallback


def _mode_filter(q: Query, difficulty, num_questions, question_type) -> Query:
    """Restrict to the exact request mode (NULLs included)."""
    return q.filter(
        GenerationCache.difficulty == difficulty,
        GenerationCache.num_questions == num_questions,
        GenerationCache.question_type == question_type,
    )


def purge_expired(db: Session) -> int:
    """Delete every expired cache row. Returns the number removed."""
    now = utcnow()
    removed = (
        db.query(GenerationCache)
        .filter(GenerationCache.expires_at.isnot(None), GenerationCache.expires_at < now)
        .delete(synchronize_session=False)
    )
    db.commit()
    return int(removed or 0)


def get_cached(
    db: Session,
    collection_id: int,
    kind: str,
    difficulty: Optional[str],
    num_questions: Optional[int],
    question_type: Optional[str],
    query_text: str,
) -> Optional[dict]:
    """Best non-expired cache entry for this request, or None.

    On a hit the entry's ``hits`` counter is incremented.
    """
    query_vec = embed_signature(signature_text(kind, query_text or ""))
    if not query_vec:
        return None
    now = utcnow()
    q = db.query(GenerationCache).filter(
        GenerationCache.collection_id == collection_id,
        GenerationCache.kind == kind,
    )
    q = _mode_filter(q, difficulty, num_questions, question_type)
    rows = (
        q.filter(or_(GenerationCache.expires_at.is_(None), GenerationCache.expires_at > now))
        .order_by(GenerationCache.updated_at.desc())
        .all()
    )
    candidates = [{"ref": row, "vec": _load_json(row.signature_vec, [])} for row in rows]
    ref, score = best_match(query_vec, candidates, REUSE_THRESHOLD)
    if ref is None:
        return None
    ref.hits = (ref.hits or 0) + 1
    db.commit()
    db.refresh(ref)
    return {
        "id": ref.id,
        "content": _load_json(ref.content_json, {}),
        "difficulty": ref.difficulty,
        "score": score,
        "hits": ref.hits,
    }


def store_cache(
    db: Session,
    collection_id: int,
    kind: str,
    difficulty: Optional[str],
    num_questions: Optional[int],
    question_type: Optional[str],
    query_text: str,
    content: Any,
    created_by: Optional[int] = None,
) -> GenerationCache:
    """Insert or refresh the cache entry for this exact request mode."""
    purge_expired(db)
    text = signature_text(kind, query_text or "")
    vec = json.dumps(embed_signature(text))
    now = utcnow()
    expires = now + timedelta(days=CACHE_TTL_DAYS)

    existing = (
        _mode_filter(
            db.query(GenerationCache).filter(
                GenerationCache.collection_id == collection_id,
                GenerationCache.kind == kind,
            ),
            difficulty,
            num_questions,
            question_type,
        )
        .order_by(GenerationCache.updated_at.desc())
        .first()
    )
    if existing is not None:
        existing.signature_text = text
        existing.signature_vec = vec
        existing.content_json = json.dumps(content)
        existing.created_by = created_by
        existing.updated_at = now
        existing.expires_at = expires
        db.commit()
        db.refresh(existing)
        return existing

    row = GenerationCache(
        collection_id=collection_id,
        kind=kind,
        difficulty=difficulty,
        num_questions=num_questions,
        question_type=question_type,
        signature_text=text,
        signature_vec=vec,
        content_json=json.dumps(content),
        created_by=created_by,
        hits=0,
        expires_at=expires,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row
