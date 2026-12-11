from fastapi import APIRouter, Depends, HTTPException, UploadFile, File
from sqlalchemy import func
from sqlalchemy.orm import Session
import os, uuid, shutil, json
from ..database import get_db
from ..models import User, Collection, Document, Note
from ..auth import get_current_user, require_role
from ..config import settings
from ..utils import sanitize_filename
from ..services.ingestion import extract_text, better_chunk
from ..services.embeddings import get_or_create_collection, embed_texts
from ..services.evidence import retrieve_with_repair, abstain_response
from ..services.generation import generate_content
from ..services.validator import validate_grounding, validate_citations, check_alignment
from ..services.reuse import signature_text, embed_signature, best_match
from ..services.cache import get_cached, store_cache
from ..schemas import GenerateRequest, GenerateResponse

router = APIRouter(tags=["generation"])


def _reuse_response_kwargs(saved: dict) -> dict:
    """Reuse fields shared by the reused GenerateResponse."""
    return {
        "reused": True,
        "reused_source": "note",
        "reused_id": saved.get("note_id"),
        "match_score": saved.get("score"),
        "saved_difficulty": saved.get("difficulty"),
    }


def _find_note_reuse(db: Session, owner_id: int, collection_id: int, prompt: str):
    """Best saved /generate note for this user and collection, or None."""
    query_text = signature_text("", prompt)
    query_vec = embed_signature(query_text)
    if not query_vec:
        return None
    notes = db.query(Note).filter(
        Note.owner_id == owner_id,
        Note.collection_id == collection_id,
        Note.source_type == "generate",
        Note.signature_vec.isnot(None),
    ).all()
    candidates = []
    for note in notes:
        try:
            vec = json.loads(note.signature_vec or "[]")
        except Exception:
            vec = []
        candidates.append({"ref": note, "vec": vec})
    ref, score = best_match(query_vec, candidates)
    if ref is None:
        return None
    try:
        meta = json.loads(ref.meta_json or "{}")
    except Exception:
        meta = {}
    if not isinstance(meta, dict):
        meta = {}
    try:
        content = json.loads(ref.content_json or "{}")
    except Exception:
        content = {}
    return {
        "note_id": ref.id,
        "content": content,
        "difficulty": meta.get("difficulty"),
        "score": score,
    }


def _cache_response_kwargs(cached: dict) -> dict:
    """Reuse fields for a shared-cache hit on /generate."""
    return {
        "reused": True,
        "reused_source": "cache",
        "reused_id": cached.get("id"),
        "match_score": cached.get("score"),
        "saved_difficulty": cached.get("difficulty"),
    }


def _response_from_content(content: dict, kwargs: dict) -> GenerateResponse:
    """Rebuild a GenerateResponse from stored content (a saved note or a cache entry)."""
    return GenerateResponse(
        explanation=content.get("explanation", "") or "",
        key_concepts=content.get("key_concepts") or [],
        worked_examples=content.get("worked_examples") or [],
        mcqs=content.get("mcqs") or [],
        descriptive_questions=content.get("descriptive_questions") or [],
        quiz=content.get("quiz") or [],
        revision_notes=content.get("revision_notes", "") or "",
        citations=content.get("citations") or [],
        retrieved_chunks=content.get("retrieved_chunks") or [],
        grounded=bool(content.get("grounded", True)),
        warning=content.get("warning"),
        abstained=False,
        evidence_score=None,
        evidence_status="sufficient",
        repair_used=False,
        citation_issues=None,
        alignment_warning=None,
        **kwargs,
    )


def _reuse_generate_response(saved: dict) -> GenerateResponse:
    """Rebuild a GenerateResponse from a saved note's stored content."""
    return _response_from_content(saved.get("content") or {}, _reuse_response_kwargs(saved))


def _cache_generate_response(cached: dict) -> GenerateResponse:
    """Rebuild a GenerateResponse from a shared-cache entry's stored content."""
    return _response_from_content(cached.get("content") or {}, _cache_response_kwargs(cached))

@router.post("/collections/{collection_id}/upload")
async def upload_pdfs(collection_id: int, files: list[UploadFile] = File(...), db: Session = Depends(get_db), current_user: User = Depends(require_role("teacher"))):
    col = db.query(Collection).filter(Collection.id == collection_id, Collection.teacher_id == current_user.id).first()
    if not col:
        raise HTTPException(status_code=404, detail="Collection not found or not owned")

    # Validate every file before saving anything so a bad batch leaves no trace.
    for file in files:
        if not file.filename or not file.filename.lower().endswith(".pdf"):
            raise HTTPException(status_code=400, detail=f"Only PDFs allowed (got {file.filename or 'unnamed file'})")

    prepared = []
    saved_paths = []
    try:
        for file in files:
            uid = str(uuid.uuid4())[:8]
            safe_name = f"{uid}_{sanitize_filename(file.filename)}"
            file_path = os.path.join(settings.UPLOAD_DIR, safe_name)
            with open(file_path, "wb") as buffer:
                shutil.copyfileobj(file.file, buffer)
            saved_paths.append(file_path)
            pages_text, n_pages = extract_text(file_path)
            chunks = better_chunk(pages_text)
            if not chunks:
                raise HTTPException(status_code=400, detail=f"No extractable text found in {file.filename} (is it a scanned PDF?)")
            prepared.append((file, uid, safe_name, file_path, chunks, n_pages))
    except HTTPException:
        for p in saved_paths:
            try:
                os.remove(p)
            except OSError:
                pass
        raise
    except Exception as e:
        for p in saved_paths:
            try:
                os.remove(p)
            except OSError:
                pass
        raise HTTPException(status_code=500, detail=f"Failed to process upload: {e}")

    saved = []
    for file, uid, safe_name, file_path, chunks, n_pages in prepared:
        # embed & store
        texts = [c["text"] for c in chunks]
        embeddings = embed_texts(texts)
        chroma_coll = get_or_create_collection(col.chroma_collection_name)
        ids = [f"{collection_id}_{uid}_{i}" for i in range(len(chunks))]
        metadatas = [{"source": file.filename, "page": c["page"], "collection_id": collection_id, "teacher_id": current_user.id, "doc_id": 0} for c in chunks]  # doc_id updated after db
        # temporary placeholder, will update doc_id after insert
        chroma_coll.add(ids=ids, embeddings=embeddings, documents=texts, metadatas=metadatas)
        # db record
        doc = Document(
            collection_id=collection_id,
            filename=safe_name,
            original_filename=file.filename,
            file_path=file_path,
            pages=n_pages,
            chunks=len(chunks)
        )
        db.add(doc)
        db.commit()
        db.refresh(doc)
        # update chroma metadata with real doc_id
        try:
            new_metas = [{"source": file.filename, "page": c["page"], "collection_id": collection_id, "teacher_id": current_user.id, "doc_id": doc.id} for c in chunks]
            chroma_coll.update(ids=ids, metadatas=new_metas)
        except Exception:
            pass
        saved.append({"filename": file.filename, "pages": n_pages, "chunks": len(chunks), "doc_id": doc.id})
    return {"detail": f"Uploaded {len(saved)} files", "files": saved}

@router.post("/generate", response_model=GenerateResponse)
def generate(req: GenerateRequest, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    col = db.query(Collection).filter(Collection.id == req.collection_id).first()
    if not col:
        raise HTTPException(status_code=404, detail="Collection not found")
    class_level = col.class_level or "Class 11"
    # Reuse: shared cache first (cross-user), then the user's own saved note (no LLM).
    if not req.force_new:
        cached = get_cached(db, col.id, "generate", req.difficulty, None, None, signature_text("generate", req.prompt))
        if cached:
            return _cache_generate_response(cached)
        saved = _find_note_reuse(db, current_user.id, col.id, req.prompt)
        if saved:
            return _reuse_generate_response(saved)
    # Phase 1: evidence-gated retrieval (gate -> repair -> re-gate). No LLM call when insufficient.
    chunks, ev = retrieve_with_repair(col.chroma_collection_name, req.prompt, top_k=5)
    retrieved = [{"text": c["text"], "metadata": c["metadata"], "score": c["score"]} for c in chunks]
    if not ev["sufficient"]:
        data = abstain_response(req.prompt, ev, class_level=class_level)
        return GenerateResponse(
            explanation=data.get("explanation",""),
            key_concepts=[], worked_examples=[], mcqs=[],
            descriptive_questions=[], quiz=[],
            revision_notes=data.get("revision_notes",""),
            citations=[], retrieved_chunks=retrieved,
            grounded=False, warning=data.get("warning"),
            abstained=True, evidence_score=ev["evidence_score"],
            evidence_status="insufficient", repair_used=ev["repaired"],
            citation_issues=None, alignment_warning=None,
        )
    data = generate_content(req.prompt, chunks, difficulty=req.difficulty, class_level=class_level)
    grounded, warning = validate_grounding(data, chunks)
    # Phase 1: strong citation + alignment checks (informational warnings)
    citation_issues = validate_citations(data, chunks)
    alignment_warning = check_alignment(
        req.prompt, chunks,
        subject=col.subject, class_level=class_level,
    )
    # add warning if needed
    if warning and not data.get("warning"):
        data["warning"] = warning
    extra_warnings = []
    if citation_issues:
        extra_warnings.append("Citation issue: " + "; ".join(citation_issues[:2]))
    if alignment_warning:
        extra_warnings.append(alignment_warning)
    if extra_warnings:
        data["warning"] = ((data.get("warning") or "") + " | " + " | ".join(extra_warnings)).strip(" |")
    store_cache(
        db, col.id, "generate", req.difficulty, None, None,
        signature_text("generate", req.prompt), data, created_by=current_user.id,
    )
    citations = data.get("citations", [])
    return GenerateResponse(
        explanation=data.get("explanation",""),
        key_concepts=data.get("key_concepts",[]),
        worked_examples=data.get("worked_examples",[]),
        mcqs=data.get("mcqs",[]),
        descriptive_questions=data.get("descriptive_questions",[]),
        quiz=data.get("quiz",[]),
        revision_notes=data.get("revision_notes",""),
        citations=citations,
        retrieved_chunks=retrieved,
        grounded=grounded,
        warning=data.get("warning"),
        abstained=False, evidence_score=ev["evidence_score"],
        evidence_status="sufficient", repair_used=ev["repaired"],
        citation_issues=citation_issues or None,
        alignment_warning=alignment_warning,
    )

@router.get("/catalog")
def catalog(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """Student catalog: collections with PDF names only"""
    cols = db.query(Collection).all()
    if not cols:
        return []
    counts = dict(
        db.query(Document.collection_id, func.count(Document.id))
        .filter(Document.collection_id.in_([c.id for c in cols]))
        .group_by(Document.collection_id)
        .all()
    )
    teachers = {u.id: u for u in db.query(User).filter(User.id.in_({c.teacher_id for c in cols})).all()}
    docs = db.query(Document).filter(Document.collection_id.in_([c.id for c in cols])).all()
    docs_by_col = {}
    for d in docs:
        docs_by_col.setdefault(d.collection_id, []).append(d.original_filename)
    out = []
    for c in cols:
        teacher = teachers.get(c.teacher_id)
        out.append({
            "id": c.id,
            "name": c.name,
            "subject": c.subject,
            "class_level": c.class_level,
            "description": c.description,
            "teacher_name": teacher.name if teacher else "Unknown",
            "teacher_email": teacher.email if teacher else "",
            "pdf_names": docs_by_col.get(c.id, []),
            "pdf_count": counts.get(c.id, 0),
            "created_at": c.created_at
        })
    return out
