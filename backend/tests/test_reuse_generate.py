from app.routers.generation import _reuse_response_kwargs


def test_reuse_response_kwargs_shape():
    kw = _reuse_response_kwargs(
        {"note_id": 4, "content": {"explanation": "x"}, "difficulty": "hard", "score": 0.9}
    )
    assert kw["reused"] is True
    assert kw["reused_source"] == "note"
    assert kw["reused_id"] == 4
    assert kw["saved_difficulty"] == "hard"
    assert kw["match_score"] == 0.9


def test_reuse_response_kwargs_tolerates_missing_difficulty():
    kw = _reuse_response_kwargs({"note_id": 2, "content": {}, "difficulty": None, "score": 0.87})
    assert kw["saved_difficulty"] is None
    assert kw["reused_id"] == 2
