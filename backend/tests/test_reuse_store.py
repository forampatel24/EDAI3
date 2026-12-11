import json

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models import User, Collection, WorkspaceItem, Note


def _session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


def _teacher_and_collection(db):
    u = User(email="t@x.com", password_hash="h", role="teacher")
    db.add(u)
    db.commit()
    db.refresh(u)
    c = Collection(name="P", subject="Physics", teacher_id=u.id, chroma_collection_name="t1_p")
    db.add(c)
    db.commit()
    db.refresh(c)
    return u, c


def test_workspace_item_and_note_persist_signatures():
    db = _session()
    u, c = _teacher_and_collection(db)
    it = WorkspaceItem(
        teacher_id=u.id, collection_id=c.id, kind="quiz", title="Q",
        signature_text="quiz newton", signature_vec=json.dumps([0.1, 0.2]),
    )
    n = Note(
        owner_id=u.id, title="N",
        signature_text="newton", signature_vec=json.dumps([0.1, 0.2]),
    )
    db.add_all([it, n])
    db.commit()
    assert it.id and n.id
    assert json.loads(it.signature_vec) == [0.1, 0.2]
    assert n.signature_text == "newton"


def test_signatures_default_to_none():
    db = _session()
    u, c = _teacher_and_collection(db)
    it = WorkspaceItem(teacher_id=u.id, collection_id=c.id, kind="quiz", title="Q")
    db.add(it)
    db.commit()
    assert it.signature_text is None
    assert it.signature_vec is None


def test_embed_signature_is_empty_for_blank_text():
    from app.services.reuse import embed_signature

    assert embed_signature("") == []
