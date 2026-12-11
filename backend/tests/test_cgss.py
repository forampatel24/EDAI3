import json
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


def _row(**kw):
    base = {
        "id": "q1", "query": "What is a vector?", "expect": "in_scope",
        "abstained": False, "mock": False, "claims_total": 4, "claims_supported": 3,
        "citation_fabrication_rate": 0.0, "alignment_warning": None,
        "raw_response": {
            "explanation": "A vector [Source: a.pdf, p.1]", "key_concepts": ["v"],
            "worked_examples": [], "descriptive_questions": [], "revision_notes": "",
        },
    }
    base.update(kw)
    return base


def test_parse_weights():
    assert cgss.parse_weights("0.35,0.25,0.20,0.20") == cgss.DEFAULT_WEIGHTS
    with pytest.raises(ValueError):
        cgss.parse_weights("0.5,0.5")
    with pytest.raises(ValueError):
        cgss.parse_weights("x,y,z,w")


def test_score_row_eligible():
    out = cgss.score_row(_row(), key_terms_fn=lambda q: ["vector"])
    assert out["cgss_eligible"] is True
    assert out["cgss_es"] == 0.75
    assert 0.0 <= out["cgss"] <= 1.0 and out["cgss_regime"] == "in_scope"


def test_score_row_out_of_scope_not_eligible():
    out = cgss.score_row(_row(expect="out_of_scope", abstained=True), key_terms_fn=lambda q: ["vector"])
    assert out["cgss_eligible"] is False and out["cgss"] is None and out["cgss_sc"] == 1.0


def test_score_row_false_abstention_and_missing_response():
    out = cgss.score_row(_row(abstained=True, false_abstention=True, raw_response=None),
                         key_terms_fn=lambda q: ["vector"])
    assert out["cgss_eligible"] is False and out["cgss"] is None


def test_summarize_cgss():
    row = {**_row(), **cgss.score_row(_row(), key_terms_fn=lambda q: ["vector"])}
    s = cgss.summarize_cgss([row])
    assert s["cgss"]["n"] == 1 and s["label"] == cgss.NOT_VALIDATED_LABEL


def test_render_report_has_label_and_figures():
    md = cgss.render_report(
        {"collection_name": "X"},
        {"cgss": {"n": 1, "mean": 0.7, "median": 0.7, "min": 0.7, "max": 0.7}, "label": cgss.NOT_VALIDATED_LABEL},
        [{"title": "Fig 1", "caption": "cap", "path": "fig1.png"}],
    )
    assert "not yet validated" in md and "Fig 1" in md


def test_alignment_llm_and_fallback():
    assert cgss.alignment_llm("q", {"explanation": "x"}, call_json=lambda s, u: {"score": 0.5}) == 0.5

    def boom(system, user):
        raise RuntimeError("nope")

    assert cgss.alignment_llm("q", {"explanation": "x"}, call_json=boom) is None


def _payload():
    def r(i, **kw):
        base = {"cgss": 0.8, "cgss_es": 0.9, "cgss_ca": 0.7, "cgss_cc": 0.6, "cgss_sc": 1.0,
                "cgss_eligible": True, "expect": "in_scope", "groundedness": 0.9,
                "hallucination_rate": 0.1, "correctness": 0.5, "p_at_5": 1.0,
                "latency_s": 5.0, "query": f"q{i}"}
        base.update(kw)
        return base

    rows = [r(1), r(2), r(3, expect="out_of_scope", cgss_eligible=False, cgss=None)]
    summary = {"cgss": {"n": 2, "mean": 0.8, "median": 0.8, "min": 0.7, "max": 0.9},
               "out_of_scope_total": 1, "out_of_scope_caught": 1, "n_false_abstention": 0}
    return {"meta": {"collection_name": "X", "difficulty": "medium"}, "summary": summary, "rows": rows}


def test_make_all_figures(tmp_path):
    from evals import plots

    entries = plots.make_all_figures([_payload()], tmp_path)
    assert (tmp_path / "fig1_dimension_means.png").exists()
    assert (tmp_path / "fig1_dimension_means.svg").exists()
    assert (tmp_path / "figures.json").exists()
    assert entries and all({"title", "caption", "path"} <= set(e) for e in entries)


def test_judge_row_preserves_raw_response():
    import evaluate

    row = {"query": "x", "_response": {"explanation": "hi"}, "reference_answer": "ref"}
    evaluate._judge_row(row, "none")
    assert row["raw_response"] == {"explanation": "hi"}
    assert row["reference_answer"] == "ref"


def test_judge_then_save_persists_raw_response(tmp_path):
    import json as _json
    import evaluate

    row = {"id": "q1", "query": "x", "expect": "in_scope", "p_at_5": 1.0, "retrieved_pages": [],
           "_response": {"explanation": "hi"}, "reference_answer": "ref"}
    evaluate._judge_row(row, "none")
    _, json_path = evaluate._save_results([row], {"n": 1}, {"collection_name": "X"}, tmp_path, "llm")
    data = _json.loads(json_path.read_text(encoding="utf-8"))
    assert data["rows"][0]["raw_response"] == {"explanation": "hi"}
    assert data["rows"][0]["reference_answer"] == "ref"


def test_apply_cgss_sets_fields_and_summary():
    import evaluate

    rows = [{"id": "q1", "query": "What is a vector?", "expect": "in_scope", "abstained": False,
             "mock": False, "claims_total": 4, "claims_supported": 3,
             "citation_fabrication_rate": 0.0, "alignment_warning": None,
             "raw_response": {"explanation": "A vector [Source: a.pdf, p.1]"}}]
    summary = evaluate._apply_cgss(rows, cgss.DEFAULT_WEIGHTS, embedder=lambda q, r: 0.9)
    assert rows[0]["cgss_eligible"] is True and rows[0]["cgss"] is not None
    assert summary["cgss"]["n"] == 1 and summary["label"] == cgss.NOT_VALIDATED_LABEL


def test_regrade_recomputes_cgss_from_saved_run(tmp_path):
    import json as _json
    import evaluate

    run = {"meta": {"collection_name": "X", "difficulty": "medium", "collection_id": 3},
           "summary": {},
           "rows": [{"id": "q1", "query": "What is a vector?", "expect": "in_scope",
                     "abstained": False, "mock": False, "claims_total": 4, "claims_supported": 3,
                     "citation_fabrication_rate": 0.0, "alignment_warning": None,
                     "raw_response": {"explanation": "A vector [Source: a.pdf, p.1]"}}]}
    p = tmp_path / "run.json"
    p.write_text(_json.dumps(run), encoding="utf-8")
    out = evaluate.regrade(p, weights=cgss.DEFAULT_WEIGHTS, cgss_on=True,
                           embedder=lambda q, r: 0.9, out_dir=tmp_path)
    assert out["summary"]["cgss"]["n"] == 1
    assert (tmp_path / "cgss_report.md").exists()


# --- final-review fixes -----------------------------------------------------


def test_score_row_no_response_not_eligible():
    for empty in ({}, None):
        out = cgss.score_row(_row(raw_response=empty), key_terms_fn=lambda q: ["vector"])
        assert out["cgss_eligible"] is False and out["cgss"] is None
        assert out["cgss_regime"] == "no_response"


def test_score_row_error_and_mock_sc_none():
    assert cgss.score_row(_row(mock=True), key_terms_fn=lambda q: ["vector"])["cgss_sc"] is None
    assert cgss.score_row(_row(error="boom"), key_terms_fn=lambda q: ["vector"])["cgss_sc"] is None


def test_parse_weights_rejects_non_finite():
    for spec in ("nan,nan,nan,nan", "inf,0,0,0", "0.5,0.5,0.5,inf"):
        with pytest.raises(ValueError):
            cgss.parse_weights(spec)


def test_render_report_includes_formula_and_weights():
    md = cgss.render_report(
        {"collection_name": "X"},
        {"cgss": {"n": 1, "mean": 0.5, "median": 0.5, "min": 0.5, "max": 0.5},
         "label": cgss.NOT_VALIDATED_LABEL},
        [],
        weights={"es": 0.35, "ca": 0.25, "cc": 0.20, "sc": 0.20},
        degraded=["correctness (judge=embedding)"],
    )
    assert "0.35" in md and "degraded" in md.lower()


def test_main_validates_weights_fast():
    import evaluate

    rc = evaluate.main(["--cgss-weights", "0.5,0.5", "--base-url", "http://127.0.0.1:9"])
    assert rc == 2


def test_main_regrade_prints_cgss(tmp_path, capsys):
    import evaluate

    run = {"meta": {"collection_name": "X", "difficulty": "medium", "collection_id": 3},
           "summary": {},
           "rows": [{"id": "q1", "query": "What is a vector?", "expect": "in_scope",
                     "abstained": False, "mock": False, "claims_total": 4, "claims_supported": 3,
                     "citation_fabrication_rate": 0.0, "alignment_warning": None,
                     "raw_response": {"explanation": "A vector [Source: a.pdf, p.1]"}}]}
    p = tmp_path / "run.json"
    p.write_text(json.dumps(run), encoding="utf-8")
    rc = evaluate.main(["--regrade", str(p), "--out-dir", str(tmp_path)])
    assert rc == 0
    assert "mean" in capsys.readouterr().out


def test_main_rejudge_accepts_value(tmp_path):
    import evaluate

    run = {"meta": {"collection_name": "X"}, "summary": {},
           "rows": [{"id": "q1", "query": "q", "expect": "in_scope", "abstained": False,
                     "mock": False, "raw_response": None}]}
    p = tmp_path / "run.json"
    p.write_text(json.dumps(run), encoding="utf-8")
    rc = evaluate.main(["--regrade", str(p), "--rejudge", "llm", "--out-dir", str(tmp_path)])
    assert rc == 0


def test_plots_cli_renders_fig7_for_two_difficulties(tmp_path):
    from evals import plots

    a = _payload()
    a["meta"]["difficulty"] = "easy"
    b = _payload()
    b["meta"]["difficulty"] = "hard"
    pa = tmp_path / "a.json"
    pb = tmp_path / "b.json"
    pa.write_text(json.dumps(a), encoding="utf-8")
    pb.write_text(json.dumps(b), encoding="utf-8")
    rc = plots.cli([str(pa), str(pb), "--out-dir", str(tmp_path / "figs")])
    assert rc == 0 and (tmp_path / "figs" / "fig7_difficulty_effect.png").exists()
