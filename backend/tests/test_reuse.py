from app.services.reuse import (
    normalize_text,
    signature_text,
    cosine,
    best_match,
    next_difficulty,
    REUSE_THRESHOLD,
)


def test_normalize_collapses_case_and_space():
    assert normalize_text("  Newton's   LAWS ") == "newton's laws"


def test_signature_includes_kind_and_topic():
    s = signature_text("quiz", "Newton's laws", subject="Physics", objectives="recall")
    assert s.startswith("quiz")
    assert "newton's laws" in s
    assert "physics" in s


def test_signature_drops_blank_parts():
    assert signature_text("quiz", "Newton's laws", subject="", objectives="") == "quiz newton's laws"


def test_next_difficulty_ladder():
    assert next_difficulty("easy") == "medium"
    assert next_difficulty("medium") == "hard"
    assert next_difficulty("hard") is None
    assert next_difficulty("weird") is None
    assert next_difficulty(None) is None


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
    assert ref == "a"
    assert score == 1.0


def test_best_match_returns_none_below_threshold():
    ref, score = best_match([1.0, 0.0], [{"ref": "a", "vec": [0.0, 1.0]}], threshold=0.8)
    assert ref is None
    assert score == 0.0


def test_best_match_skips_empty_candidate_vectors():
    cands = [{"ref": "a", "vec": []}, {"ref": "b", "vec": [1.0, 0.0]}]
    ref, score = best_match([1.0, 0.0], cands, threshold=0.8)
    assert ref == "b"
    assert score == 1.0
