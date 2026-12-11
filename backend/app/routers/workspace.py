"""Phase 2: teacher workspace CRUD (teacher-only). Generation is evidence-gated."""
import json
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from ..database import get_db
from ..models import User, Collection, WorkspaceItem, Note
from ..auth import require_role
from ..utils import utcnow
from ..services.evidence import retrieve_with_repair, abstain_response
from ..services.workspace import KINDS, generate_workspace_content
from ..services.validator import validate_citations, check_alignment
from ..services.reuse import signature_text, embed_signature, best_match
from ..services.cache import get_cached, store_cache
from ..schemas import WorkspaceGenerateRequest, WorkspaceItemOut, WorkspaceUpdateRequest, WorkspacePublishRequest

router = APIRouter(prefix="/workspace", tags=["workspace"])


def _to_out(item: WorkspaceItem, collection_name: str = None):
    try:
        params = json.loads(item.params_json or "{}")
    except Exception:
        params = {}
    try:
        content = json.loads(item.content_json or "{}")
    except Exception:
        content = {}
    return WorkspaceItemOut(
        id=item.id, kind=item.kind, title=item.title,
        collection_id=item.collection_id, collection_name=collection_name,
        status=item.status, abstained=item.abstained,
        evidence_score=item.evidence_score,
        evidence_status=("sufficient" if not item.abstained else "insufficient"),
        repair_used=params.get("_repair_used", False),
        params=params, content=content,
        warning=content.get("warning") if isinstance(content, dict) else None,
        created_at=item.created_at, updated_at=item.updated_at,
    )


def _reuse_result(saved: dict, *, kind: str, collection_id: int, title: str) -> dict:
    """Build a WorkspaceItemOut payload from a reused saved item (no LLM call).

    A saved workspace item keeps its own id so edit/save/publish keep working;
    a saved note has no workspace row, so ``id`` is None (view + escalate only).
    """
    is_workspace = saved.get("source") == "workspace"
    created = saved.get("created_at") or utcnow()
    return {
        "id": saved.get("id") if is_workspace else None,
        "kind": kind,
        "title": title,
        "collection_id": collection_id,
        "status": "ready",
        "abstained": False,
        "evidence_score": None,
        "evidence_status": "sufficient",
        "repair_used": False,
        "params": {"difficulty": saved.get("difficulty")},
        "content": saved.get("content") or {},
        "warning": None,
        "reused": True,
        "reused_source": saved.get("source"),
        "reused_id": saved.get("id"),
        "match_score": saved.get("score"),
        "saved_difficulty": saved.get("difficulty"),
        "created_at": created,
        "updated_at": saved.get("updated_at") or created,
    }


def _cache_result(cached: dict, *, kind: str, collection_id: int, title: str) -> dict:
    """Build a WorkspaceItemOut payload from a shared-cache hit (no LLM call)."""
    created = utcnow()
    return {
        "id": None,
        "kind": kind,
        "title": title,
        "collection_id": collection_id,
        "status": "ready",
        "abstained": False,
        "evidence_score": None,
        "evidence_status": "sufficient",
        "repair_used": False,
        "params": {"difficulty": cached.get("difficulty")},
        "content": cached.get("content") or {},
        "warning": None,
        "reused": True,
        "reused_source": "cache",
        "reused_id": cached.get("id"),
        "match_score": cached.get("score"),
        "saved_difficulty": cached.get("difficulty"),
        "created_at": created,
        "updated_at": created,
    }


def _find_reuse(db: Session, teacher_id: int, collection_id: int, kind: str, query_text: str):
    """Best saved item (workspace item or note) matching this request, or None.

    Scope is the current teacher's own content in the same collection and kind,
    so a similar word in a different collection can never match.
    """
    query_vec = embed_signature(query_text)
    if not query_vec:
        return None
    candidates = []
    items = db.query(WorkspaceItem).filter(
        WorkspaceItem.teacher_id == teacher_id,
        WorkspaceItem.collection_id == collection_id,
        WorkspaceItem.kind == kind,
        WorkspaceItem.signature_vec.isnot(None),
    ).order_by(WorkspaceItem.updated_at.desc()).all()
    for it in items:
        try:
            vec = json.loads(it.signature_vec or "[]")
        except Exception:
            vec = []
        candidates.append({"ref": ("workspace", it), "vec": vec})
    notes = db.query(Note).filter(
        Note.owner_id == teacher_id,
        Note.collection_id == collection_id,
        Note.signature_vec.isnot(None),
    ).order_by(Note.updated_at.desc()).all()
    for note in notes:
        try:
            meta = json.loads(note.meta_json or "{}")
        except Exception:
            meta = {}
        if not isinstance(meta, dict):
            meta = {}
        if meta.get("kind") != kind:
            continue
        try:
            vec = json.loads(note.signature_vec or "[]")
        except Exception:
            vec = []
        candidates.append({"ref": ("note", note), "vec": vec})

    ref, score = best_match(query_vec, candidates)
    if ref is None:
        return None
    source, obj = ref
    try:
        obj_meta = json.loads((obj.meta_json if source == "note" else obj.params_json) or "{}")
    except Exception:
        obj_meta = {}
    if not isinstance(obj_meta, dict):
        obj_meta = {}
    try:
        content = json.loads(obj.content_json or "{}")
    except Exception:
        content = {}
    return {
        "source": source,
        "id": obj.id,
        "content": content,
        "difficulty": obj_meta.get("difficulty"),
        "score": score,
        "created_at": obj.created_at,
        "updated_at": obj.updated_at,
    }


@router.post("/generate", response_model=WorkspaceItemOut)
def workspace_generate(
    req: WorkspaceGenerateRequest, db: Session = Depends(get_db),
    current_user: User = Depends(require_role("teacher")),
):
    if req.kind not in KINDS:
        raise HTTPException(status_code=400, detail=f"kind must be one of {KINDS}")
    col = db.query(Collection).filter(
        Collection.id == req.collection_id, Collection.teacher_id == current_user.id
    ).first()
    if not col:
        raise HTTPException(status_code=404, detail="Collection not found or not owned")
    params = {
        "topic": req.topic,
        "subject": req.subject or col.subject,
        "class_level": req.class_level or col.class_level or "Class 11",
        "duration_minutes": req.duration_minutes,
        "difficulty": req.difficulty or "medium",
        "num_questions": req.num_questions,
        "question_type": req.question_type,
        "objectives": req.objectives,
        "custom_instructions": req.custom_instructions,
    }
    query = f"{req.topic} {req.subject or col.subject}".strip()
    sig_text = signature_text(
        req.kind, req.topic, params["subject"],
        req.objectives or "", req.custom_instructions or "",
    )
    title = req.title or f"{req.kind.replace('_',' ').title()}: {req.topic}"
    # Reuse: shared cache first (cross-user, no LLM), then the teacher's own saved content.
    if not req.force_new:
        cached = get_cached(db, col.id, req.kind, params["difficulty"], req.num_questions, req.question_type, sig_text)
        if cached:
            return WorkspaceItemOut(
                **_cache_result(cached, kind=req.kind, collection_id=col.id, title=title)
            )
        saved = _find_reuse(db, current_user.id, col.id, req.kind, sig_text)
        if saved:
            return WorkspaceItemOut(
                **_reuse_result(saved, kind=req.kind, collection_id=col.id, title=title)
            )
    chunks, ev = retrieve_with_repair(col.chroma_collection_name, query, top_k=5)
    params["_repair_used"] = ev["repaired"]
    if not ev["sufficient"]:
        data = abstain_response(query, ev, class_level=params["class_level"])
        item = WorkspaceItem(
            teacher_id=current_user.id, collection_id=col.id, kind=req.kind,
            title=title, params_json=json.dumps(params),
            content_json=json.dumps(data), status="draft",
            abstained=True, evidence_score=ev["evidence_score"],
        )
        db.add(item); db.commit(); db.refresh(item)
        return _to_out(item, col.name)
    data = generate_workspace_content(req.kind, params, chunks)
    # informational checks (same as /generate)
    issues = validate_citations(data, chunks)
    align = check_alignment(query, chunks, subject=params["subject"], class_level=params["class_level"])
    extra = []
    if issues:
        extra.append("Citation issue: " + "; ".join(issues[:2]))
    if align:
        extra.append(align)
    if extra:
        data["warning"] = ((data.get("warning") or "") + " | " + " | ".join(extra)).strip(" |")
    item = WorkspaceItem(
        teacher_id=current_user.id, collection_id=col.id, kind=req.kind,
        title=title, params_json=json.dumps(params),
        content_json=json.dumps(data), status="draft",
        abstained=False, evidence_score=ev["evidence_score"],
        signature_text=sig_text, signature_vec=json.dumps(embed_signature(sig_text)),
    )
    db.add(item); db.commit(); db.refresh(item)
    store_cache(
        db, col.id, req.kind, params["difficulty"], req.num_questions, req.question_type,
        sig_text, data, created_by=current_user.id,
    )
    return _to_out(item, col.name)


@router.get("", response_model=list[WorkspaceItemOut])
def workspace_list(db: Session = Depends(get_db), current_user: User = Depends(require_role("teacher"))):
    items = db.query(WorkspaceItem).filter(
        WorkspaceItem.teacher_id == current_user.id
    ).order_by(WorkspaceItem.updated_at.desc()).all()
    if not items:
        return []
    cols = {c.id: c for c in db.query(Collection).filter(Collection.id.in_({it.collection_id for it in items})).all()}
    out = []
    for it in items:
        col = cols.get(it.collection_id)
        out.append(_to_out(it, col.name if col else None))
    return out


@router.get("/{item_id}", response_model=WorkspaceItemOut)
def workspace_get(item_id: int, db: Session = Depends(get_db), current_user: User = Depends(require_role("teacher"))):
    it = db.query(WorkspaceItem).filter(
        WorkspaceItem.id == item_id, WorkspaceItem.teacher_id == current_user.id
    ).first()
    if not it:
        raise HTTPException(status_code=404, detail="Workspace item not found")
    col = db.query(Collection).filter(Collection.id == it.collection_id).first()
    return _to_out(it, col.name if col else None)


@router.put("/{item_id}", response_model=WorkspaceItemOut)
def workspace_update(
    item_id: int, req: WorkspaceUpdateRequest, db: Session = Depends(get_db),
    current_user: User = Depends(require_role("teacher")),
):
    it = db.query(WorkspaceItem).filter(
        WorkspaceItem.id == item_id, WorkspaceItem.teacher_id == current_user.id
    ).first()
    if not it:
        raise HTTPException(status_code=404, detail="Workspace item not found")
    if req.title is not None:
        it.title = req.title
    if req.content is not None:
        it.content_json = json.dumps(req.content)
    if req.status is not None:
        if req.status not in ("draft", "ready"):
            raise HTTPException(status_code=400, detail="status must be draft or ready")
        it.status = req.status
    it.updated_at = utcnow()
    db.commit(); db.refresh(it)
    col = db.query(Collection).filter(Collection.id == it.collection_id).first()
    return _to_out(it, col.name if col else None)


@router.delete("/{item_id}")
def workspace_delete(item_id: int, db: Session = Depends(get_db), current_user: User = Depends(require_role("teacher"))):
    it = db.query(WorkspaceItem).filter(
        WorkspaceItem.id == item_id, WorkspaceItem.teacher_id == current_user.id
    ).first()
    if not it:
        raise HTTPException(status_code=404, detail="Workspace item not found")
    db.delete(it); db.commit()
    return {"detail": "deleted"}


@router.post("/{item_id}/publish")
def workspace_publish(
    item_id: int, payload: WorkspacePublishRequest = None,
    db: Session = Depends(get_db), current_user: User = Depends(require_role("teacher")),
):
    """Phase 3: mark ready, or publish directly into a classroom as assignment/quiz."""
    from ..models import Classroom, Assignment, Quiz
    from ..services.classroom import workspace_to_quiz_questions
    it = db.query(WorkspaceItem).filter(
        WorkspaceItem.id == item_id, WorkspaceItem.teacher_id == current_user.id
    ).first()
    if not it:
        raise HTTPException(status_code=404, detail="Workspace item not found")
    if it.abstained:
        raise HTTPException(status_code=400, detail="Cannot publish abstained content (insufficient evidence)")
    target = (payload.target if payload and payload.target else "none").lower()
    classroom_id = payload.classroom_id if payload else None
    if target in ("assignment", "quiz"):
        if not classroom_id:
            raise HTTPException(status_code=400, detail="classroom_id required to publish")
        room = db.query(Classroom).filter(
            Classroom.id == classroom_id, Classroom.teacher_id == current_user.id
        ).first()
        if not room:
            raise HTTPException(status_code=404, detail="Classroom not found or not owned")
        try:
            content = json.loads(it.content_json or "{}")
        except Exception:
            content = {}
        if target == "assignment":
            intro = content.get("introduction") or content.get("explanation") or content.get("content") or ""
            a = Assignment(
                classroom_id=room.id, teacher_id=current_user.id, title=it.title,
                description=str(intro)[:500], instructions="Generated from Teacher Workspace.",
                source_workspace_item_id=it.id,
            )
            db.add(a)
            it.status = "published"
            db.commit()
            return {"detail": f"Published as assignment in {room.name}.", "item_id": it.id,
                    "status": it.status, "assignment_id": a.id, "classroom_id": room.id}
        questions = workspace_to_quiz_questions(content)
        if not questions:
            raise HTTPException(status_code=400, detail="No questions found in this workspace item to publish as quiz")
        params = json.loads(it.params_json or "{}")
        q = Quiz(
            classroom_id=room.id, teacher_id=current_user.id, title=it.title,
            topic=params.get("topic"), duration_minutes=params.get("duration_minutes"),
            questions_json=json.dumps(questions), source_workspace_item_id=it.id,
        )
        db.add(q)
        it.status = "published"
        db.commit()
        return {"detail": f"Published as quiz ({len(questions)} questions) in {room.name}.",
                "item_id": it.id, "status": it.status, "quiz_id": q.id, "classroom_id": room.id}
    it.status = "ready"
    it.updated_at = utcnow()
    db.commit()
    return {"detail": "Marked ready for classroom publishing.", "item_id": it.id, "status": it.status}
