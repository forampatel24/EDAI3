import json

import app.routers.notes as notes_mod
from app.routers.notes import _apply_note_signature
from app.models import Note


def test_apply_note_signature_uses_prompt_and_embeds(monkeypatch):
    monkeypatch.setattr(notes_mod, "embed_signature", lambda text: [0.1, 0.2])
    n = Note(owner_id=1, title="Newton", source_type="generate")
    _apply_note_signature(n, {"prompt": "Newton laws", "difficulty": "easy"}, "Newton")
    assert n.signature_text == "newton laws"
    assert json.loads(n.signature_vec) == [0.1, 0.2]


def test_apply_note_signature_falls_back_to_title(monkeypatch):
    monkeypatch.setattr(notes_mod, "embed_signature", lambda text: [0.3])
    n = Note(owner_id=1, title="My Note", source_type="manual")
    _apply_note_signature(n, {}, "My Note")
    assert n.signature_text == "my note"