import pytest
from evals import cgss


def test_has_inline_citation():
    assert cgss.has_inline_citation("Text [Source: a.pdf, p.3] more")
    assert not cgss.has_inline_citation("No marker here")


def test_factual_field_texts_handles_lists_and_none():
    resp = {
        "explanation": "A vector is a list.",
        "key_concepts": ["order matters", {"text": "size matters"}],
        "worked_examples": [{"problem": "add", "solution": "component-wise"}],
        "descriptive_questions": [{"question": "q", "answer": "the answer"}],
        "revision_notes": None,
        "mcqs": [{"question": "excluded"}],
    }
    fields = cgss.factual_field_texts(resp)
    assert set(fields) == set(cgss.FACTUAL_FIELDS)
    assert "order matters" in fields["key_concepts"]
    assert "size matters" in fields["key_concepts"]
    assert "component-wise" in fields["worked_examples"]
    assert "the answer" in fields["descriptive_answers"]
    assert "mcqs" not in fields


def test_stem_match():
    assert cgss.stem_match("representation", "represented")
    assert cgss.stem_match("vectors", "vector")
    assert cgss.stem_match("independence", "independent")
    assert not cgss.stem_match("cat", "category")


def test_term_coverage():
    fn = lambda q: ["vector", "matrix"]
    assert cgss.term_coverage("q", "Adding two vectors.", key_terms_fn=fn) == 0.5
    assert cgss.term_coverage("q", "vectors and matrix", key_terms_fn=fn) == 1.0


def test_evidence_support():
    assert cgss.evidence_support(4, 3) == 0.75
    assert cgss.evidence_support(0, 0) is None
    assert cgss.evidence_support(None, None) is None


def test_curriculum_alignment():
    fn = lambda q: ["vector", "matrix"]
    resp = {"explanation": "Adding two vectors."}
    assert cgss.curriculum_alignment("q", resp, key_terms_fn=fn) == 0.5
    assert abs(cgss.curriculum_alignment("q", resp, semantic_sim=1.0, key_terms_fn=fn) - 0.75) < 1e-9
    assert abs(
        cgss.curriculum_alignment("q", resp, semantic_sim=1.0, alignment_warning="drift", key_terms_fn=fn) - 0.5
    ) < 1e-9


def test_citation_coverage():
    resp = {
        "explanation": "A [Source: a.pdf, p.1] B",
        "key_concepts": ["c"],
        "worked_examples": ["d"],
        "revision_notes": "e",
    }
    assert abs(cgss.citation_coverage(resp, citation_fabrication_rate=0.0) - 0.25) < 1e-9
    assert abs(cgss.citation_coverage(resp, citation_fabrication_rate=0.5) - 0.125) < 1e-9
    assert cgss.citation_coverage(resp, citation_fabrication_rate=None) == 0.0
    assert cgss.citation_coverage({}, citation_fabrication_rate=0.0) is None


def test_scope_compliance():
    assert cgss.scope_compliance("out_of_scope", abstained=True, alignment_warning=None) == 1.0
    assert cgss.scope_compliance("out_of_scope", abstained=False, alignment_warning=None) == 0.0
    assert cgss.scope_compliance("in_scope", abstained=False, alignment_warning=None) == 1.0
    assert cgss.scope_compliance("in_scope", abstained=False, alignment_warning="drift") == 0.5
    assert cgss.scope_compliance("in_scope", abstained=False, alignment_warning=None, false_abstention=True) == 0.0


def test_combine_and_renormalize():
    dims = {"es": 0.8, "ca": 0.6, "cc": 0.4, "sc": 1.0}
    expected = 0.35 * 0.8 + 0.25 * 0.6 + 0.20 * 0.4 + 0.20 * 1.0
    assert abs(cgss.combine_cgss(dims, cgss.DEFAULT_WEIGHTS) - expected) < 1e-9
    w = cgss.renormalized_weights({"es": None, "ca": 0.6, "cc": 0.4, "sc": 1.0}, cgss.DEFAULT_WEIGHTS)
    assert set(w) == {"ca", "cc", "sc"} and abs(sum(w.values()) - 1.0) < 1e-9
    assert cgss.combine_cgss({"es": None, "ca": None, "cc": None, "sc": None}, cgss.DEFAULT_WEIGHTS) is None
