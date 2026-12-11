from app.routers.workspace import _reuse_result


def _saved(source, difficulty="easy", score=0.9, content=None):
    return {
        "source": source, "id": 7, "content": content if content is not None else {"questions": []},
        "difficulty": difficulty, "score": score,
        "created_at": None, "updated_at": None,
    }


def test_reuse_result_from_workspace_item_keeps_id():
    out = _reuse_result(_saved("workspace"), kind="quiz", collection_id=1, title="T")
    assert out["reused"] is True
    assert out["reused_source"] == "workspace"
    assert out["reused_id"] == 7
    assert out["id"] == 7
    assert out["saved_difficulty"] == "easy"
    assert out["match_score"] == 0.9
    assert out["content"] == {"questions": []}
    assert out["kind"] == "quiz"
    assert out["collection_id"] == 1


def test_reuse_result_from_note_has_no_own_id():
    out = _reuse_result(_saved("note", difficulty="medium"), kind="quiz", collection_id=1, title="T")
    assert out["id"] is None
    assert out["reused_source"] == "note"
    assert out["reused_id"] == 7
    assert out["saved_difficulty"] == "medium"
