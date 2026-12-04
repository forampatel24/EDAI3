"""LLM grounding / correctness judge with a local embedding fallback.

The judge is deliberately strict: a claim counts as supported only when the
retrieved chunks explicitly state or directly entail it. The embedding fallback
is a proxy and is always labelled as such in the report.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any, Optional, Sequence

EMBEDDING_SUPPORT_THRESHOLD = 0.60
MAX_CLAIMS = 30
# Keep judge outputs short: long single-shot JSON responses get truncated by the
# free provider and fail to parse. Ten claims per call is comfortably small.
LLM_BATCH_SIZE = 10


class JudgeError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# Claim extraction
# ---------------------------------------------------------------------------

_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")
_LEADING_BULLET = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s*")


def _clean_text(text: Any) -> str:
    text = str(text or "")
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _split_sentences(text: str) -> list[str]:
    out: list[str] = []
    for part in _SENTENCE_SPLIT.split(text):
        part = _LEADING_BULLET.sub("", _clean_text(part)).strip()
        if not part:
            continue
        # Skip fragments that are only a citation marker.
        if re.fullmatch(r"\[?Source:[^\]]*\]?", part, flags=re.IGNORECASE):
            continue
        if len(re.findall(r"\w+", part)) < 3:
            continue
        out.append(part)
    return out


def _append_section(
    claims: list[dict], section: str, value: Any, seen: set[str]
) -> None:
    if value is None:
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            if isinstance(item, dict):
                # descriptive_questions use "answer"; key_concepts may be dicts
                text = item.get("answer") or item.get("text") or item.get("question")
            else:
                text = item
            _append_section(claims, section, text, seen)
        return
    for sentence in _split_sentences(str(value)):
        key = sentence.lower()
        if key in seen:
            continue
        seen.add(key)
        claims.append({"id": len(claims) + 1, "section": section, "text": sentence})


def extract_claims(response: dict) -> list[dict]:
    """Sentence-level claims from the factual parts of a generated study pack.

    MCQs and quiz *questions* are excluded — they are questions, not claims.
    Descriptive *answers* are included.
    """
    claims: list[dict] = []
    seen: set[str] = set()
    _append_section(claims, "explanation", response.get("explanation"), seen)
    _append_section(claims, "key_concepts", response.get("key_concepts"), seen)
    _append_section(claims, "worked_examples", response.get("worked_examples"), seen)
    _append_section(claims, "revision_notes", response.get("revision_notes"), seen)
    for item in response.get("descriptive_questions") or []:
        if isinstance(item, dict):
            _append_section(claims, "descriptive_answer", item.get("answer"), seen)
    return claims[:MAX_CLAIMS]


# ---------------------------------------------------------------------------
# LLM plumbing
# ---------------------------------------------------------------------------


def _call_llm(system: str, user: str) -> str:
    from app.config import settings
    from app.services.generation import call_gemini, call_groq, call_openai

    provider = (settings.LLM_PROVIDER or "").lower()
    if provider == "groq" and settings.GROQ_API_KEY:
        return call_groq(system, user)
    if provider == "gemini" and settings.GEMINI_API_KEY:
        return call_gemini(system, user)
    if settings.OPENAI_API_KEY:
        return call_openai(system, user)
    raise JudgeError("No LLM API key configured (GROQ/GEMINI/OPENAI).")


def _clean_json(raw: str) -> Optional[dict]:
    if not raw:
        return None
    text = raw.strip()
    if "```" in text:
        parts = text.split("```")
        text = parts[1] if len(parts) > 1 else text
        if text.lower().startswith("json"):
            text = text[4:]
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    try:
        data = json.loads(text[start : end + 1])
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _call_json(system: str, user: str, attempts: int = 2) -> dict:
    last_error: Optional[Exception] = None
    for attempt in range(1, attempts + 1):
        try:
            raw = _call_llm(system, user)
            data = _clean_json(raw)
            if data is not None:
                return data
            last_error = JudgeError("judge returned non-JSON output")
        except Exception as exc:  # noqa: BLE001 - report and retry
            last_error = exc
        if attempt < attempts:
            time.sleep(1.5 * attempt)
    raise JudgeError(str(last_error) if last_error else "judge failed")


# ---------------------------------------------------------------------------
# Grounding
# ---------------------------------------------------------------------------


def _context_block(chunks: Sequence[dict], limit: int = 700) -> str:
    lines = []
    for i, chunk in enumerate(chunks or [], start=1):
        meta = chunk.get("metadata") or {}
        text = _clean_text(chunk.get("text"))[:limit]
        lines.append(
            f"[Chunk {i} | Source: {meta.get('source', '?')}, "
            f"p.{meta.get('page', '?')}]\n{text}"
        )
    return "\n\n".join(lines)


def _grounding_prompt(query: str, claims: Sequence[dict], chunks: Sequence[dict]) -> tuple[str, str]:
    system = (
        "You are a strict grounding judge for a curriculum RAG system. "
        "Use ONLY the provided chunks as evidence. Do not use outside knowledge. "
        "A claim is supported only if the chunks explicitly state it or directly entail it. "
        "Definitions, formulas, examples, or facts that are absent from the chunks must be marked false. "
        "Return valid JSON only, with this exact shape: "
        '{"verdicts":[{"claim_id":1,"supported":true,"evidence_chunk":2,"reason":"..."}]}'
    )
    claim_lines = "\n".join(f'{c["id"]}. {c["text"]}' for c in claims)
    user = (
        f"User query: {query}\n\n"
        f"Retrieved chunks:\n{_context_block(chunks)}\n\n"
        f"Claims to judge:\n{claim_lines}\n\n"
        "Judge every claim. Use evidence_chunk = null when unsupported. "
        "Return JSON only."
    )
    return system, user


def _judge_batch_llm(query: str, claims: Sequence[dict], chunks: Sequence[dict]) -> list[dict]:
    """Judge one batch of claims with the LLM. Raises if the JSON is unusable."""
    system, user = _grounding_prompt(query, claims, chunks)
    data = _call_json(system, user)
    raw_verdicts = data.get("verdicts")
    if not isinstance(raw_verdicts, list):
        raise JudgeError("judge JSON has no 'verdicts' list")

    by_id: dict[int, dict] = {}
    for item in raw_verdicts:
        if not isinstance(item, dict):
            continue
        try:
            cid = int(item.get("claim_id"))
        except (TypeError, ValueError):
            continue
        by_id[cid] = item

    verdicts = []
    for claim in claims:
        item = by_id.get(claim["id"], {})
        verdicts.append(
            {
                "claim_id": claim["id"],
                "section": claim["section"],
                "text": claim["text"],
                "supported": bool(item.get("supported")),
                "evidence_chunk": item.get("evidence_chunk"),
                "reason": _clean_text(item.get("reason"))[:240],
            }
        )
    return verdicts


def judge_claims_llm(query: str, claims: Sequence[dict], chunks: Sequence[dict]) -> dict:
    """Judge claims in small batches, falling back to embeddings per failed batch.

    Batching keeps each JSON response short enough for the free provider. If a
    batch still fails, only that batch uses the embedding proxy, and the method
    string records exactly how many claims were affected.
    """
    if not claims:
        return {"method": "llm", "verdicts": [], "supported": 0, "total": 0, "errors": []}

    verdicts: list[dict] = []
    fallback_claims = 0
    errors: list[str] = []
    for start in range(0, len(claims), LLM_BATCH_SIZE):
        batch = list(claims[start : start + LLM_BATCH_SIZE])
        try:
            verdicts.extend(_judge_batch_llm(query, batch, chunks))
        except Exception as exc:  # noqa: BLE001 - degrade only this batch
            errors.append(str(exc)[:200])
            fallback = judge_claims_embedding(batch, chunks)
            for item in fallback["verdicts"]:
                item = dict(item)
                item["reason"] = "embedding fallback: " + str(item.get("reason") or "")
                verdicts.append(item)
            fallback_claims += len(batch)

    supported = sum(1 for item in verdicts if item.get("supported"))
    if fallback_claims:
        method = f"llm + embedding fallback ({fallback_claims}/{len(claims)} claims)"
    else:
        method = "llm"
    return {
        "method": method,
        "verdicts": verdicts,
        "supported": supported,
        "total": len(claims),
        "errors": errors,
    }


def judge_claims_embedding(claims: Sequence[dict], chunks: Sequence[dict]) -> dict:
    """Local fallback: cosine similarity between each claim and the best chunk.

    This is a *proxy*, not entailment. The caller labels it as such.
    """
    if not claims:
        return {
            "method": f"embedding (MiniLM cosine >= {EMBEDDING_SUPPORT_THRESHOLD:.2f})",
            "verdicts": [],
            "supported": 0,
            "total": 0,
        }
    if not chunks:
        verdicts = [
            {
                "claim_id": c["id"],
                "section": c["section"],
                "text": c["text"],
                "supported": False,
                "evidence_chunk": None,
                "reason": "no retrieved chunks",
            }
            for c in claims
        ]
        return {
            "method": f"embedding (MiniLM cosine >= {EMBEDDING_SUPPORT_THRESHOLD:.2f})",
            "verdicts": verdicts,
            "supported": 0,
            "total": len(claims),
        }

    import numpy as np

    from app.services.embeddings import get_embedding_model

    model = get_embedding_model()
    claim_vecs = model.encode(
        [c["text"] for c in claims], normalize_embeddings=True, show_progress_bar=False
    )
    chunk_vecs = model.encode(
        [_clean_text(c.get("text")) for c in chunks],
        normalize_embeddings=True,
        show_progress_bar=False,
    )
    sims = np.asarray(claim_vecs) @ np.asarray(chunk_vecs).T
    best_idx = sims.argmax(axis=1)
    best_sim = sims.max(axis=1)

    verdicts = []
    supported = 0
    for claim, idx, sim in zip(claims, best_idx, best_sim):
        ok = float(sim) >= EMBEDDING_SUPPORT_THRESHOLD
        if ok:
            supported += 1
        verdicts.append(
            {
                "claim_id": claim["id"],
                "section": claim["section"],
                "text": claim["text"],
                "supported": ok,
                "evidence_chunk": int(idx) + 1,
                "reason": f"cosine {float(sim):.3f}",
            }
        )
    return {
        "method": f"embedding (MiniLM cosine >= {EMBEDDING_SUPPORT_THRESHOLD:.2f})",
        "verdicts": verdicts,
        "supported": supported,
        "total": len(claims),
    }


# ---------------------------------------------------------------------------
# Answer correctness
# ---------------------------------------------------------------------------


def _generated_answer_text(response: dict, limit: int = 5000) -> str:
    parts = []
    if response.get("explanation"):
        parts.append("Explanation:\n" + str(response["explanation"]))
    for item in response.get("descriptive_questions") or []:
        if isinstance(item, dict) and item.get("answer"):
            parts.append("Descriptive answer:\n" + str(item["answer"]))
    return "\n\n".join(parts)[:limit]


def judge_correctness_llm(
    query: str, reference_answer: str, response: dict
) -> Optional[dict]:
    if not reference_answer:
        return None
    system = (
        "You are a strict answer-correctness judge for a curriculum RAG system. "
        "Compare the generated answer with the reference answer. "
        "Score 1.0 if the key facts are present and correct; 0.5 if partially correct; "
        "0.0 if wrong, missing, or contradicted. Do not reward length or style. "
        "Return valid JSON only: "
        '{"score":0.0,"reason":"...","missing":["..."],"incorrect":["..."]}'
    )
    user = (
        f"Question: {query}\n\n"
        f"Reference answer:\n{reference_answer}\n\n"
        f"Generated answer:\n{_generated_answer_text(response)}\n\n"
        "Return JSON only."
    )
    data = _call_json(system, user)
    try:
        score = float(data.get("score"))
    except (TypeError, ValueError):
        raise JudgeError("correctness judge returned no numeric score")
    score = max(0.0, min(1.0, score))
    return {
        "score": score,
        "reason": _clean_text(data.get("reason"))[:300],
        "missing": data.get("missing") or [],
        "incorrect": data.get("incorrect") or [],
    }


def judge_correctness_embedding(
    query: str, reference_answer: str, response: dict
) -> Optional[dict]:
    """Local fallback for correctness: cosine similarity to the reference.

    This is a rough proxy for semantic agreement, not a rubric. The caller
    labels it as an embedding fallback.
    """
    if not reference_answer:
        return None
    generated = _generated_answer_text(response)
    if not generated.strip():
        return {"score": 0.0, "reason": "no generated answer", "method": "embedding"}

    import numpy as np

    from app.services.embeddings import get_embedding_model

    model = get_embedding_model()
    vecs = model.encode(
        [generated, reference_answer], normalize_embeddings=True, show_progress_bar=False
    )
    sim = float(np.dot(vecs[0], vecs[1]))
    return {
        "score": max(0.0, min(1.0, sim)),
        "reason": f"embedding cosine {sim:.3f}",
        "method": "embedding",
    }


def judge_mcqs_llm(query: str, mcqs: Sequence[dict], chunks: Sequence[dict]) -> Optional[dict]:
    mcqs = [m for m in (mcqs or []) if isinstance(m, dict)]
    if not mcqs:
        return None
    system = (
        "You are a strict MCQ correctness judge. Given the retrieved chunks and a "
        "generated multiple-choice question, decide whether the marked answer is correct. "
        "Use only the chunks. Return valid JSON only: "
        '{"items":[{"index":1,"correct":true,"reason":"..."}]}'
    )
    blocks = []
    for i, mcq in enumerate(mcqs, start=1):
        options = mcq.get("options") or []
        blocks.append(
            f"{i}. Question: {mcq.get('question', '')}\n"
            f"   Options: {' | '.join(str(o) for o in options)}\n"
            f"   Marked answer: {mcq.get('answer', '')}\n"
            f"   Explanation: {mcq.get('explanation', '')}"
        )
    user = (
        f"Query: {query}\n\nRetrieved chunks:\n{_context_block(chunks)}\n\n"
        f"MCQs:\n" + "\n".join(blocks) + "\n\nReturn JSON only."
    )
    data = _call_json(system, user)
    raw_items = data.get("items")
    if not isinstance(raw_items, list):
        raise JudgeError("MCQ judge JSON has no 'items' list")
    by_index = {}
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        try:
            by_index[int(item.get("index"))] = bool(item.get("correct"))
        except (TypeError, ValueError):
            continue
    correct = sum(1 for i in range(1, len(mcqs) + 1) if by_index.get(i))
    return {
        "correct": correct,
        "total": len(mcqs),
        "accuracy": correct / len(mcqs),
        "items": [
            {
                "index": i,
                "correct": by_index.get(i),
                "reason": _clean_text(
                    next(
                        (
                            it.get("reason")
                            for it in raw_items
                            if isinstance(it, dict) and it.get("index") == i
                        ),
                        "",
                    )
                )[:200],
            }
            for i in range(1, len(mcqs) + 1)
        ],
    }
