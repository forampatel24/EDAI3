from datetime import datetime

from app.schemas import WorkspaceGenerateRequest, WorkspaceItemOut, GenerateRequest


def test_workspace_request_defaults_force_new_false():
    r = WorkspaceGenerateRequest(collection_id=1, kind="quiz", topic="t")
    assert r.force_new is False


def test_generate_request_defaults_force_new_false():
    r = GenerateRequest(collection_id=1, prompt="p")
    assert r.force_new is False


def test_generate_request_accepts_force_new_true():
    r = GenerateRequest(collection_id=1, prompt="p", force_new=True)
    assert r.force_new is True


def test_workspace_out_has_reuse_defaults():
    o = WorkspaceItemOut(
        id=1, kind="quiz", title="t", collection_id=1, status="draft",
        created_at=datetime(2026, 1, 1), updated_at=datetime(2026, 1, 1),
    )
    assert o.reused is False
    assert o.reused_source is None
    assert o.reused_id is None
    assert o.match_score is None
    assert o.saved_difficulty is None
